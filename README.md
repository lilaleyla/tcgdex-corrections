# TCGdex-Korrekturen

Jede Nacht erzeugt eine GitHub Action die Datei `docs/corrections.json`.
Darin steht alles, was im Repo [tcgdex/cards-database](https://github.com/tcgdex/cards-database)
auf `master` schon korrigiert ist, in der offiziellen API aber erst mit dem
nächsten Release ankommt. Die App lädt die Datei über GitHub Pages und legt die
Korrekturen über die Daten der offiziellen API.

Es gibt keinen eigenen Server. Alles läuft auf GitHub.

## Ablauf eines Laufs

1. `cards-database` klonen und das letzte Release-Tag ermitteln (z. B. `v2.49.0`).
2. Das Image `tcgdex/server:edge` laden. Es wird bei jedem Push auf master neu gebaut.
3. Ermitteln, auf welchem Commit die offizielle API steht (`scripts/find_deployed.py`).
   Das ist nicht immer genau das Tag: Am 27.11.2026 stand sie z. B. 10 Commits
   hinter dem Tag. Das Skript liest dazu das Feld `updated` einzelner Karten
   und sucht binär, das sind nur etwa 8 Abfragen.
4. Ein Server-Image für diesen Commit bauen (rund 4 Minuten). TCGdex
   veröffentlicht dafür kein Image. Es wird einmal pro Stand gebaut und danach
   aus dem Cache geladen.
5. Beide Server starten (`scripts/start_servers.sh`). Jeder braucht etwa 1,3 GB
   Arbeitsspeicher, die Runner von GitHub haben 16 GB.
6. Per Git ermitteln, welche Karten und Sets sich seither geändert haben, und beide
   Server auf Deutsch und Englisch vergleichen (`scripts/build_corrections.py`).
7. Bei Änderungen `docs/` committen. Pages liefert die neue Datei dann aus.

Die offizielle API bekommt pro Lauf nur rund 50 Abfragen.

Ein Commit, der keine Kartendateien ändert (z. B. nur Bilder), lässt sich nicht
prüfen. Das Skript rundet dann ab und nimmt den älteren Stand. Das schadet nicht:
Solche Commits ändern keine Kartendaten.

## Sicherungen

Schlägt eine davon an, endet der Lauf mit Fehler, und die zuletzt
veröffentlichte Datei bleibt online. GitHub schickt dann eine E-Mail.

- Beide Server müssen eine bekannte Karte (Glurak, `base1-4`) korrekt liefern.
- Keine einzige Abfrage darf fehlschlagen (404 zählt nicht als Fehler).
- Höchstens 15.000 Kartenkorrekturen.
- Höchstens 100 Karten, die im edge-Server fehlen, ohne dass ihre Datei gelöscht wurde.
- Solange die offizielle API auf demselben Stand bleibt, darf die Zahl der
  Korrekturen nicht unter die Hälfte fallen.
- Stichprobe: Der selbst gebaute Vergleichs-Server muss der offiziellen API
  entsprechen (höchstens 20 % Abweichung).

`docs/meta.json` wird bei jedem Lauf neu geschrieben. Der tägliche Commit hält
das Repo aktiv, sonst schaltet GitHub den Zeitplan nach 60 Tagen ohne Aktivität ab.

## Format von `corrections.json`

```jsonc
{
  "formatVersion": 1,
  "generated": "2026-11-27T03:30:00+00:00",
  "release": "v2.49.0",            // letztes Release-Tag
  "base": "5fbf524…",              // Commit, auf dem die offizielle API steht
  "edge": "f4c5c75…",              // master-Commit, aus dem die Korrekturen stammen
  "cards": {
    "de": {
      "bw10-101": {                // nur die geänderten Felder
        "thirdParty": { "cardmarket": 281122 },
        "pricing": { "cardmarket": { "trend": 32.37, … } }
      }
    },
    "en": { … }
  },
  "removedCards": { "de": [], "en": [] },
  "sets": { "de": { … }, "en": { … } }
}
```

- Fehlt eine Karte in der offiziellen API ganz (z. B. noch ohne deutschen Namen),
  steht sie vollständig in `cards`.
- `pricing` steht nur dabei, wenn sich die Cardmarket-ID geändert hat. Dann ist der
  Preis der offiziellen API falsch, und die App soll diesen hier nehmen.
- Rollt TCGdex die API neu aus, rückt `base` nach, und die Datei wird
  entsprechend kleiner.

## Einrichten

1. Auf GitHub ein **öffentliches** Repo anlegen, z. B. `tcgdex-corrections`.
   GitHub Pages ist bei privaten Repos nur mit einem bezahlten Tarif möglich.
2. Diesen Ordner hochladen:
   ```bash
   git remote add origin git@github.com:<name>/tcgdex-corrections.git
   git push -u origin main
   ```
3. Unter **Settings → Pages**: „Deploy from a branch“, Branch `main`, Ordner `/docs`.
4. Unter **Settings → Actions → General → Workflow permissions**:
   „Read and write permissions“ auswählen, damit die Action committen darf.
5. Unter **Actions → Korrekturen erzeugen → Run workflow** den ersten Lauf starten.

Danach liegt die Datei unter
`https://<name>.github.io/tcgdex-corrections/corrections.json`.

## Lokal testen

Benötigt Docker und Python 3.

```bash
git clone --filter=blob:none https://github.com/tcgdex/cards-database.git /tmp/cdb
TAG=$(git -C /tmp/cdb tag --list 'v*' --sort=-v:refname | head -n1)
docker pull tcgdex/server:edge
REV=$(docker image inspect tcgdex/server:edge --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}')
BASE=$(python3 scripts/find_deployed.py /tmp/cdb "$TAG" "$REV")
git clone --filter=blob:none https://github.com/tcgdex/cards-database.git /tmp/base
git -C /tmp/base checkout --quiet "$BASE"
docker build -t tcgdex-base:release /tmp/base
bash scripts/start_servers.sh tcgdex-base:release tcgdex/server:edge
python3 scripts/build_corrections.py --cdb /tmp/cdb --release-tag "$TAG" --base-rev "$BASE" \
  --edge-rev "$REV" --base-url http://localhost:3001 --edge-url http://localhost:3002 --out docs
docker rm -f tcgdex-base tcgdex-edge
```
