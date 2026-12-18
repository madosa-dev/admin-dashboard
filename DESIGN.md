# Design

Zwei getrennte Welten:
- **Admin-Seiten** (alles, was `base.html` erweitert, auch Familie/Einkaufen/Bücher/Tonies → Einrichten): nur `app/static/admin.css`,
  Abschnitt „Admin: Leitstand“ unten.
- **Familien-Seiten** (Familie, Kalender, Einkaufen und Bücher am Handy, Einkaufs-Anmeldung, Tonies samt geteilter Liste): `app/static/style.css` als Grundlage
  plus `app/static/family.css`. Alles bis „Admin: Leitstand“ beschreibt diese Seiten.

Wer an `style.css` dreht, ändert die Familien-Seiten, nicht die Admin-Seiten.

## Farben

Alle Farben in OKLCH, Neutraltöne warm getönt (Farbton 70–85, Chroma ≤ 0.012). Kein reines Schwarz oder Weiß,
außer der Malfläche (Papier) und dem Ruhemodus-Vorhang.

| Token | Hell | Dunkel | Wofür |
|---|---|---|---|
| `--bg` | `oklch(0.966 0.006 85)` | `oklch(0.165 0.006 70)` | Seitenhintergrund |
| `--surface` | `oklch(0.995 0.003 85)` | `oklch(0.212 0.007 70)` | Kacheln, Karten |
| `--surface-2` | `oklch(0.94 0.008 85)` | `oklch(0.255 0.008 70)` | Gedrückt, Einlagen |
| `--text` / `--muted` | `0.25` / `0.5` | `0.93` / `0.69` | Text, Nebentext |
| `--primary` | Tinte `oklch(0.27 0.014 70)` | `oklch(0.93 0.008 85)` | Hauptknöpfe, „heute“, Häkchen |
| `--link`, `--focus` | Blau, Farbton 256 | Blau, Farbton 250 | Textlinks, Fokusring, Diagrammlinien |
| `--ok` / `--warn` / `--err` | je mit `-bg` | je mit `-bg` | Status |

Nur auf der Familien-Seite: `--kita-*` (Kita zu, warmes Orange), `--hol-ink` (Feiertag, Rosé),
`--school` (Ferien-Balken, Blau), `--tone-*` (Mülltonnen), `--kid` (Farbe je Kind, aus `CHILD_COLORS`).

Strategie: zurückhaltend. Bedienelemente sind tintenfarben, Farbe tragen nur Daten.

## Schrift

- Familie: `ui-rounded` (SF Pro Rounded auf dem iPad), sonst `system-ui`.
- Basis 15 px. Uhr 2.9rem/700, Kacheltitel .8rem/650 in Versalien, Fließtext .92rem, Raster .72rem.
- Zahlen in Uhr, Zeiten und Kalender mit `tabular-nums`.
- Eingabefelder auf Touch-Geräten 16 px (iOS zoomt sonst hinein).

## Bausteine

- **Kachel** `.tile`: Fläche, 1 px Linie, Radius 18 px, Kopf mit Icon und stillem Titel. Keine Kachel in der Kachel.
- **Icon** `icon('name')` aus `templates/family/_icons.html`: 24er-Raster, Linie 1.8, runde Enden, erbt die Textfarbe.
- **Icon-Knopf** `.ibtn`: 44 × 44 px, `.solid` für die Hauptaktion.
- **Monatsraster** `month_grid` aus `_month.html`: Haarlinien statt Kästchen; heute = gefüllter Kreis;
  Kita zu = getönte Zelle; Ferien = Balken am Zellenboden; Kinder = Punkte oben rechts.
- **Termine**: eine Zeile je Termin, Antippen klappt Zeit, Ort, Kalender auf.
- **Bringt/holt** `ho.row` aus `_handover.html`: zwei Pillen je Kita-Tag, Antippen klappt die Personen als Chips auf;
  offen = gestrichelter Rand mit „?“. Wochenplan im Kalender, Ausnahmen je Tag.
- **Anzieh-Hinweis** `.fam-wear` in der Kopfzeile: höchstens vier Symbole mit je einem Wort, zweizeilig statt breiter;
  Antippen zeigt die Begründung (gefühlte Temperatur, Regen, Wind, UV). Regeln in `tools/family/wear.py`.
- **Tagesbild** `dy.body` aus `_day.html`: der Tag in Bildern für Kinder, die noch nicht lesen. Je Kind ein Feld in seiner Farbe
  (Kita = Haus mit Fahne, sonst Wohnhaus; nie nur über Farbe unterschieden), darunter bringt/holt als Kreis mit Anfangsbuchstabe,
  daneben Wetter, Kleidung und Besonderes (Torte, Kalender, Müllauto). Wörter sind Beiwerk. Alle Maße hängen an `--u`;
  die Seite wählt es so groß, wie die Karte in ihren Platz passt (unter 36 px: Kleidung nur als Symbol). Dieselbe Karte als Kachel
  und im Vollbild (`dy.view`, Heute/Morgen als Reiter); öffnet sich über `data-day-open` (Kachel, Datum in der Kopfzeile).
- **Zuhause** (Home Assistant): Werte als kleines Raster (Bezeichnung klein, Wert groß), Fenster und Türen als eine Zeile
  (Warnton nur, wenn etwas offen ist), Schalter als Pillen `.ha-btn` (an = warmer Gelbton), Szenen mit Play-Symbol.
- **Fotorahmen** `.frame`: Vollbild auf Schwarz, Hochformat zu zweit nebeneinander, Ränder füllt eine unscharfe Kopie;
  nur Uhr und Ort/Datum als Text. Jeder Tipp führt zurück und löst darunter nichts aus.
- **Pinnwand** `.tile.note`: die Kachel ist der Zettel selbst, nur das Bild, randlos und ohne Kopf. Darauf liegen Löschen (oben rechts),
  Alter der Notiz (unten links) und „Neue Notiz“ (unten rechts); Antippen malt weiter. Frühere Notizen sieht nur der Admin, in der Mal-Ansicht.
- **Termin anlegen** `ev.sheet` aus `_event.html`: Vollbild-Blatt wie beim Malen, Felder oben (die Bildschirmtastatur
  verdeckt die untere Hälfte), die nächsten sieben Tage als Knöpfe, native Datums- und Zeitfelder. Öffnet sich über `data-ev-open`.
- **Listen**: Zeile mit Kästchen, 44 px hoch, ohne Neuladen (`/family/live.json` gleicht alle 15 s ab).
- **Einkaufen (Handy)** `body.shop-page` aus `einkauf/index.html`: eine Spalte (höchstens 40rem), Kopf mit Wagen-Symbol, Zahl
  „offen“, Name je Handy (Person-Symbol); die Liste ist eine Kachel `.shop-tile` mit Zeilen `.shop-row` von 52 px (Kästchen 28 px,
  ganze Zeile tippbar), Menge und fremde Quelle klein darunter („500 g · Cookidoo“). Abgehakte rutschen unter „Im Wagen“, nur der
  Name wird durchgestrichen, der Name des Abhakenden steht als Chip daneben. Noch nicht gesendet = gestricheltes Kästchen.
  Eingabe unten am Daumen (`.shop-add`, sticky, 48 px). Hinweise (offline, Home Assistant klemmt) als ruhige Warnzeile `.shop-note`.
  Im bunten Thema rot wie die Kachel Einkaufsliste (`--hue: 28`). Folgt Thema und Hell/Dunkel der Familien-Seiten.
  Mit KI: offene Einträge nach Abteilung, Überschrift `.shop-cat` klein in Versalien (Neues ohne Abteilung oben unter „Neu“),
  „Meist da“ als zugeklappter Abschnitt `.shop-da` unter der Liste. Geschätzte Mengen zeigen, woraus sie stammen
  („ca. 6 Stück · aus 400 g + 2“); Namen kommen nie von der KI.
  Laden: Pille `.shop-chip` über der Liste (Laden-Symbol + Name, gedämpft „Laden wählen“), nur mit KI-Abteilungen. Öffnet das
  Vollbild-Blatt `.shop-view` (wie „Termin anlegen“, Kopf klebt oben): Auswahl als Zeilen mit rundem Haken `.sv-dot` und Stift,
  Bearbeiten als nummerierte Abteilungen mit ↑/↓ (44 px) statt Ziehen – geht einhändig und zuverlässig. Die Auswahl gilt je
  Handy, die Reihenfolge für alle. „Einkauf fertig“ ist der einzige große Knopf `.shop-finish` (52 px, volle Breite) unter
  „Im Wagen“; danach kurz `.shop-toast` über der Eingabe mit „Rückgängig“ (8 s) – kein Bestätigen-Dialog.
  Als Web-App auf dem iPhone (ab iOS 26.1) legt das System Milchglas über die oberen ~110 pt und reserviert unten Platz,
  den die Seite nicht erreicht. Erkannt an `innerHeight < screen.height`, nicht an der Safe Area – `env(safe-area-inset-*)`
  liest beim Laden noch 0. Dann `html.ios-app`: Kopfzeile unter das Milchglas, eine
  Zeile mit Laden-Knopf statt Titel, scrollt mit wie ein iOS-Großtitel; unten kein zweiter Abstand für den Home-Balken.
  Kein `backdrop-filter` in Kopf- und Eingabeleiste. Die Maße meldet die Seite einmal ins Log („Einkauf/Layout der Web-App“).
- **Bücher (Handy)** `body.shop-page.book-page` aus `buecher/index.html`: Aufbau wie Einkaufen (eine Spalte, Kopf mit Buch-Symbol).
  Oben Eingabe `.bk-search` (52 px, Ziffern-Tastatur) mit Scan-Knopf und Suchen als Hauptknopf. Das Ergebnis ist eine Kachel
  `.bk-result`: Umschlag (2:3, Buch-Symbol als Platzhalter) neben Titel und Eckdaten; darunter der Wert als eingelegtes Feld
  `.bk-value` (Spanne groß in `tabular-nums`, Sicherheit und „Sammlerstück“ als Pillen, Begründung, Knopf „Neu schätzen“);
  dann die Ausgabe `.bk-ed` (Erstausgabe = Stern in `--ok`, Lizenzausgabe in `--warn`, sonst Info-Symbol in Grau; „Welcher Druck?“
  gestrichelt umrandet); „Dein Exemplar“ als Pillen-Gruppen `.bk-chip` (44 px, gewählt = tintenfarben bzw. `--accent`);
  eBay-Angebote als Zeilen mit Preis rechts; „Selbst nachsehen“ als Kacheln mit Pfeil-aus-Kasten. Ändert man Angaben, rechnet
  die Spanne sofort neu, geschätzt wird erst auf Knopfdruck (er erscheint auch unter den Angaben). Warten = kleiner Kreisel.
  Kamera als Vollbild-Blatt `.bk-cam` mit Rahmen, außerhalb abgedunkelt. Im bunten Thema Leder-Braun (`--hue: 52`).
  Ein Suchfeld für alles: nur Ziffern = ISBN, sonst Titelsuche. Die Treffer stehen in derselben Kachel als Zeilen `.bk-hit`
  (Titel, Autor, „Verlag · Jahr · Einband · Auflage“, rechts klein „ohne ISBN“), oben „Welche Ausgabe hast du?“ und eine Pille
  zum Umsortieren (neueste/älteste zuerst). Der Wert heißt „Weiterverkauf“: oben die Empfehlung `.bk-verdict` (lohnt sich/gesucht
  in `--ok`, „lohnt kaum“ grau), dann die Spanne für privat, darunter eine Zeile „Sofort an Ankauf (momox & Co.)“ mit Link.
- **Tonies** `body.shop-page.tonie-page` aus `tonies/index.html` (angemeldet, geteilt und „nicht freigegeben“ sind dieselbe
  Vorlage): Kopf wie Einkaufen mit Tonie-Symbol, darunter Anzahl und ein Suchfeld `.bk-search`, das beim Tippen filtert
  (jedes Wort muss vorkommen; kein Treffer = Satz „… die haben wir noch nicht“). Je Figur eine Karte `.tn-card` (`<details>`):
  Bild 88 px auf eigener Fläche `.tn-pic` (Platzhalter = Tonie-Symbol), Serie als Überzeile, Titel fett, Eckdaten grau
  („ab 3 Jahren · 44 Min · Hörspiel“), Anriss zweizeilig. Zugeklappt sind alle Karten gleich hoch (Titel und Anriss höchstens
  zwei Zeilen, Eckdaten eine) – das Raster bleibt ruhig; aufgeklappt stehen Titel und Beschreibung ganz da, dazu „Inhalt“
  (nummerierte Titelliste) und der Link zu tonies.com (44 px). Immer nur eine Karte offen. Am Handy eine Spalte, sonst
  `auto-fill` ab 21 rem bis 78 rem Breite. „Neu“ ist eine Pille in `--ok` neben der Serie (Farbe = Status). Geteilte Ansicht:
  keine Knöpfe im Kopf, keine Namen der Kreativ-Tonies, Fußzeile „Bilder und Texte: tonies.com“. Hinzufügen als Blatt
  `.shop-view` mit Katalogsuche, Treffer als `.bk-hit` mit kleinem Bild; Vorhandenes ist gesperrt und trägt „schon da“.
  Noch Verpacktes (von Hand eingetragen) liegt im Haus unter der Liste in einer eingeklappten Gruppe `.tn-wrapped` (Zeile
  „Noch verpackt · 2“, 48 px) – bewusst zu, weil das Tablet an der Wand hängt; die Suche klappt sie auf, wenn dort ein Treffer
  liegt. In der geteilten Ansicht stehen diese Figuren zwischen den anderen mit der Pille `.tn-wrap` in `--warn`. Am Seitenende
  der gestrichelte Knopf „Noch verpackte Figur eintragen“ (`.sv-new`).
  Im bunten Thema Tonie-Rot (`--hue: 12`), Bildfläche weiß.
- **Tonie-Hitliste** `body.tonie-page.rank-page` aus `tonies/ranking.html` (nur im Haus; Einstieg: Pille `.shop-chip.tn-rank`
  über dem Suchfeld der Tonie-Liste): eine Spalte bis 46 rem – es ist eine Rangfolge, kein Raster. Oben die Auswahl als Pillen
  `.rk-chip` (44 px; gewählt = `--primary`, bunt `--accent`): Zeitraum, darunter die Boxen (nur wenn es mehr als eine gibt).
  Auswahl steht in der Adresse (`?zeit=&box=&nach=`), kein JavaScript. „Läuft gerade: …“ mit pulsierendem Punkt in `--ok`.
  Dann Summe („97× gehört · 49 Std“) und rechts der Text-Knopf zum Umordnen (Häufigkeit ↔ Hörzeit). Die Liste ist eine Kachel
  `.rk-list`, je Figur eine Zeile `.rk-row`: Platz (`.rk-no`, die ersten drei gefüllt), Bild 56 px, Serie/Titel, Balken `.rk-bar`
  (6 px, Anteil am Spitzenreiter – die einzige Farbe trägt die Zahl), darunter grau die zweite Angabe und „zuletzt …“
  (`.rk-facts`: bricht nur zwischen zwei Angaben um), rechts groß der Wert `.rk-val` (feste Breite, damit alle Balken gleich
  lang sind; Hörzeit zweizeilig „5 Std / 20 Min“). Was läuft, trägt die Pille „läuft“ (`.tn-new`). Darunter eingeklappt
  „In dieser Zeit nicht gehört · n“ (wie `.tn-wrapped`) und eine Fußnote mit Zählbeginn und Zählregel. In den Karten der
  Tonie-Liste steht aufgeklappt eine Zeile `.tn-heard` („12× gehört · 5 Std 20 Min · zuletzt gestern“) – nie in der geteilten Liste.
- **Arr (Admin)**: Status in drei Karten (Speicher, Laden, Apps) mit `.arr-line` (Name links, Wert rechts, Haarlinie dazwischen);
  Anfragen und Downloads als `.timeline-row` mit Poster `.arr-poster` (46 px, 2:3) bzw. Fortschrittsbalken darunter.
  Farbe nur für Status: VPN/Port offen `tag add`, getrennt `tag rem`, hängender Download `meter bad` + Grund in `--err`.
  Live-Teile tragen `data-live` und eine `id`; die Seite tauscht sie alle 20 s aus, solange kein Formular den Fokus hat.

- **3D-Drucker (Admin)**: oben Kamera (16:9, dunkle Fläche, Antippen = Vollbild auf Schwarz) neben der Tafel „Auftrag“ (Vorschaubild 56 px, Name, Prozent groß, Messleiste 8 px, Werte als `.arr-line` ohne Umbruch); darunter „Druck in 3D“ neben AMS (Slots mit Farbpunkt `.pr-swatch`, leer = gestrichelter Kreis, Rest als kleine Messleiste). Unter 1000 px eine Spalte. In der 3D-Ansicht trägt nur das Gedruckte Farbe (Filamentfarbe; Wände kräftig, Füllung zur Fläche hin verblasst; Schwarz im Dunkeln und Weiß im Hellen angehoben), die aktuelle Schicht ist `--accent`, was noch kommt nur Außenwände in `--faint` mit wenig Deckkraft, die Platte als Raster in `--line-2`. Mausrad scrollt die Seite, gezoomt wird mit zwei Fingern oder Strg/⌘ + Rad; die Fläche trägt `data-no-swipe`, damit Drehen nicht das Menü öffnet. Licht als `.seg` mit Beschriftung, schaltet ohne Neuladen.

## Hell und dunkel

- Der Modus hängt an `data-mode="light|dark"` am `<html>`. Das setzt `templates/_mode.html` im Kopf jeder Seite,
  bevor gezeichnet wird: fest gewählt oder wie das Gerät (dann auch live beim Umschalten).
- Im CSS deshalb nie `@media (prefers-color-scheme: …)` schreiben, sondern `[data-mode="dark"] …`.
- Familien-Seiten: wählbar unter Familie → Einrichten → Aussehen (Wie das Gerät, Immer hell, Immer dunkel).
- Ruhemodus „Ausgegraut“: `html.dim` (Graustufen, weniger Helligkeit) und vorübergehend erzwungenes Dunkel
  (`window.pageMode.force`). Neue Bausteine müssen auch so lesbar sein: nichts nur über Farbe unterscheiden.
  Admin-Seiten folgen dem Gerät.

## Thema „Bunt“ (Familien-Seiten)

Umschaltbar unter Familie → Einrichten → Aussehen (`theme-bunt` am `body`, Regeln am Ende von `family.css`).
Das ruhige Thema bleibt die Grundlage; „Bunt“ überschreibt nur Farben.

- **Zwei Aufgaben für Farbe:** Jeder Bereich hat seinen Ton (Tagesbild orange, Termine blau, Zuhause grün, Pinnwand gelb, Einkauf rot,
  Aufgaben lila, Müll türkis, Geburtstage rosa). Jeder Wochentag hat seine Farbe (Mo rot, Di orange, Mi gelb, Do grün,
  Fr blau, Sa lila, So rosa): Kalenderkopf, Datum oben, „Heute/Morgen“, heutiger Tag im Raster.
- **Kacheln** setzen nur `--hue` (bei Bedarf `--al`, `--ac`, `--on`); daraus entstehen `--accent` (rundes Symbol, Hauptknopf),
  `--tint` (Fläche) und `--ink` (Titel). Neue Kachel = eine Zeile mit ihrem Ton. Eigene Seiten (Einkaufen) setzen `--hue` am `body`.
- **Wochentage** über die Klassen `wd-0` … `wd-6` (setzen `--wd` und `--wd-on`).
- Text bleibt dunkel auf hell: bunt sind Flächen, Symbole und Marken, nicht der Fließtext. Auf hellen Tönen (Gelb, Orange,
  Grün, Rosa) steht dunkle Schrift, auf dunklen weiße.
- Neue Bausteine immer in beiden Themen und in hell und dunkel prüfen.

## Aufteilung

- Familie quer (≥ 1000 px): feste Bildschirmseite. Die Kacheln liegen auf einem Raster aus 24 Spalten × 16 Zeilen,
  das den Platz unter der Kopfzeile genau füllt (`tools/family/layout.py`, `.fam-grid`). Jede Kachel trägt `--x/--y/--w/--h`.
  Passt der Inhalt nicht, scrollt die Kachel in sich und läuft unten weich aus (`.more`).
- Bearbeiten-Modus (Knopf in der Kopfzeile, nur quer): Kacheln ziehen, an der Ecke die Größe ändern, mit dem Kreuz entfernen,
  über die Leiste wieder hinzufügen. Überlappen ist beim Umbauen erlaubt (rot markiert), gespeichert wird erst ohne.
  Kommt eine neue Kachel dazu und das Raster ist voll, bleibt sie weg, bis jemand ihr im Bearbeiten-Modus Platz gibt.
  Neue Kachel = Eintrag in `layout.TILES` (Name, Mindestgröße), ein `{{ at('schlüssel') }}` am Element und ihr `--hue` fürs bunte Thema.
- Familie hoch / Tablet schmal: Kalender oben (58 % Höhe), Kacheln darunter zweispaltig in der Reihenfolge ihres Platzes. Handy: einspaltig.

## Bewegung

150–250 ms, nur für Zustand (gedrückt, auf/zu). Ruhemodus blendet 1,2 s. Keine Lade-Choreografie.

## Touch-Regeln

- Kein Inhalt nur per Hover oder `title`. Wo `title` bleibt (Admin), zeigt Antippen eine Sprechblase (`base.html`).
- Löschen und Abmelden fragen nach (`data-confirm` am Formular).
- `touch-action: manipulation`, keine Textauswahl auf Bedienelementen der Familien-Seite.

## Admin: Leitstand

Für den Admin am Schreibtisch oder abends am Handy: in zehn Sekunden sehen, ob Server, Zertifikate und Backups in Ordnung sind,
und nur bei Bedarf eingreifen. Stylesheet `app/static/admin.css`, Icons `templates/_ui.html` (`ico('name')`, `tool_ico(slug)`).

**Farben** (OKLCH, Neutraltöne grünlich-grau, Farbton 165, Chroma ≤ 0.012):

| Token | Hell | Dunkel | Wofür |
|---|---|---|---|
| `--page` / `--surface` / `--inset` | `0.966` / `0.995` / `0.952` | `0.178` / `0.208` / `0.238` | Seite, Tafeln, Einlagen (Zähler, Leisten) |
| `--line` / `--line-2` | `0.912` / `0.85` | `0.275` / `0.345` | Haarlinien / Rahmen von Feldern und Knöpfen |
| `--text` / `--muted` / `--faint` | `0.235` / `0.47` / `0.6` | `0.93` / `0.72` / `0.58` | Text, Nebentext, Beschriftung |
| `--ink` | `oklch(0.255 0.012 165)` | `oklch(0.93 0.005 165)` | Hauptknopf, „bald“ in Zeitleisten |
| `--accent`, `--link`, `--focus` | Violett, Farbton 286 | heller | Auswahl, Fokusring, Links, Diagrammlinie |
| `--ok` / `--warn` / `--err` (+ `-bg`, `-dot`) | Grün 155 / Gelb 65–88 / Rot 27 | | nur Status |
| `--rail*` | dunkles Graphit `0.225` | `0.152` | Seitenleiste, in beiden Modi dunkel |

Mischungen mit `color-mix(in srgb, …)` (in OKLCH kippt Rot + Grau-Grün ins Oliv).

**Schrift**: `system-ui`, Basis 14,5 px (Handy 15). Technikwerte (IP, ID, Port, Größen in Messleisten, Versionsnummer, Zähler)
in `ui-monospace`, alle Zahlen `tabular-nums`. Seitentitel 1,55rem/680, Tafeltitel .93rem/650, Tabellenköpfe 10,5 px in Versalien.
Keine Emoji in Titeln, Navigation und Bedienelementen: Linien-Icons aus `_ui.html` (24er-Raster, Linie 1,7).

**Gerüst**
- Leiste `.rail` links (240 px, ab 900 px), dunkel: Marke (drei Balken, letzter violett), Übersicht, Gruppen aus `NAV_GROUPS`
  mit Icon je Tool (`TOOL_ICONS` in `_ui.html`, neues Tool = eine Zeile dort), unten Einstellungen, Abmelden, Version.
  Aktiv = hellere Fläche und violettes Icon, kein Seitenstreifen.
- Darunter Kopfzeile `.mobilebar` (Menü-Knopf, „Gruppe / Tool“); der Titel blendet erst ein, wenn die Überschrift
  aus dem Bild gescrollt ist. Die Leiste fährt von links herein.
- Seitenkopf: `<h1>` oder `<div class="card-head"><h1>…</h1> Knöpfe</div>` direkt in `main`, darunter optional `p.muted.small`.

**Bausteine**
- **Tafel** `.card`: Fläche, 1 px Linie, Radius 10 px, kein Schatten. Ist das erste Kind ein `h2` oder `.card-head`, wird es
  zur Kopfleiste mit Haarlinie. `.card.highlight` = Kopfleiste getönt (Formulare zum Anlegen), `.card.warn` = Warnfläche.
  `details.card`: Kopfleiste mit Winkel, aufgeklappt mit Haarlinie. Sicherheits-Funde (`.finding`) ohne Kopfleiste.
- **Tabellen** direkt in einer Tafel (`.card > .table` oder `.card > .table-wrap`) reichen bis an den Rand; Zeilen mit Haarlinie,
  Hover nur mit Maus.
- **Zählerleiste** `.grid.score`: ein Streifen mit Feldern (Zahl groß, Bezeichnung klein), Farbe nur bei kritisch/mittel/gut.
- **Status**: `.dot` (`up`, `mid`, `bad`, `off`, `unknown`) mit Hof; `.tag` als kleine Marke mit Radius 5 px (`add`, `rem`, `muted-tag`).
- **Messleiste** `.meter`: 6 px, Graphit; ab Schwelle Gelb bzw. Rot.
- **Knöpfe** `.btn` (34 px, Touch 44), `.primary` tintenfarben, `.ghost` ohne Rahmen, `.danger` rot, `.small` (28 px, Touch 38).
- **Felder** 36 px (Touch 44 und 16 px Schrift), Fokus = violetter Rand mit Hof. Auswahlfelder mit eigenem Winkel.
- **Hinweise** `.flash` mit Icon (Haken bzw. Warndreieck), getönte Fläche und Rand.

**Handy und Tablet** (unter 900 px ohne feste Leiste, unter 700 px Handy-Aufbau)
- Menü per Wischen (`base.html`): irgendwo nach rechts wischen öffnet, nach links schließt; die Leiste folgt dem Finger,
  beim Loslassen zählt der Schwung, sonst „mehr als halb draußen“. Nicht in Feldern und nicht in seitlich scrollbaren
  Bereichen; erst deutlich waagerechte Bewegungen zählen, senkrecht bleibt Scrollen. Offen ist `main` `inert`.
  Auf dem iPhone in Safari gehört der äußerste linke Rand dem System („Zurück“), deshalb nicht nur am Rand.
- Tabellen mit `.rows-m` werden zu Blöcken je Zeile: `td.lead` (Punkt oder Häkchen links), `td.first-m` (Hauptzeile nach oben),
  `td.inl` (kleine Angaben nebeneinander, Beschriftung aus `data-label`), `td.acts` (Knöpfe darunter, Icon-Knöpfe zeigen
  `.lbl-m`-Text, Löschen rechts), `td.acts-top` (ein Knopf oben rechts). Breite Tabellen bekommen das, statt seitlich zu scrollen.
- Tippflächen mind. 44 px (Knöpfe, Felder, Menüzeilen, Sortier-Köpfe) bei `pointer: coarse` und immer unter 700 px.
- Großer Monitor: breite Seiten bis 1600 px, Übersicht bis drei Spalten.

**Assistent und Tools** (`templates/setup/`, Klasse `.container.wiz`, 760 px schmal): eine Seite je Tool. Oben `.wiz-progress`
(Schritt x von y in Monospace, 4-px-Leiste in Violett, „Später weitermachen“), dann `.wiz-hero` (Icon des Tools auf
violett getönter Fläche, Name als `h1`, Marke an/aus/neu) und ein Absatz `.wiz-about` in größerer Schrift: was das Tool bringt.
Tafel „Das braucht es“ (`.wiz-needs`: Zugang, nötig/optional, Stand). Ist das Tool an, folgen die Formulare der Zugänge
(fehlende als `.card.highlight`, vorhandene und optionale als `details.card`). Unten `.wiz-nav`: links Zurück, rechts die
Entscheidung mit genau einem tintenfarbenen Hauptknopf; am Handy klebt die Zeile am unteren Rand. Die Seite „Tools“ nutzt
die Zeilen der Übersicht (`.tool-row`) mit Stand an/aus.

**Übersicht** (`home.html`): oben entweder „Alles in Ordnung“ als eine grüne Zeile oder die Tafel „Braucht Aufmerksamkeit“
mit allen Tools, deren Status `warn` oder `err` ist (Fehler zuerst). Darunter je Gruppe eine Tafel mit Zeilen
`.tool-row` (Icon, Name, Beschreibung einzeilig, Status rechts, Winkel), zwei bis drei Spalten je nach Breite, dazu der Foto-Rückblick.
`summary()` eines Tools liefert Text oder `(Text, Ton)` mit Ton `ok`, `warn` oder `err`; „Noch nicht …“ wird automatisch blass.

