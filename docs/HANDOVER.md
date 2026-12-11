# Übergabe: Topdown-Lieferspiel (Godot + Blender)

Diese Datei fasst den bisherigen Chat für eine neue, lokale Sitzung zusammen. Sie ist
eine Zusammenfassung, kein wörtliches Protokoll. Die Nachrichten des Nutzers stehen
unten, soweit erhalten, im Wortlaut.

## Wer, was, wo

- Der Nutzer schreibt Deutsch (teils gemischt mit Englisch). **Antworten auf Deutsch.**
- **Texte im Spiel bleiben vorerst Englisch.**
- Ziel: ein eigenes Spiel mit Blender + Godot, später auf Steam. Begonnen als
  Top-down-Rennspiel, jetzt ein **Transport-/Liefersimulator mit Rennen als zweitem
  Modus**; Ladung kann im Liefermodus herunterfallen. Langfristig: riesige, komplett
  befahrbare Welt mit vielen Regionen, später Story und mehrere Fahrzeuge.
- Das Spiel ist ein eigenes Werk (eigenes Auto, eigene Karte, eigene Modelle). Keine
  Nachbauten bestehender Spiele.
- Repository: `ferret86/topdown-racing`, Branch `claude/charming-planck-3h41uv`
  (noch nicht auf `main`, kein Pull Request erstellt).
- Lokale Kopie des Nutzers: `K:\Claude Topdown Lieferung` (Windows). `project.godot`
  liegt dort direkt oder in einem Unterordner.

## Feste Regeln des Nutzers

- Wörtlich: „Falls du irgendwelche Dienste nutzt die mich credits nutzen, informiere mich
  bitte zuerst darüber.“ → Kostenpflichtige Dienste (z. B. Higgsfield, SpriteCook) nie
  ohne vorherige Information nutzen. Bisher wurde nichts davon benutzt; alles lief lokal
  mit Godot, Blender (`bpy`), numpy, Pillow und einer OFL-Schrift. In jedem Bericht stand
  bisher der Satz, dass keine Credits verbraucht wurden.
- Keinen Pull Request erstellen, solange der Nutzer nicht danach fragt.
- Berichte sollen sagen, was geprüft wurde und was nicht.

## Stand des Spiels

- Godot 4.5.1 (Forward+, Jolt, 120 Hz Physik), GDScript. Hauptszene `scenes/main.tscn`,
  Logik in `scripts/main.gd`. Skripte per `preload`, keine `class_name`.
- **Welt:** eine Insel, 32,8 × 24,6 km (128 × 96 Kacheln zu 256 m), Ursprung in der
  Inselmitte. Kacheln werden um die Kamera herum nachgeladen (`scripts/world.gd`).
- **Ausgebaut:** die Nordküste (Wüstenküste mit Rennstrecke und 15 Lieferorten,
  Felsküste mit Bögen und Klippen) und der Ort **Dusty Creek**.
- **Nur grob angelegt** (Gelände, Bodenbedeckung, planierte Bauflächen, 113 km
  Fernstraßen): Meridian City, Port Solenne (Hafenstadt im Monaco-Stil), Golden Sands
  (Strand/Hotels), Ironhaven Docks + Ironhaven Industrial (Industrie beim Frachthafen),
  Island Airport, Frostpine, Vulkan, Gebirge, Wiesen und Wälder im Osten.
- **Dusty Creek** (Spielkoordinaten etwa −6800 / −5200, trockener Westen): texanischer
  Präriort, in dem die Karriere startet. Rund 320 Wohnhäuser, 80 Geschäfte, etwa 5000
  Objekte, 26 Straßen. Stadtkern mit Ladenzeilen um einen Gerichtsplatz, Highway-Streifen
  (Motel, Tankstelle, Werkstatt, Futterhandel, Diner, Silo, Baumwoll-Entkörnung), Schule
  mit Footballfeld, Kirche mit Friedhof, Rodeoplatz, Schrottplatz, Trailerpark, Ölfeld,
  Weiden, Miller Ranch. Grundstücke werden einzeln in unterschiedlicher Größe und Form
  zugeschnitten. Acht Lieferpunkte im Ort; Start an „DUSTY CREEK GARAGE“.
- **Lieferungen:** Aufträge gehen an Orte im Umkreis von 7 km (`JOB_RANGE` in
  `scripts/delivery.gd`).

## Wichtige Dateien

| Datei | Zweck |
|---|---|
| `tools/build_world.py` | Erzeugt die ganze Welt: Gelände, Straßen, Orte, Kacheln, `world.json`, Karte. Enthält `SITE_DEFS`, `DC_STREETS`, `_layout_dusty_creek()` (Grundstücks- und Ladenzeilen-Generator). |
| `tools/build_assets.py` | Erzeugt alle Modelle mit Blender-Python. `build_town()` baut `assets/models/town.glb` (rund 150 Modelle; `town_p_*` sind Kleinteile ohne Kollision). |
| `scripts/world.gd` | Lädt Kacheln, zeichnet Gelände, Wasser, Orte. `_spawn_buildings()` zeichnet Ortsobjekte je Kachel als MultiMesh. |
| `scripts/main.gd`, `scripts/delivery.gd` | Spielablauf, Entwickler-Argumente, Lieferaufträge. |
| `shaders/sand.gdshader` | Boden aller Regionen (Sand, Prärie, Rasen, Asphalt, Fels, Schnee, Asche). |
| `assets/world/` | `tiles.bin` + `tiles_00.bin`, `tiles_01.bin` (zusammen ca. 76 MB), `world.json`, `overview.png`. |
| `docs/island_map.png` | Beschriftete Inselkarte. |
| `README.md` | Ausführliche technische Beschreibung. |

## Arbeitsabläufe

- **Welt neu bauen:** `python tools/build_world.py` (alle Kerne, etwa 4–5 Minuten).
  Nur ein Gebiet: Umgebungsvariable `ONLY="x,z,radius"` in Spielkoordinaten, z. B.
  `ONLY="-6800,-5200,2300"` für Dusty Creek (etwa 20–60 Sekunden). Der Generator nutzt
  `multiprocessing` mit `fork`; **unter Windows gibt es kein `fork`** – dort entweder in
  WSL bauen oder das Skript auf `spawn` umstellen.
- **Modelle neu bauen:** braucht das Python-Paket `bpy` (bisher 5.3.1). Jede
  `build_*()`-Funktion in einem eigenen Python-Prozess starten, z. B.
  `cd tools` und dann `python -c "import build_assets as b; b.build_town()"`.
  Gebäudefront ist Blender −Y = Godot +Z.
- **Nach Änderungen an Modellen oder Welt:** `godot --headless --import`.
- **Entwickler-Argumente** (immer hinter `--`): `--autopilot`, `--delivery-test[=speed]`,
  `--start-place=<index>`, `--no-ui`, `--menu-shot=<vorhandener Ordner>`,
  `--view=x,y,z,tx,ty,tz`, `--shots=<ordner>`, `--shot-times=a,b`, `--ui=…`.
- In der Cloud-Sitzung gab es keine Grafikkarte; Bilder wurden mit Software-Rendering
  erzeugt (3–4 Minuten pro Bild). Lokal mit GPU geht das direkt.
- **Git:** auf `claude/charming-planck-3h41uv` arbeiten, committen und pushen.

## Bekannte Schwächen und offene Punkte

- **Nie geprüft:** Fahren von Hand, Gamepad, Leistung auf echter Grafikkarte –
  besonders in Dusty Creek mit rund 5000 Objekten.
- Der Test-Autopilot fährt Luftlinie und bleibt im Ort an Häusern hängen; eine komplette
  Lieferung durch den neuen Ort ist deshalb nicht durchgefahren worden.
- Der erste Auftrag kann bis 7 km weit führen (z. B. West Pier); für den Spielstart wären
  kurze Aufträge im Ort wohl besser. Vorgeschlagen, vom Nutzer nicht beantwortet.
- Das Auto hinterlässt auf Asphalt Sandspuren und Staub.
- Trailerpark: noch recht viele normale Häuser zwischen den Trailern.
- Rasenflächen sehr kräftig grün gegen die Prärie.
- Am Bordstein geparkte Autos verengen die Main Street.
- Briefkästen, Mülltonnen, Tiere und andere Kleinteile haben keine Kollision.
- Das Repo wächst bei jedem Weltneubau um etwa 75 MB; die Weltdaten sollten
  irgendwann aus dem Repo heraus.
- Eine Jolt-Warnung („job system exceeded the maximum number of jobs“) trat einmal im
  Hochgebirge auf und wurde nicht untersucht.
- **Offene Frage an den Nutzer:** KI-Gegner in den Rennen oder Zeitfahren?
- **Angebot ohne Antwort:** den Stand per Pull Request auf `main` bringen.

## Ideen, die besprochen, aber noch nicht beauftragt sind

- Die übrigen Orte ausbauen (Generator für Grundstücke und Ladenzeilen ist
  wiederverwendbar, jeder Ort braucht eigene Modelle).
- Ein Hillbilly-Dorf im Appalachen-Stil im feuchten Osten.
- Wälder, Passstraßen im Gebirge.
- Eigene Reifenspuren für Asphalt.
- Animierte Lieferaufträge, Story, mehrere Fahrzeuge.

## Nachrichten des Nutzers

Aus den ersten Sitzungen sind nur Inhalt und einzelne Zitate erhalten:

- Erster Auftrag: Top-down-Rennspiel mit Blender + Godot, später Steam; dabei der Satz
  zu Credits (siehe oben).
- Wünsche nach Küsten-/Wasser-Shader, detailliertem Auto, Renn-UI, Transportsimulator mit
  Rennen, riesiger Welt, Kachelsystem, Felsküste samt Nachbesserungen.
- „Schau dir die Bilder noch einmal genau an. Die Oberflächen und die Texturen sollten
  zueinander passen. An der Felswand muss nicht unbedingt eine Höhle sein. Die Gegend soll
  wirklich malerisch schön und logisch aufgebaut sein“

Danach im Wortlaut:

1. „Wie würdest du die übrigen Regionen anordnen ?“
2. „Eine richtige Stadt wäre noch toll. Auch eine Hafenstadt wie Monaco entlang einem
   Hafen an der Küste. Vielleicht auch Solch ein typisches hill-billy usa vorstädtchen.
   Hier könnte das Spiel vielleicht sogar starten. Neben der Hafenstadt könnte ein
   größeres strandareal mit Hotels und tourismuslocations befinden. Die Spielwelt könnte
   auf einer großen Insel stattfinden. So könnte es auch ein Industriehöfen mit Industrie
   geben sowie irgendwo einen Flughafen etc“
3. „Wie groß müsste die Karte sein, damit wir einen Flughafen in realistischer Größe
   unterbringen können ? Gern können wir die Insel noch größer gestalten.“
4. „Ja bitte mache das“
5. „Dann los bitte. Das Industriegebiet sollte in der Nähe des Frachthafens liegen“
6. „Ist dusty creek der typische texanische hillbilly ort ?“
7. „ja bitte“ (auf den Vorschlag, Dusty Creek in den trockenen Westen zu verlegen und
   texanisch umzubauen)
8. „städte und orte sollten sehr viel detailierter sein und noch mehr gebäude besitzen.
   grundstücke müssen nicht gleich groß und nicht gleich geformt sein.“
9. „lass uns das spiel bitte von github auf meine festplatte bringen“
10. „das prjekt befindet sich nun in C:\Windows\System32\cmd.exe“, dann korrigiert:
    „K:\Claude Topdown Lieferung“
11. „ich werde eine neue sitzung für die lokale bearbeitung erstellen. bitte erstelle eine
    datei, die ich der neuen sitzung übergeben kann mit unserem chat“

## Letzte Commits auf dem Branch

- Rebuild Dusty Creek in detail: downtown, irregular parcels, 150 models
- Move Dusty Creek to the dry west and rebuild it as a Texan prairie town
- Build Dusty Creek, the town the career starts in
- Insel mit 32 × 24 km, Felsküste überarbeitet (frühere Commits)

## Vom Nutzer übermittelte Bilder

Im ganzen Chat hat der Nutzer genau drei Bilder geschickt, alle in der ersten
Nachricht ("Let's use blender and Godot to make a racing game look like this.").
Es sind Handy-Screenshots eines Videos eines anderen Entwicklers
(Bildunterschrift: "Песчаная карта с морем в моей игре" = "Sandkarte mit Meer in
meinem Spiel").

**Nur Vorlage für Aussehen und Stimmung.** Die Bilder zeigen ein fremdes Spiel:
nichts daraus kopieren, nicht ins Spiel, nicht auf die Steam-Seite. Der Ordner
`docs/reference/` gehört nicht zum Spiel-Export.

| Bild | Was zu sehen ist |
| --- | --- |
| ![Vorlage 1](reference/user_image_1.jpg) | `reference/user_image_1.jpg` – Weißer Wagen driftet über einen Sandstrand, Blick schräg von oben. Staubfahne hinter dem Wagen, Reifenspuren im Sand, Schatten einer Palme, türkisfarbenes flaches Wasser mit Schaumkante, dahinter dunkleres tiefes Wasser mit Glitzern. |
| ![Vorlage 2](reference/user_image_2.jpg) | `reference/user_image_2.jpg` – Derselbe Wagen an der Wasserkante. Deutliche, geschwungene Reifenspuren als Rillen im Sand, Schaumflecken am Ufer, weicher Übergang Sand → türkis → dunkelblau. |
| ![Vorlage 3](reference/user_image_3.jpg) | `reference/user_image_3.jpg` – Wüste im Inland: Dünen mit weichem Licht und langen Schatten, kantige Low-Poly-Felsen, kleine dunkle Grasbüschel, Strommasten mit Leitungen, Staubfahne hinter dem Wagen. |

Was daraus ins Spiel übernommen wurde (als Stil, nicht als Kopie): die schräge
Kamera von oben, warmer Sand mit Reifenspuren und Staub, das Wasser mit
Schaumkante und Farbverlauf, kantige Felsen, Büschel und Strommasten in der
Wüste. Die spätere Kritik des Nutzers bezog sich auf diese Bilder: "Schau dir
die Bilder noch einmal genau an. Die Oberflächen und die Texturen sollten
zueinander passen."
