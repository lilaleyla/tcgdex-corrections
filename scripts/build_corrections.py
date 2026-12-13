"""Erzeugt corrections.json: alles, was auf master von cards-database schon
korrigiert ist, in der offiziellen API aber noch fehlt.

Verglichen werden zwei lokal laufende TCGdex-Server: einer aus dem Commit
gebaut, auf dem die offizielle API steht (BASE, siehe find_deployed.py), und
einer aus dem edge-Image (EDGE). An die offizielle API gehen nur ein paar
Stichproben, um zu prüfen, dass BASE ihr entspricht.

Schlägt eine Sicherung an, endet das Skript mit Code 1 und schreibt nichts.
Die zuletzt veröffentlichte Datei bleibt dann online.
"""
import argparse
import datetime as dt
import json
import random
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

LANGS = ["de", "en"]
OFFICIAL = "https://api.tcgdex.net/v2"
USER_AGENT = "tcgdex-corrections"
# Felder, die sich bei jedem Lauf ändern und keine Korrektur sind.
IGNORE = {"updated", "pricing"}

# Grenzen der Plausibilitätsprüfung
MAX_CARD_CORRECTIONS = 15000      # mehr deutet auf einen kaputten Server hin
MAX_UNEXPECTED_MISSING = 100      # Karten, die EDGE ohne Löschung nicht kennt
MIN_SHRINK_RATIO = 0.5            # bei gleichem Release nicht unter 50 % fallen
OFFICIAL_SAMPLE = 40              # Stichproben gegen die offizielle API
MAX_OFFICIAL_MISMATCH = 0.2       # höchstens 20 % der Stichproben dürfen abweichen

SET_ID = re.compile(r"""^\s*id:\s*['"]([^'"]+)['"]""", re.M)


class Failed(Exception):
    pass


# --- Git: welche Karten und Sets haben sich geändert -------------------------

def git(cdb, *args):
    return subprocess.run(["git", "-C", cdb, *args], check=True,
                          capture_output=True, text=True).stdout


_set_cache = {}


def set_id(cdb, rev, set_file):
    key = (rev, set_file)
    if key not in _set_cache:
        try:
            m = SET_ID.search(git(cdb, "show", f"{rev}:{set_file}"))
        except subprocess.CalledProcessError:
            m = None
        _set_cache[key] = m.group(1) if m else None
    return _set_cache[key]


def card_id(cdb, rev, path):
    """data/<Serie>/<Set>/<Nummer>.ts -> <setId>-<Nummer>"""
    parts = path.split("/")
    sid = set_id(cdb, rev, "/".join(parts[:3]) + ".ts")
    return f"{sid}-{Path(parts[3]).stem}" if sid else None


def changes(cdb, base, edge):
    out = git(cdb, "diff", "--name-status", "-M", base, edge, "--", "data")
    changed, removed, sets = set(), set(), set()
    for line in out.splitlines():
        status, *paths = line.split("\t")
        kind = status[0]
        olds, news = [], []
        if kind == "R":
            olds, news = [paths[0]], [paths[1]]
        elif kind == "D":
            olds = paths
        else:
            news = paths
        for p in olds + news:
            if not p.endswith(".ts"):
                continue
            depth = len(p.split("/"))
            if depth == 3:
                rev = base if p in olds else edge
                sid = set_id(cdb, rev, p)
                if sid:
                    sets.add(sid)
        for p in news:
            if p.endswith(".ts") and len(p.split("/")) == 4:
                cid = card_id(cdb, edge, p)
                if cid:
                    changed.add(cid)
                    sets.add(cid.rsplit("-", 1)[0])
        for p in olds:
            if p.endswith(".ts") and len(p.split("/")) == 4:
                cid = card_id(cdb, base, p)
                if cid:
                    removed.add(cid)
                    sets.add(cid.rsplit("-", 1)[0])
    removed -= changed  # umbenannt und wieder angelegt
    return changed, removed, sets


# --- HTTP ---------------------------------------------------------------------

errors = []


def get(url):
    last = "zu viele Wiederholungen"
    for attempt in range(5):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (429, 502, 503, 504):
                time.sleep(3 * (attempt + 1))
                continue
            errors.append(f"{url}: HTTP {e.code}")
            return None
        except urllib.error.URLError as e:
            last = e
            time.sleep(2)
            continue
        except Exception as e:  # Zeitüberschreitung, Verbindungsfehler
            last = e
            time.sleep(2)
    errors.append(f"{url}: {last}")
    return None


# --- Vergleich ----------------------------------------------------------------

def cm_id(d):
    return ((d.get("pricing") or {}).get("cardmarket") or {}).get("idProduct")


def comparable_card(d):
    out = {k: v for k, v in d.items() if k not in IGNORE}
    out["_cmId"] = cm_id(d)
    if out.get("variants_detailed"):
        out["variants_detailed"] = [
            {k: v for k, v in x.items() if k != "pricing"}
            for x in out["variants_detailed"]]
    return out


def changed_fields(a, b):
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def compare_card(base_url, edge_url, lang, cid):
    old = get(f"{base_url}/v2/{lang}/cards/{cid}")
    new = get(f"{edge_url}/v2/{lang}/cards/{cid}")
    if old is None and new is None:
        return None
    if new is None:
        return ("missing", lang, cid, None)
    if old is None:
        entry = {k: v for k, v in new.items() if k != "updated"}
        entry["pricing"] = {"cardmarket": (new.get("pricing") or {}).get("cardmarket")}
        return ("added", lang, cid, entry)
    fields = changed_fields(comparable_card(old), comparable_card(new))
    if not fields:
        return None
    entry = {f: new.get(f) for f in fields if f != "_cmId"}
    if "_cmId" in fields:
        entry["pricing"] = {"cardmarket": (new.get("pricing") or {}).get("cardmarket")}
    return ("changed", lang, cid, entry)


def compare_set(base_url, edge_url, lang, sid):
    old = get(f"{base_url}/v2/{lang}/sets/{sid}")
    new = get(f"{edge_url}/v2/{lang}/sets/{sid}")
    if new is None:
        return None
    if old is None:
        return (lang, sid, new)
    ignore = {"updated"}
    a = {k: v for k, v in old.items() if k not in ignore}
    b = {k: v for k, v in new.items() if k not in ignore}
    fields = changed_fields(a, b)
    return (lang, sid, {f: new.get(f) for f in fields}) if fields else None


def official_matches_base(base_url, ids):
    """Stichprobe: entspricht der selbst gebaute Release-Server der offiziellen API?"""
    sample = random.Random(0).sample(sorted(ids), min(OFFICIAL_SAMPLE, len(ids)))
    mismatches = 0
    checked = 0
    for cid in sample:
        a = get(f"{base_url}/v2/en/cards/{cid}")
        b = get(f"{OFFICIAL}/en/cards/{cid}")
        if a is None and b is None:
            continue
        checked += 1
        if a is None or b is None or changed_fields(comparable_card(a), comparable_card(b)):
            mismatches += 1
    return checked, mismatches


# --- Ablauf -------------------------------------------------------------------

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--cdb", required=True, help="Klon von cards-database")
    p.add_argument("--release-tag", required=True)
    p.add_argument("--base-rev", required=True, help="Commit der offiziellen API")
    p.add_argument("--edge-rev", required=True)
    p.add_argument("--base-url", required=True)
    p.add_argument("--edge-url", required=True)
    p.add_argument("--out", required=True, help="Zielordner, z. B. docs")
    p.add_argument("--skip-official-check", action="store_true")
    a = p.parse_args()

    out_dir = Path(a.out)
    started = time.time()

    # 1. Die Server laufen und kennen eine bekannte Karte.
    for url in (a.base_url, a.edge_url):
        probe = get(f"{url}/v2/en/cards/base1-4")
        if not probe or probe.get("name") != "Charizard":
            raise Failed(f"Server {url} liefert keine gültigen Daten")

    changed, removed, sets = changes(a.cdb, a.base_rev, a.edge_rev)
    print(f"Git: {len(changed)} geänderte, {len(removed)} gelöschte Kartendateien, "
          f"{len(sets)} betroffene Sets")

    # 2. Karten und Sets vergleichen.
    jobs = [(lang, cid) for cid in sorted(changed | removed) for lang in LANGS]
    with ThreadPoolExecutor(max_workers=8) as ex:
        card_results = [r for r in ex.map(
            lambda j: compare_card(a.base_url, a.edge_url, *j), jobs) if r]
        set_results = [r for r in ex.map(
            lambda j: compare_set(a.base_url, a.edge_url, *j),
            [(lang, sid) for sid in sorted(sets) for lang in LANGS]) if r]

    if errors:
        raise Failed(f"{len(errors)} fehlgeschlagene Abfragen, z. B. {errors[0]}")

    cards = {lang: {} for lang in LANGS}
    removed_out = {lang: [] for lang in LANGS}
    unexpected_missing = 0
    for kind, lang, cid, entry in card_results:
        if kind == "missing":
            removed_out[lang].append(cid)
            if cid not in removed:
                unexpected_missing += 1
        else:
            cards[lang][cid] = entry
    set_out = {lang: {} for lang in LANGS}
    for lang, sid, entry in set_results:
        set_out[lang][sid] = entry

    total = sum(len(v) for v in cards.values())
    print(f"Ergebnis: {total} Kartenkorrekturen, "
          f"{sum(len(v) for v in removed_out.values())} entfernt, "
          f"{sum(len(v) for v in set_out.values())} Set-Korrekturen")

    # 3. Plausibilität.
    if total > MAX_CARD_CORRECTIONS:
        raise Failed(f"{total} Korrekturen sind unplausibel viele")
    if unexpected_missing > MAX_UNEXPECTED_MISSING:
        raise Failed(f"{unexpected_missing} Karten fehlen im edge-Server ohne Löschung")
    if changed and total == 0 and not any(removed_out.values()):
        print("Hinweis: Dateien geändert, aber für de/en keine Unterschiede")

    previous = out_dir / "corrections.json"
    if previous.exists():
        prev = json.loads(previous.read_text())
        prev_total = sum(len(v) for v in prev.get("cards", {}).values())
        if (prev.get("base") == a.base_rev and prev_total > 100
                and total < prev_total * MIN_SHRINK_RATIO):
            raise Failed(f"Korrekturen fallen von {prev_total} auf {total}, "
                         "ohne dass die offizielle API aktualisiert wurde")

    official = None
    if not a.skip_official_check and changed:
        checked, mismatches = official_matches_base(a.base_url, changed)
        official = {"checked": checked, "mismatches": mismatches}
        print(f"Stichprobe offizielle API: {mismatches} von {checked} weichen ab")
        if checked and mismatches / checked > MAX_OFFICIAL_MISMATCH:
            raise Failed("Der Release-Server entspricht nicht der offiziellen API. "
                         "Vermutlich wurde ihr Stand falsch ermittelt.")

    # 4. Schreiben.
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()
    doc = {
        "formatVersion": 1,
        "generated": now,
        "release": a.release_tag,
        "base": a.base_rev,
        "edge": a.edge_rev,
        "cards": cards,
        "removedCards": removed_out,
        "sets": set_out,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    body = json.dumps(doc, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    # Nur bei inhaltlicher Änderung neu schreiben, damit Git nicht jede Nacht
    # eine neue Version der großen Datei speichert.
    if previous.exists():
        prev_doc = json.loads(previous.read_text())
        for k in ("generated",):
            prev_doc.pop(k, None)
        if prev_doc == {k: v for k, v in json.loads(body).items() if k != "generated"}:
            body = None
    if body:
        previous.write_text(body)
    (out_dir / "meta.json").write_text(json.dumps({
        "lastRun": now,
        "release": a.release_tag,
        "base": a.base_rev,
        "edge": a.edge_rev,
        "cardCorrections": total,
        "officialCheck": official,
        "durationSeconds": round(time.time() - started),
    }, indent=2) + "\n")
    print("corrections.json " + ("aktualisiert" if body else "unverändert"))


if __name__ == "__main__":
    try:
        main()
    except Failed as e:
        print(f"ABGEBROCHEN: {e}", file=sys.stderr)
        sys.exit(1)
