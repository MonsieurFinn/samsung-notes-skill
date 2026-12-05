---
name: samsung-notes
description: Erzeugt echte Samsung-Notes-Dateien (.sdocx) als Antwort - PDFs/Arbeitsblaetter ausfuellen (Textfelder in Tabellenzellen, Kreuze bei Ankreuz-Aufgaben), Lernzettel/Notizen mit Text, Listen, Checklisten, Textfeldern, Bildern. Verwenden, sobald der Nutzer "Samsung Notes", "Samsung-Stil", "Samsung Stil", "Notes-Stil", "Notes Stil", ".sdocx" erwaehnt, oder wenn er eine PDF/ein Arbeitsblatt zum Loesen/Ausfuellen schickt (dann vorher fragen). An/aus mit /samsung-notes an bzw. /samsung-notes aus.
---

# Samsung-Notes-Ausgabe

`<SKILL>` = der Ordner, in dem diese SKILL.md liegt (z.B. `~/.claude/skills/samsung-notes`).
Darin: `tools/` (Python-Skripte), `vorlagen/` (neutrale Vorlagen, nicht aendern), `beispiele/`, `fonts/`.
Statusdatei: `<SKILL>/status.txt` (Inhalt `an` oder `aus`; fehlt sie, gilt `an`).

## 0. An / Aus
- Aufruf mit Argument `aus`: schreibe `aus` in die Statusdatei, bestaetige kurz ("Samsung-Notes-Skill aus. Mit /samsung-notes an wieder einschalten.") und arbeite normal weiter.
- Aufruf mit Argument `an`: schreibe `an` in die Statusdatei, bestaetige kurz.
- Bei automatischer Aktivierung zuerst die Statusdatei lesen. Steht dort `aus`: Skill ignorieren und ganz normal antworten (Ausnahme: der Nutzer verlangt in genau dieser Nachricht ausdruecklich Samsung Notes - dann trotzdem machen).

## 1. Wann automatisch, wann fragen
- Der Nutzer erwaehnt Samsung Notes / Samsung-Stil / Notes-Stil / Samsung Stil: **ohne Rueckfrage** im Samsung-Notes-Stil liefern.
- Der Nutzer sagt nur "loes das", "fuell das aus", schickt eine PDF/ein Arbeitsblatt o.ae. und es ist zu vermuten, dass er es in Samsung Notes will: **zuerst fragen**: "Soll ich das im Samsung-Notes-Stil (als .sdocx-Notiz) machen?" Optionen: "Ja, als Samsung Notiz (Recommended)" / "Nein, normal hier im Chat".
- Inhaltlich Unklares (z.B. ob Begruendungen gewuenscht sind, welche Seiten) nachfragen, nicht raten.

## 2. Werkzeuge
Benoetigt Python 3.10+ mit `pillow`, `pdfplumber`, `pypdf` (`pip install -r <SKILL>/requirements.txt`).
Aufruf immer mit vollem Pfad, z.B. `python "<SKILL>/tools/pdf_note.py" ...`.

### a) PDF / Arbeitsblatt ausfuellen  ->  `tools/pdf_note.py`
1. `python <SKILL>/tools/pdf_note.py info <datei.pdf|datei.sdocx>` -> JSON: Seiten (ab 1), Text, Tabellen mit Zellen in PDF-Punkten, `eingescannt` (true = Seite ist nur ein Bild).
2. Aufgabe loesen. Bei eingescannten Seiten die Seite als Bild rendern und ansehen
   (`pdfplumber.open(p).pages[i].to_image(resolution=150).original.save(...)`), Kaestchen/Zellen per Pixelanalyse finden; Koordinaten in PDF-Punkten = Pixel * 72 / Aufloesung.
3. Antworten-JSON schreiben (Beispiel: `<SKILL>/beispiele/arbeitsblatt_antworten.json` zu `beispiele/arbeitsblatt.pdf`; alle Optionen im Dateikopf von `tools/pdf_note.py`):
   ```json
   {"eintraege": [
     {"seite": 1, "zelle": [0, 3, 2], "text": "MUSS"},
     {"seite": 2, "rect": [500, 190, 512, 202], "kreuz": true, "kreuz_groesse": 42},
     {"seite": 1, "zelle": [0, 5, 1], "kreuz": true}
   ]}
   ```
   - `zelle` = [Tabelle, Zeile, Spalte] aus `info`; `rect` = [x0, oben, x1, unten] in PDF-Punkten.
   - **Ankreuzen immer mit `"kreuz": true`** -> echtes, radierbares Kreuz aus zwei Stiftstrichen
     (Standardstift, #000000, Groesse 15, gerade Linien im 90-Grad-Winkel; `tools/strokes.py`).
     Groesse automatisch: Kaestchen < 60 px -> Kreuz = 90 % des Kaestchens (bleibt innen, Kaestchen genau ausmessen!); groessere Zelle -> 55 % der kleineren
     Zellseite, max. 90 px. Optional `"kreuz_groesse": <px>`. Ist unklar, wie gross das Kreuz sein soll
     (z.B. ungewoehnliche Felder, Kreise, Linien zum Ankreuzen), den Nutzer MIT konkreten Vorschlaegen fragen.
   - Schriftgroesse NICHT angeben: Regel ist automatisch 7; nur wenn der Text einzeilig nicht in die Zelle passt, bis 5 verkleinern, sonst umbrechen. Text bleibt sichtbar in der Zelle, das Feld darf ueberstehen.
   - **Stiftformen** (echte, radierbare Striche, am Geraet bestaetigt). Jeweils mit `"seite"` und `"rect"`, `"zelle"` oder `"suche": "Wortlaut"` (= Textstelle der PDF-Seite):

     | Eintrag | Ergebnis |
     |---|---|
     | `"haken": true` | Haken, Groesse wie beim Kreuz (`"groesse"` in px optional) |
     | `"einkreisen": true` | glatte, exakt geschlossene Ellipse um die Stelle |
     | `"umrahmen": true` | Rechteck mit 8 px Abstand um die Stelle |
     | `"unterstreichen": true` | gerade Linie knapp unter PDF-Text |
     | `"durchstreichen": true` | gerade Linie durch die Mitte von PDF-Text |
     | `"pfeil": "links"/"rechts"/"oben"/"unten"` | Pfeil (120 px, `"laenge"` optional) kommt von dieser Seite und zeigt auf die Stelle |
     | `"pfeil": true, "von": [x,y], "nach": [x,y]` | Pfeil zwischen zwei Punkten (PDF-Punkte) |

     Beispiel: `{"seite": 1, "suche": "Japan", "einkreisen": true}`
   - Eigenen, getippten Text NIE mit Stiftstrichen unter- oder durchstreichen, sondern als Textformat: Texteintrag mit `"unterstrichen": true` bzw. `"durchgestrichen": true`. Stiftlinien nur fuer Text der PDF oder wenn der Nutzer ausdruecklich Handschrift will.
   - Formen um eigene Textfelder am SICHTBAREN Text ausrichten: Samsung zeichnet den Text ca. 40 px rechts vom Feldrand, ca. 0,93 x so breit wie `layout.fit` rechnet, 2 px ueber der Feldmitte.
   - **Textmarker** (echter, radierbarer Markierer-Strich, am Geraet bestaetigt): jeder Eintrag kann `"markieren": true` bekommen.
     - Texteintrag (eigenes Textfeld): der sichtbare Text wird markiert, bei mehreren Zeilen jede Zeile einzeln.
     - PDF-Stelle mit `"suche"` oder `"zelle"`: jede Textzeile der Stelle bekommt einen eigenen Strich.
     - Nur `"rect"` (z.B. Textzeile in einem Bild): genau dieses Rechteck, Hoehe = Textzeile.
     - Optionen: `"markerfarbe"`: `rot`, `orange` (Standard), `tuerkis`, `hellblau`, `lila`, `gelb`, `dunkelblau` oder Hex; `"deckkraft"`: Prozent (Standard 50).
     - Immer der ECKIGE Markierer (rund nur auf ausdruecklichen Wunsch). Farbe passend zum Fall; Gelb nur auf Wunsch, Dunkelblau selten, Schwarz nie.
     - Dicke und Ueberstand (je 0,25 x Strichbreite) rechnet der Code selbst, nicht angeben.
     - Wichtige Angaben lieber markieren als unterstreichen.
4. `python <SKILL>/tools/pdf_note.py fill <datei.pdf|datei.sdocx> <antworten.json> <ausgabe.sdocx>`
   - Eingabe .pdf: neue Notiz, jede nicht-leere PDF-Seite untereinander (leere Seiten werden weggelassen).
   - Eingabe .sdocx: vorhandene Samsung-Notiz (mit importierter PDF) wird ergaenzt.
   - Bestaetigt: 1 und 2 PDF-Seiten. Bei 3+ Seiten dem Nutzer sagen, dass das noch ungetestet ist.

### b) Notiz ohne PDF (Lernzettel, Zusammenfassung, Antworttext)  ->  `tools/text_note.py`
`python <SKILL>/tools/text_note.py <notiz.json> <ausgabe.sdocx>`; Format im Dateikopf von `tools/text_note.py`, Beispiel `<SKILL>/beispiele/lernzettel.json`.
Fliesstext mit Groesse 7 (Standard), Ueberschriften z.B. Groesse 11-12 fett, Listen (punkt/nummer/check/check_erledigt), Markierungen, freie Textfelder, Bilder ohne Anker (bevorzugt).

## 3. Ausgabe
- Datei im aktuellen Arbeitsordner unter `ausgaben/<sprechender_name>.sdocx` speichern (Ordner anlegen, falls noetig), nicht im Skill-Ordner.
- Wenn ein Werkzeug zum Senden von Dateien an den Nutzer verfuegbar ist (z.B. SendUserFile bei Remote Control), die Datei damit schicken; sonst den Pfad nennen. Der Nutzer oeffnet sie auf dem Galaxy-Geraet in Samsung Notes.
- Kurz sagen, was ausgefuellt wurde und wo Unsicherheiten sind.

## 4. Grenzen (ehrlich sagen)
- Inoffiziell: Das Dateiformat ist nicht dokumentiert; Samsung-Notes-Updates koennen es aendern.
- Stiftstriche: Kreuze, Haken, Kreise, Rahmen, Linien und Pfeile; dazu der Textmarker. Freie Handschrift (Woerter schreiben) ist nicht eingebaut.
- PDFs mit mehr als 2 Seiten sind noch nicht am Geraet bestaetigt.
- Braucht eine Umgebung, in der lokale Python-Skripte laufen (Claude Code: Desktop-App, CLI, auch per Remote Control).
