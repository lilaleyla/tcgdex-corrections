"""Ermittelt, auf welchem Commit von cards-database die offizielle API steht.

Die API wird nicht genau zum Release-Tag ausgerollt, sondern manchmal auch
später. Sie verrät ihren Stand nicht direkt, aber jede Karte hat ein Feld
`updated`: das Datum des letzten Commits, der die Kartendatei geändert hat.

Für einen Commit C nehmen wir eine Kartendatei, die C geändert hat. Ist deren
`updated` in der offiziellen API mindestens so neu wie C, enthält die API C.
Über die Commits seit dem letzten Tag wird binär gesucht, das kostet nur ein
paar Abfragen.

Aufruf: find_deployed.py <cards-database> <tag> <edge-commit>
Gibt den Commit aus, auf dem die offizielle API steht.
"""
import datetime as dt
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

OFFICIAL = "https://api.tcgdex.net/v2"
USER_AGENT = "tcgdex-corrections"
SET_ID = re.compile(r"""^\s*id:\s*['"]([^'"]+)['"]""", re.M)


def git(cdb, *args):
    return subprocess.run(["git", "-C", cdb, *args], check=True,
                          capture_output=True, text=True).stdout


def parse_date(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def official_updated(card_id):
    for lang in ("en", "de"):
        req = urllib.request.Request(f"{OFFICIAL}/{lang}/cards/{card_id}",
                                     headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return parse_date(json.load(r)["updated"])
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
    return None


def probe_cards(cdb, commit):
    """Karten-IDs, die dieser Commit geändert oder angelegt hat."""
    out = git(cdb, "diff-tree", "--no-commit-id", "--name-only", "-r",
              "--diff-filter=AM", f"{commit}^", commit, "--", "data")
    for path in out.splitlines():
        parts = path.split("/")
        if len(parts) != 4 or not path.endswith(".ts"):
            continue
        try:
            set_src = git(cdb, "show", f"{commit}:{'/'.join(parts[:3])}.ts")
        except subprocess.CalledProcessError:
            continue
        m = SET_ID.search(set_src)
        if m:
            yield f"{m.group(1)}-{Path(parts[3]).stem}"


def contains(cdb, commit):
    """True/False, ob die API den Commit enthält; None, wenn nicht prüfbar."""
    date = parse_date(git(cdb, "show", "-s", "--format=%cI", commit).strip())
    for tries, cid in enumerate(probe_cards(cdb, commit)):
        if tries >= 3:
            break
        updated = official_updated(cid)
        if updated is not None:
            return updated >= date
    return None


def main():
    cdb, tag, edge = sys.argv[1:4]
    commits = git(cdb, "rev-list", "--first-parent", "--reverse",
                  f"{tag}..{edge}").split()
    # Nur Commits, die Kartendateien ändern, lassen sich prüfen.
    lo, hi = 0, len(commits)   # Antwort: die ersten `lo` Commits sind enthalten
    checks = 0
    while lo < hi:
        mid = (lo + hi) // 2
        # vom Mittelpunkt aus den nächsten prüfbaren Commit suchen
        result = None
        for j in range(mid, hi):
            result = contains(cdb, commits[j])
            checks += 1
            if result is not None:
                mid = j
                break
        if result is None:
            hi = mid          # dazwischen nichts prüfbar: konservativ abrunden
        elif result:
            lo = mid + 1
        else:
            hi = mid
    deployed = commits[lo - 1] if lo else git(cdb, "rev-parse", f"{tag}^{{commit}}").strip()
    print(f"{lo} von {len(commits)} Commits seit {tag} sind in der offiziellen API "
          f"({checks} Prüfungen)", file=sys.stderr)
    print(deployed)


if __name__ == "__main__":
    main()
