# Automatische Tests, Stand 9.12.2026

Zwei Testreihen laufen bei jedem Pull Request auf `main` und nach jedem Push auf `main` (`.github/workflows/tests.yml`). Der Check `e2e` ist Pflicht, bevor etwas auf `main` kommt (Ruleset «main»). Beide arbeiten nur mit simulierten Antworten, ohne Schlüssel und ohne Kosten.

```
node --test tests/server.test.js
python tests/e2e.py
```

## Was geprüft wird

### `tests/server.test.js` (32 Tests, nur Node)

Startet `server.js` als eigenen Prozess gegen einen simulierten Anbieter im Test.

- **Ausliefern:** Seite kommt an, kein Zugriff ausserhalb von `public/`, kaputte Adressen bringen den Server nicht zu Fall, ausserhalb von `/api/` nur Lesen.
- **Zugang:** ohne oder mit falschem Passwort keine Anfrage an den Anbieter, `/api/config` verrät nichts.
- **Bremse:** pro Browser (`x-dw-client`) mit Obergrenze pro Adresse; eine Klasse hinter einer Schuladresse bremst sich nicht gegenseitig; erfundene Kennungen und erfundene Adressen (`X-Forwarded-For`, `X-Real-IP`) umgehen sie nicht; Passwort raten bleibt pro Adresse gebremst; auf Railway zählt `X-Real-IP`.
- **Grenzen:** zu lange Eingabe, zu grosse Anfrage, ungültiges JSON, keine Modellwahl ohne `ALLOW_MODEL_CHOICE`, CORS nur für erlaubte Herkunft.
- **Fehler beim Anbieter:** Meldung ohne Schlüssel, auch nicht teilweise, auch nicht im Log; kaputte Antwort; Anbieter ohne JSON-Modus; Anbieter schweigt oder bleibt mitten in der Antwort hängen (504 nach `UPSTREAM_TIMEOUT_MS`), andere Anfragen laufen derweil weiter.

### `tests/e2e.py` (Playwright, Abschnitte A bis P)

| | Abschnitt | Worum es geht |
|---|---|---|
| A | Claude-Modus | alle Funktionen über die Artefakt-Fähigkeit `sample`, Import aller Formate, Exporte, kein seitliches Scrollen bei mehreren Breiten |
| B | Server-Modus | Passwort, Verbindungstest, Modellwahl, gleiche Browser-Kennung über Anfragen und Neuladen |
| C | Direktmodus | Modelle abrufen, Verbindungstest, verständliche Meldung bei falscher Adresse, Export als Datei |
| D | Touch, 390 px | Auswahlleiste nach Tippen, Knöpfe mindestens 44 px hoch, kein seitliches Scrollen |
| E | Antworten ohne sauberes JSON | verschiedene Formate werden gelesen, Unlesbares lässt die Landkarte stehen |
| F | Beschädigter oder alter Speicher | sieben kaputte Zustände, Seite bleibt bedienbar |
| G | Fremder Inhalt wird nie zu HTML | Modell, Datei und Speicher, auch in Attributen |
| H | Tauglich als Claude-Artefakt | nur erlaubte Skripte, keine fremden Anfragen, keine Browser-Dialoge |
| I | Einbau in GymiMate | `window.DENKWERKSTATT`: Endpunkt, Header, Stufe, Modi, Kontext, Meldungen |
| J | Projekte | anlegen, wechseln, umbenennen, löschen, früheren Zustand übernehmen |
| K | Lange Dokumente | Landkarte in Teilen, nichts geht verloren |
| L | Import und Daten für die KI | Abschnitte, Markierungen auch über Absätze, Abgleich behält jeden Abschnitt |
| M | Didaktik und Schreibweg | erst selbst denken, bearbeitete Denkanstösse bleiben, eigener Text ist geschützt |
| N | Fehler mitten in der Arbeit, Schlüssel | Anbieter fällt aus, Text bleibt; Schlüssel nur an den Anbieter, ohne «merken» nicht dauerhaft, nie in Export oder Meldung |
| O | Tastatur und Bedienbarkeit | jedes Bedienelement hat einen Namen, Dialoge mit Tab und Esc, «Datei öffnen» ohne Maus |
| P | Zeitlimit im Browser | nach 200 s verständliche Meldung, Knopf wieder bereit |

Neue Prüfungen werden mit einer Gegenprobe abgesichert: Ein absichtlich eingebauter Fehler muss sie zum Anschlagen bringen.

## Was die Tests gefunden haben (alle behoben)

- Unvollständiger Speicher liess die Seite beim Laden abstürzen.
- Das Serverpasswort liess sich unbegrenzt raten.
- Der Server-Schlüssel konnte ganz oder teilweise in Fehlermeldungen erscheinen.
- Ein Schlüssel, den der Anbieter in seiner Fehlermeldung wiederholt, stand im Klartext auf der Seite.
- Beim Einbau in GymiMate verwies eine Meldung auf Einstellungen, die es dort nicht gibt; ungültige `modi` versteckten den Moduswechsel.
- Markieren konnte den Text zerstören; Markierungen über Absätze wurden nie angezeigt.
- «Datei öffnen» war ohne Maus nicht erreichbar.
- Nach 180 s kam eine englische Meldung; im Direktmodus wartete die Seite unbegrenzt.
- Die Bremse liess sich mit erfundenen Adressen umgehen, und eine Klasse hinter einer Schuladresse bremste sich selbst aus.

## Was nicht automatisch geprüft wird

- **Qualität echter Modellantworten.** Dafür gibt es den Echttest (`tests/live_check.py`, Berichte in diesem Ordner). Änderungen an `RULES`, `LEVEL` und `TASK` immer damit prüfen.
- **Railway selbst.** Offen ist, ob Railway ein vom Client mitgeschicktes `X-Real-IP` überschreibt. Prüfen nach einem Deploy: 25 Anfragen mit je einem anderen erfundenen `X-Real-IP` und derselben Browser-Kennung; die letzten müssen 429 ergeben.
- **Echte Geräte.** Touch wird im Browser nachgestellt, nicht auf einem Handy geprüft.
- **Bildschirmleser.** Geprüft werden Namen, Zustände und Tastaturbedienung, nicht die tatsächliche Ansage.
