# Admin-Dashboard

Modulare Web-Oberfläche für den Heimserver mit Proxmox: Verwaltung (Container, Backups, Domains, Sicherheit) und
Seiten für die Familie (Küchentafel fürs Tablet, Einkaufsliste, Bücher, Tonies). Läuft in einem eigenen kleinen
Container, nur im Heimnetz. Jedes Tool ist einzeln ein- und ausschaltbar – man nimmt, was zum eigenen Zuhause passt.

## Installieren

Voraussetzung: Proxmox VE 8 oder 9. Auf der **Shell des Proxmox-Hosts** (Proxmox-Oberfläche → Knoten → Shell):

```bash
bash -c "$(curl -fsSL https://raw.githubusercontent.com/madosa-dev/admin-dashboard/main/deploy/proxmox-install.sh)"
```

Das Skript fragt ein paar Dinge ab (Enter übernimmt jeweils den Vorschlag):

1. **Container**: Nummer, Name, Speicher. Es entsteht ein Debian-13-Container (6 GB Platte, 1 GB RAM, 1 Kern, ohne Sonderrechte).
2. **Netzwerk**: Adresse vom Router (`dhcp`) oder eine feste.
3. **Zugang zu Proxmox**: auf Wunsch legt es einen API-Token `root@pam!dashboard-<Nummer>` an, der nur lesen und Container
   starten/stoppen darf (Rollen `PVEAuditor` auf `/`, `DashboardVM` = `VM.Audit` + `VM.PowerMgmt` + `VM.Backup` auf `/vms`,
   `PVEDatastoreUser` auf `/storage`), und trägt ihn im Dashboard ein. Keine Konsole, kein Löschen, keine Einstellungen.

Am Ende stehen Adresse und Startpasswort da. An bestehenden Containern ändert das Skript nichts.

### Erster Start: der Assistent

Nach dem Anmelden führt ein Assistent durch die Einrichtung – **eine Seite je Tool**. Jede Seite erklärt, was das Tool
bringt und was es braucht; du schaltest es ein oder überspringst es. Braucht ein Tool Zugangsdaten (z. B. Home Assistant),
fragt die Seite gleich danach und prüft die Verbindung. Vorweg: eigenes Passwort und Benachrichtigungen.

Nichts davon ist endgültig: Unter **⚙️ Einstellungen → Tools** lässt sich jedes Tool später einschalten, einrichten und
wieder ausschalten. Ausgeschaltet heißt: keine Kachel, kein Menüeintrag, seine Seiten geben 404, seine Hintergrund-Aufgaben
ruhen – die Daten bleiben. Kommt mit einem Update ein neues Tool dazu, ist es zunächst aus und wird auf der Übersicht angekündigt.

### Aktualisieren

```bash
pct exec <Nummer> -- admin-dashboard-ctl update        # auf dem Proxmox-Host
admin-dashboard-ctl update                             # oder im Container
```

Holt den neuesten Stand von GitHub, installiert Abhängigkeiten und startet den Dienst neu. Daten, Passwort und
Einstellungen bleiben erhalten.

## Die Tools

| Tool | Was es macht | Braucht |
|---|---|---|
| 🚀 **Dienste** | Neue Subdomain → Container in einem Schritt: DNS-Eintrag, DynDNS, Proxy Host, Let's-Encrypt-Zertifikat. Übersicht aller Proxy Hosts mit Zertifikatsablauf. | Proxy Manager, IONOS (optional Proxmox für die Container-Auswahl) |
| 🌐 **DynDNS** | Subdomains bei IONOS anlegen, als DynDNS bündeln, Update-URL automatisch in die FRITZ!Box eintragen (die alte URL bleibt gültig, bis der Router die neue hat). | IONOS, FRITZ!Box |
| 🖥️ **Proxmox** | Alle Container/VMs mit Status, CPU, RAM, Disk, IP und Links; starten, herunterfahren, neu starten. **HTTPS für Proxmox:** Let's-Encrypt-Zertifikat für die Proxmox-Oberfläche Schritt für Schritt (A-Record auf die LAN-IP, DNS-Plugin mit dem IONOS-Schlüssel, Bestellung mit Protokoll, danach Dashboard mit Zertifikatsprüfung); Proxmox verlängert selbst. | Proxmox, IONOS |
| 💾 **Backups** | Letzte Sicherung je Container, Backup-Jobs und -Läufe, Speicherbelegung; Warnung per Nachricht. | Proxmox (+ Benachrichtigungen) |
| 📡 **Monitor** | Prüft alle 5 Min alle Dienste über ihre echte Adresse und die Zertifikatslaufzeit; meldet Ausfälle. | Proxy Manager (für automatische Ziele), Benachrichtigungen |
| 📶 **FRITZ!Box** | Geräte (online/alle, mit Wake-on-LAN; online auch, wenn die FRITZ!Box Geräte hinter Switch oder Proxmox-Bridge als offline führt, sie aber sofort antworten und die MAC passt), Tabelle nach jeder Spalte sortierbar (IP numerisch; am Handy über „Sortieren“), und ihre Weboberflächen als Links mit Seitentitel (z. B. „Home Assistant“, „n8n“), Filter „nur mit Web“. Schnelle Suche alle 10 Min (und per „Jetzt suchen“): rund 55 übliche Web-Ports, die Weiterleitungsziele aus dem Proxy Manager und was der Vollscan gefunden hat. **Vollscan** alle 6 h (und per Knopf): alle 65 535 Ports der Server (Proxmox-Container/VMs, Geräte am Kabel; Geräte mit Firewall werden übersprungen), ca. 6 s je Gerät. Nie angefragt: Ports ohne HTTP (SSH, Datenbanken, MQTT), Druckerports 9100 ff. und Dienste, die sich selbst zuerst melden. Als Weboberfläche zählen nur HTML-Seiten, Weiterleitungen und Anmeldedialoge (401) – keine Fehlerseiten, JSON-APIs oder AirPlay-Empfänger; Gäste-WLAN bleibt außen vor. Portfreigaben, WLAN an/aus, QR-Code fürs (Gäste-)WLAN. | FRITZ!Box (optional Proxy Manager) |
| 🛡️ **Sicherheit** | Täglicher Check: öffentliche Admin-Oberflächen, HTTPS, Zertifikate, direkte Portfreigaben, FRITZ!OS-/Proxmox-Updates, Backup-Job. Viele Funde per Knopf behebbar (z. B. „Nur Heimnetz erlauben“). | Proxy Manager, FRITZ!Box, Proxmox |
| 📈 **Internet** | Speedtest alle 6 h (speed.cloudflare.com), Erreichbarkeit jede Minute (Ausfälle), FRITZ!Box-Verbindungsereignisse, Diagramme und Bericht für Reklamationen. | (FRITZ!Box für Ereignisse) |
| 🎬 **Arr** | Die Medien-Apps an einer Stelle: offene Anfragen aus Seerr mit Poster und Titel auf Deutsch – **freigeben oder ablehnen**; Downloads von Radarr und Sonarr (Usenet/Torrent, Fortschritt, Restzeit, Grund, wenn einer hängt) mit „Anderes suchen“ (entfernen, Release sperren, neu suchen); SABnzbd und alle Torrents pausieren/fortsetzen; Schalter **„Torrents nutzen“ an/aus** (aus: Radarr und Sonarr lehnen Torrent-Releases über ihre Verzögerungsprofile ab, laufende Torrents werden angehalten, VPN-Warnungen schweigen – nur noch Usenet; qBittorrent läuft weiter, weil Prowlarr dessen Proxy nutzt); VPN-Status von qBittorrent (Port offen/zu/getrennt); freier Speicher auf `/data`; Erreichbarkeit und Version jeder App; Warnungen von Radarr, Sonarr und Prowlarr; Kalender der nächsten 14 Tage (Filmstarts, neue Folgen); zuletzt in die Bibliothek übernommen; was gerade in Jellyfin läuft (wer, Gerät, Fortschritt, Umwandlung). Downloads, Status und Probleme aktualisieren sich alle 20 s. Alle 5 Min geprüft: neue Anfrage, fertiger Film/fertige Folge, Probleme (App weg und VPN getrennt erst beim zweiten Mal in Folge, Speicher unter Grenze, Download hängt) per Nachricht, jedes Problem einmal, mit Entwarnung. | Radarr, Sonarr, Prowlarr, SABnzbd, qBittorrent, Seerr, Jellyfin, Recyclarr ab v9 (jede App optional) |
| 🖨️ **3D-Drucker** | Bambu-Lab-Drucker (z. B. P1S), nur für den Admin: Status und Arbeitsschritt, Fortschritt mit Schicht x von y, Restzeit und Endzeit, Düse und Bett, Filament, Platte, Düse; AMS-Slots mit Farbe und Rest, Feuchte; Fehler (HMS). Kamera etwa ein Bild pro Sekunde (Antippen: Vollbild), Vorschaubild des Auftrags, **Licht an/aus** – sonst keine Steuerung. **Druck in 3D:** Das Dashboard holt je Auftrag einmal die Druckdatei (.3mf) per FTPS von der SD-Karte, zerlegt den G-Code in Bahnen und zeigt sie mit WebGL: gedruckte Schichten in Filamentfarbe, die aktuelle in Violett, der Rest als zarte Hülle; drehen, zoomen, mit dem Schieber jede Schicht ansehen. **Düse live:** Im laufenden Druck wächst die aktuelle Schicht als Stränge mit: frisch Gedrucktes glüht an der Düse weiß, leuchtet neon-pink und graut in ein paar Sekunden mit Verlauf in die Filamentfarbe aus; die Düse ist ein leuchtender Punkt. Der Drucker meldet keine Position – sie ist geschätzt: aus dem Fahrplan der Druckdatei (Bahnlänge, Tempo, Beschleunigung) und den Zeitpunkten, an denen Home Assistant Schicht, Prozent und Restminute wechseln (die setzt der Drucker an den M73-Marken der Datei). Mit echtem Druck nachgerechnet im Schnitt etwa 1 s daneben; Pause hält die Düse an. Alles außer der Druckdatei kommt aus Home Assistant – das Dashboard baut keine eigene MQTT- oder Kamera-Verbindung zum Drucker auf (der P1S erlaubt nur eine Kamera-Verbindung). Aktualisiert sich alle 10 s, Status auf der Übersicht jede Minute. | Home Assistant mit Integration „Bambu Lab“; für die 3D-Ansicht der LAN-Zugangscode |
| 🔔 **Erinnerungen** | Fristen (Verträge, Versicherungen, TÜV, Ausweise, Garantien …) und Geburtstage mit Geschenkideen; automatische Domain-Verlängerungen von IONOS. Nachricht X Tage vorher, am Vortag und am Tag; Verpasstes (Dashboard aus, Nachricht ging nicht raus, Eintrag kam später dazu) wird nachgeholt. | Benachrichtigungen |
| 🛒 **Einkaufen** | Gemeinsame Einkaufsliste fürs Handy aus Bring! und Cookidoo (über Home Assistant): gleiche Artikel werden eine Zeile (Zwiebel/Zwiebeln, Mengen gleicher Einheit addiert), mehrere Leute haken gleichzeitig ab, live auf allen Handys (Abfrage alle 2,5 s); Abhaken geht sofort an alle Quellen zurück (Warteschlange mit Wiederholung), Hinzufügen landet in Bring!. Funkloch: Aktionen bleiben am Handy und gehen später raus. Bildschirm bleibt an (HTTPS), Name je Handy am Haken, Home-Bildschirm-Symbol. Auf Wunsch fasst Claude (KI-Aufgabe in Home Assistant) weiter zusammen („Zwiebeln 400 g“ + „Zwiebel 2“ → „ca. 6 Stück“), sortiert nach Abteilungen (Obst & Gemüse, Kühlregal, Tiefkühl, Drogerie …) und klappt weg, was meist da ist (Salz, Wasser) – nur Anzeige. Läden mit eigener Reihenfolge der Abteilungen (Auswahl je Handy); „Einkauf fertig“ räumt das Abgehakte weg und merkt sich den Einkauf (rückgängig machbar). Von unterwegs über eine eigene Subdomain, die nur die Liste zeigt. Die Kachel „Einkaufsliste“ der Familien-Seite zeigt dieselbe Liste. | Home Assistant mit Bring!/Cookidoo (optional KI-Aufgabe, z. B. Claude) |
| 📚 **Bücher** | Was bringt ein Buch beim Weiterverkaufen? Fürs Handy, auch mit dem Familien-Konto (Knopf mit Buch-Symbol auf der Familien-Seite): Strichcode scannen (Kamera über HTTPS, sonst per Foto; eigener Leser ohne Bibliothek), ISBN eintippen oder nach Titel und Autor suchen – dann die eigene Ausgabe aus der Liste wählen, auch alte Bücher ohne ISBN (deutschsprachige zuerst, „älteste zuerst“, Jahreszahl grenzt ein). Ausgabe von der Deutschen Nationalbibliothek (sonst Open Library): Verlag, Jahr, Einband, Ausgabe-Vermerk, Neupreis, frühere Ausgaben – daraus „Erstausgabe“, „spätere Ausgabe (zuerst 1998 bei Carlsen)“ oder „Lizenz-/Buchclub-Ausgabe“. Weil kein Katalog den Druck kennt, gibt man das Exemplar an: Zustand, 1. Auflage/Druck, Schutzumschlag, signiert, Besonderheit. Angebote bei eBay zur ISBN (gibt es kaum welche oder keine ISBN: zu Titel und Autor; getrennt nach „Erstausgabe“ und „signiert“, Pakete und Hörbücher zählen nicht) ergeben eine Spanne; die KI-Aufgabe aus Home Assistant (z. B. Claude) schätzt den Erlös privat und beim Ankauf (momox & Co.), empfiehlt, wo es sich lohnt, und sagt, woran man den wertvollen Druck erkennt. Links zu verkauften Artikeln bei eBay, momox, ZVAB (Erstausgaben/signiert auch ohne ISBN), booklooker, eurobuch, Kleinanzeigen. Verlauf „Zuletzt geprüft“ mit Summe. | (eBay-Entwicklerschlüssel, Home Assistant mit KI-Aufgabe – beides optional) |
| 🧸 **Tonies** | Welche Tonie-Figuren haben wir schon? Liste mit Bild, Serie, Titel, Alter, Laufzeit, kurzer Beschreibung und Titelliste – damit in der Familie niemand eine Figur doppelt kauft. Der Bestand kommt von selbst aus Home Assistant (Integration „Toniebox“, alle 6 Stunden), die Angaben aus einem offenen Figuren-Katalog, die Beschreibung als kurzer Anriss von der Produktseite (mit Link dorthin). Suchfeld filtert beim Tippen („haben wir die schon?“); neue Figuren tragen 30 Tage „Neu“. **Noch verpackt:** Figuren, die gekauft sind, aber erst später verschenkt werden, trägt man aus dem Katalog von Hand ein (Plus oben oder Knopf am Ende der Seite). In der geteilten Liste stehen sie gleich mit dabei („noch verpackt“); im Haus liegen sie eingeklappt unter „Noch verpackt“, damit die Kinder am Tablet nicht darüber stolpern – die Suche findet sie trotzdem. Steht die Figur zum ersten Mal auf der Box, wird sie von selbst zur normalen Figur und gilt ab da als neu. Einzelne Figuren lassen sich ausblenden. Auch mit dem Familien-Konto (Knopf mit Tonie-Symbol auf der Familien-Seite). Auf Wunsch als Seite nur zum Lesen ohne Anmeldung über einen eigenen Port – für eine Subdomain, die man der Verwandtschaft schickt. | Home Assistant mit Integration „Toniebox“ (HACS) **Hitliste** (`/tonies/hitliste`, nur im Haus): was am meisten gehört wird – wie oft, wie lange, wann zuletzt, wählbar nach Zeitraum (7 Tage, 30 Tage, dieses Jahr, alles) und Box; dazu, was gerade läuft. Gezählt wird aus dem Verlauf von Home Assistant (alle 5 Minuten nachgelesen): ein Mal = mindestens eine Minute gelaufen, kurz abheben und binnen 10 Minuten wieder draufstellen bleibt dasselbe Mal. |
| 🏡 **Familie** | Tablet-Startseite mit eigenem Familien-Login und frei einstellbarem Aufbau (Kacheln auf einem 24×16-Raster verschieben, in der Größe ändern, entfernen, hinzufügen), wahlweise ruhig oder bunt (jeder Bereich und jeder Wochentag hat seine Farbe), hell, dunkel oder wie das Gerät: Uhr, Wetter (heute) mit Anzieh-Hinweis für die Kinder (Regenjacke, Matschsachen, Mütze …), Tagesbild für die Kinder (heute und morgen in Bildern: Kita oder zu Hause je Kind, wer bringt und holt, Wetter, Kleidung, Geburtstag, Termine, Müllauto; als Kachel und groß per Antippen, auch über das Datum oben; ab 18 Uhr zeigt es morgen), Monatskalender, Termine (private iCloud-/CalDAV-Kalender; abonnierte Kalender per ICS-Adresse, z. B. Google, nur lesen, je mit eigener Farbe; am Tablet anlegen, landet direkt im CalDAV-Kalender und damit auf den Handys; Änderungen vom Handy erscheinen nach etwa einer Minute), Müllabfuhr (ICS), Einkaufsliste (aus 🛒 Einkaufen), Aufgaben, Geburtstage (aus den Kalendern gelesen: ganztägige Termine mit 🎂 oder „Geburtstag“ im Titel, auf Wunsch mit Alter aus den Kontakten per CardDAV, dazu von Hand eingetragene), Foto-Rückblick aus Immich, Fotorahmen (Favoriten, ein Album oder alle Fotos im Vollbild, Antippen führt zurück; auf Wunsch tagsüber statt schwarzem Ruhemodus), Kachel „Zuhause“ aus Home Assistant (Temperaturen, offene Fenster, Lichter, Szenen), Pinnwand zum Zeichnen (Touch/Stift, neueste Notiz groß, Verlauf nur für Admin), Ruhemodus fürs Wand-Tablet (nach Inaktivität schwarz, ausgegraut oder Fotorahmen, nachts schwarz; Aufwachen per Antippen oder Bewegung vor der Frontkamera – Kamera nur über HTTPS; Prüfanzeige mit Zeit bis zur Ruhe, Kamera-Status und Bewegung), Serverstatus von WoW Forever (PvP/Normal …), bildschirmfüllender Monatskalender mit Kita-Tagen je Kind (Wochenplan), „Wer bringt, wer holt“ je Kita-Tag (Wochenplan + Ausnahmen per Antippen), Kita-Schließtagen, Feiertagen und Schulferien (openholidaysapi.org). | iCloud/CalDAV, Immich, Home Assistant, Battle.net (alles optional) |

Alle Zugangsdaten werden zentral unter **⚙️ Einstellungen** gepflegt (inkl. Anleitung je System) – der Assistent zeigt
dieselben Formulare auf der Seite des Tools, das sie braucht.

## Einrichtung der Zugänge

- **IONOS**: API-Key unter <https://developer.hosting.ionos.de/keys> (`präfix.secret`).
- **FRITZ!Box**: *Heimnetz → Netzwerk → Netzwerkeinstellungen → „Zugriff für Anwendungen zulassen“*,
  Benutzer (`fritz_dyndns`) mit Recht **FRITZ!Box Einstellungen**.
- **Proxmox**: richtet der Installer auf Wunsch selbst ein. Von Hand: *Rechenzentrum → Berechtigungen → API-Token*:
  `root@pam`, Token-ID `dashboard`, Privilegientrennung an.
  Berechtigungen für den Token: `/` → `PVEAuditor`; für Start/Stopp `/vms` → `PVEVMUser` (oder enger eine eigene Rolle
  mit `VM.Audit`, `VM.PowerMgmt` und `VM.Backup`, wie sie der Installer anlegt); damit Backup-Dateien sichtbar sind
  `/storage` → `PVEDatastoreUser` (Proxmox zeigt die Backups eines Containers nur mit `Datastore.AllocateSpace` am Speicher
  **und** `VM.Backup` am Container).
  Nur zum Einrichten von **HTTPS für Proxmox** (🖥️ Proxmox → HTTPS einrichten) zusätzlich `Sys.Modify` auf `/`
  (eigene Rolle `DashboardZertifikat`, die Seite zeigt die Befehle) – danach darf es wieder weg. Das ACME-Konto bei
  Let's Encrypt kann nur `root@pam` selbst anlegen, kein Token; auch das zeigt die Seite.
- **Battle.net** (für WoW Forever): kostenloser API-Client unter <https://develop.battle.net/access/clients>, Client-ID + Secret.
- **Nginx Proxy Manager** (z. B. `http://192.168.178.11:81`): eigener Admin-Benutzer ohne 2FA. Seine E-Mail nutzt
  Let's Encrypt. Port 80 und 443 müssen in der FRITZ!Box auf den Proxy Manager zeigen.
- **Immich**: API-Schlüssel mit `memory.read` und `asset.view` (für den Foto-Rückblick), für den Fotorahmen zusätzlich
  `asset.read` und `album.read`.
- **Abonnierte Kalender** (Google, Outlook, Verein …): unter 🏡 Familie → Einrichten → Kalender die ICS-Adresse eintragen.
  Bei Google: Einstellungen → Kalender → Kalender integrieren → „Privatadresse im iCal-Format“ (nur der Besitzer sieht sie).
- **Home Assistant**: Adresse (z. B. `http://homeassistant.local:8123`) und ein langlebiges Zugriffstoken
  (Profil → Sicherheit → Langlebige Zugriffstoken). Danach unter 🏡 Familie → Einrichten die Geräte für die Kachel
  „Zuhause“ suchen und auswählen.
- **Einkaufen (Bring!, Cookidoo)**: in Home Assistant unter Einstellungen → Geräte & Dienste → Integration hinzufügen
  „Bring!“ und „Cookidoo“ einrichten. Jede Liste erscheint dort als To-do-Liste (`todo.…`). Unter 🛒 Einkaufen → Einrichten
  die Listen anhaken und wählen, wohin Neues kommt (Bring!). Die Cookidoo-Einkaufsliste kann man nur abhaken, nicht
  ergänzen; Mengen (Beschreibung) können nur Listen, die das unterstützen (Bring! ja, Cookidoo „Zusätzliche Käufe“ und
  Alexa nicht – dort steht die Menge in Klammern im Namen). Home Assistant fragt Bring! nur alle 90 s ab: Änderungen aus
  der Bring!-App kommen mit Verzögerung an, was im Tool abgehakt wird, geht sofort raus. Die alte Einkaufsliste der
  Familien-Seite wird beim ersten Abgleich einmal nach Bring! übernommen.
- **KI fürs Einkaufen**: in Home Assistant die Integration „Anthropic“ (oder eine andere mit KI-Aufgabe) einrichten, dann
  unter 🛒 Einkaufen → Einrichten die KI-Aufgabe wählen (z. B. `ai_task.claude_ai_task`). Gefragt wird im Hintergrund, wenn
  sich die offenen Einträge geändert haben und die Liste 20 s ruhig war (höchstens einmal pro Minute, 200 am Tag); die
  offenen Einträge gehen dabei über Home Assistant an den KI-Anbieter. Die KI ändert nichts in Bring! oder Cookidoo.
- **Läden und „Einkauf fertig“**: Mit KI erscheint über der Liste der Knopf „Laden“. Dort legt man Läden an (höchstens 8)
  und ordnet die Abteilungen so, wie man durch den Laden geht; die Liste folgt dann dieser Reihenfolge. Welcher Laden gilt,
  stellt jedes Handy selbst ein. „Einkauf fertig“ unter dem Abgehakten blendet es aus (in Bring! bleibt es erledigt) und
  merkt sich den Einkauf (wer, welcher Laden, wie viel); die letzten Einkäufe stehen unter 🛒 Einkaufen → Einrichten.
- **Einkaufen von unterwegs**: unter 🚀 Dienste die Subdomain `einkaufen.…` auf diesen Container, Port **8081**, mit
  Zertifikat anlegen (ohne Zugriffsliste). Über diesen Port antworten nur die Einkaufsliste, Anmelden/Abmelden, `static`
  und `health`, alles andere gibt 404; angemeldet wird dort nur mit dem Familien-Passwort. Am Handy öffnen, anmelden,
  „Zum Home-Bildschirm“.
- **eBay** (für 📚 Bücher, optional): kostenloses Entwicklerkonto unter <https://developer.ebay.com>, dort ein
  **Production**-Keyset anlegen (bei der Frage nach Konto-Löschungen „Exempted“, Grund „I do not persist eBay data“).
  App ID und Cert ID unter ⚙️ Einstellungen → eBay eintragen. Liest nur öffentliche Angebote; 5 000 Abfragen am Tag,
  das Tool fragt je Buch einmal und merkt es sich 6 Stunden. Verkaufte Angebote gibt die API nicht her – dafür verlinkt das
  Tool die Suche „Verkaufte Artikel“.
- **KI für Bücher**: ohne eigene Einstellung nimmt 📚 Bücher die KI-Aufgabe vom Einkaufen; unter 📚 Bücher → Einrichten lässt sie
  sich ändern oder abschalten. Geschätzt wird
  im Hintergrund, eine nach der anderen, höchstens 100-mal am Tag; je Buch und Angaben 30 Tage gemerkt. Buchdaten, Angaben
  und eBay-Angebote gehen über Home Assistant an den KI-Anbieter. Mit Websuche in der KI-Aufgabe (falls angeboten) sieht
  sie auch verkaufte Angebote an.
- **Tonies**: In Home Assistant die Integration „Toniebox“ (HACS, `git4sim/HA-Toniebox`) mit dem Tonie-Konto einrichten –
  sie führt jede Figur des Haushalts als Gerät. Das Dashboard fragt sie über eine Vorlage ab (`POST /api/template`,
  braucht ein Token eines Admin-Benutzers). Katalog: `tonies-json` von GitHub, einmal pro Woche; Beschreibung: je Figur
  einmal von tonies.com. Bilder lädt der Browser direkt von tonies (nur `https`, nur deren Adressen).
  Die Hitliste liest den Verlauf der Tonieboxen (`GET /api/history/period`: Sensor „aktuelle Figur (ID)“ und Mediaplayer je
  Box) – dafür muss in Home Assistant der Recorder laufen (Standard). Beim ersten Lauf kommt mit, was Home Assistant noch
  aufbewahrt (üblich: 10 Tage); danach hält das Dashboard die Zahlen selbst, unbegrenzt.
- **Tonie-Liste für die Verwandtschaft**: unter 🧸 Tonies → Einrichten „Liste ohne Anmeldung zeigen“ einschalten, dann unter
  🚀 Dienste die Subdomain `tonies.…` auf diesen Container, Port **8082**, mit Zertifikat anlegen (ohne Zugriffsliste). Über
  diesen Port gibt es nur `/tonies/liste` zum Lesen (dazu `static`, `health`), alles andere gibt 404 – auch die Liste,
  solange der Schalter aus ist. Kreativ-Tonies stehen dort ohne ihren eigenen Namen, Ausgeblendetes fehlt.
- **iCloud-Kalender**: Server `https://caldav.icloud.com`, Benutzer = Apple-ID, Passwort = app-spezifisches Passwort
  (account.apple.com → Anmeldung und Sicherheit → App-spezifische Passwörter). Danach unter 🏡 Familie → Einrichten die
  Kalender anhaken – auch mit dir geteilte. Andere CalDAV-Server (z. B. Nextcloud `https://…/remote.php/dav`) gehen genauso.
- **Familien-Tablet**: unter 🏡 Familie → Einrichten ein eigenes Passwort setzen. Wer sich damit anmeldet, sieht nur die
  Familien-Seite (ein Jahr angemeldet); Admin-Sitzungen enden nach 30 Tagen.
- **Medien-Apps (🎬 Arr)**: unter ⚙️ Einstellungen → Medien-Apps je App Adresse und API-Schlüssel (Radarr/Sonarr/Prowlarr:
  Einstellungen → Allgemein; SABnzbd: Config → General → API Key; Seerr: Einstellungen → Allgemein; Jellyfin: Dashboard →
  API-Schlüssel). qBittorrent mit Benutzer und Passwort der Weboberfläche (nach 5 Fehlversuchen sperrt qBittorrent die Adresse
  eine Stunde). Für Recyclarr ab v9 die Serveradresse (Standardport 7982) und `RECYCLARR_API_KEY` hinterlegen.
  Für die Versionsanzeige und den Morgenbericht genügt Lesezugriff auf `GET /api/v1/server` mit Bearer-Token.
  Jede App ist optional.
- **Benachrichtigungen**: ntfy (Server + schwer erratbares Thema) und/oder Webhook-URL (z. B. n8n). Der Webhook
  bekommt JSON mit `title`, `message`, `priority`, `tags`, `time`. Sind beide eingerichtet, gilt eine Nachricht als
  zugestellt, sobald ein Kanal sie angenommen hat (der Ausfall des anderen steht im Protokoll).

## Im Container

| Befehl | Wirkung |
|---|---|
| `admin-dashboard-ctl passwd` | Passwort ändern (meldet alle Sitzungen ab) |
| `admin-dashboard-ctl logs [n]` | letzte Log-Zeilen |
| `admin-dashboard-ctl status` / `restart` | Dienststatus / Neustart |
| `admin-dashboard-ctl backup` | Daten inkl. Zugangsdaten nach `/root/…tar.gz` sichern |
| `admin-dashboard-ctl update [Version]` | neuesten Stand von GitHub holen und installieren |

Zugangsdaten fürs Dashboard: `cat /root/admin-dashboard.creds`. Code `/opt/admin-dashboard`,
Daten `/var/lib/admin-dashboard/*.json` (nur für den Dienstbenutzer `dashboard` lesbar), Port 8080 (alles), 8081
(nur Einkaufsliste, `DASHBOARD_SHOP_PORT`) und 8082 (nur Tonie-Liste zum Lesen, `DASHBOARD_TONIE_PORT`) im selben Prozess;
`0` schaltet einen der beiden Nebenports ab. Eigene Werte (Ports, Zeitzone `TZ=…`, Heimnetz `DASHBOARD_LAN=192.168.1.0/24`,
falls die automatische Erkennung nicht passt) kommen in `/etc/admin-dashboard.env`, eine Zeile je `NAME=Wert`; die Datei
übersteht Updates. Danach `admin-dashboard-ctl restart`.

## Eigenen Stand einspielen (Entwicklung)

```bash
./deploy.sh root@<Adresse des Containers>
```

Überträgt den Code vom eigenen Rechner, installiert Abhängigkeiten und startet den Dienst neu. Daten und Passwort bleiben erhalten.

## Lokal entwickeln

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
python3 tests/mocks.py &          # Fake-IONOS, -FRITZ!Box, -Proxy-Manager, -Proxmox, -Immich, -iCloud, -Home-Assistant (mit Bring!-/Cookidoo-Listen), -Battle.net (Zugangsdaten im Dateikopf)
export DASHBOARD_DATA_DIR=./.data IONOS_API_BASE=http://127.0.0.1:8765 FRITZBOX_PORT=49001 DASHBOARD_PORT=8099 DASHBOARD_SHOP_PORT=8098 DASHBOARD_TONIE_PORT=8097
export TONIES_CATALOG_URL=http://127.0.0.1:8765/tonies/toniesV2.json TONIES_WEB_PREFIX=http://127.0.0.1:8765/tonies/web/
.venv/bin/python manage.py passwd
.venv/bin/python run.py           # http://localhost:8099 – in den Einstellungen die Mock-Adressen eintragen
```

Ein leeres Datenverzeichnis zählt als Installation von vor dem Assistenten: alle Tools sind an. Den Assistenten wie bei
einer neuen Installation bekommt man mit `.venv/bin/python manage.py init` (vor dem ersten Start).

Schnelltest vor jedem Deploy (startet die Fake-Systeme selbst, braucht kein Test-Framework):

```bash
.venv/bin/python tests/smoke.py
```

## Aufbau

```
app/
  __init__.py        App-Fabrik, Startseite, Hintergrund-Jobs
  auth.py            Login + CSRF-Schutz für alle Formulare
  settings.py        Seite „Einstellungen“ (Formulare je Zugang in templates/settings/_forms.html)
  setup.py           Assistent (eine Seite je Tool) und Seite „Tools“ zum späteren Ein- und Ausschalten
  scheduler.py       Hintergrund-Thread für wiederkehrende Aufgaben
  integrations/      Clients: ionos_api, fritzbox_api (TR-064), proxmox_api, npm_api, immich_api, caldav_api, carddav_api,
                     homeassistant_api, battlenet_api, notify, buch_api (DNB-SRU/MARC21, Open Library, ISBN), ebay_api (Browse-API)
  tools/<name>/      je Tool ein Flask-Blueprint + TOOL-Objekt (Registry in tools/__init__.py; dort auch der Stand
                     an/aus in tools.json – registriert sind immer alle, der Schalter wirkt ohne Neustart)
  tools/proxmox/     __init__ (Übersicht, Start/Stopp), https (HTTPS für Proxmox: Schritte prüfen, Plugin, Domain, Bestellung)
  templates/<name>/  Seiten der Tools (erben von base.html)
  tools/family/      Familie: __init__ (Startseite), layout (Kachel-Raster), kalender, termine (Termin anlegen per CalDAV),
                     wear (Anzieh-Hinweis), tagesbild (der Tag in Bildern), frame (Fotorahmen), zuhause (Home Assistant)
  tools/einkauf/     Einkaufen: __init__ (Speicher einkauf.json mit Versionsnummer, Abgleich, Warteschlange, Seiten),
                     merge (Namen und Mengen zusammenführen, ohne Netz), ki (Claude über ai_task: zusammenfassen, Abteilungen)
  templates/einkauf/ Handy-Seite (index), Anmeldung über den Einkaufs-Port (login), Einrichten (settings)
  templates/family/  Familien-Seite: index, kalender, _month (Monatsraster), _icons (Linien-Icons), _handover (bringt/holt), _day (Tagesbild)
  tools/arr/         Arr: collect() fragt alle Medien-Apps parallel (jede für sich, Fehler je App), Seite mit Live-Teilen (data-live),
                     Aktionen (Seerr freigeben/ablehnen, SABnzbd/qBittorrent pausieren, Download ersetzen), check_job alle 5 Min
                     (gemerkte Anfrage-/Import-IDs, Problem-Schlüssel mit Zähler für „zweimal in Folge“), Zustand in arr.json
  integrations/arr_api.py  Starr (Radarr/Sonarr v3, Prowlarr v1), Sabnzbd, QBittorrent (Sitzung per Cookie, 5.x stop/start,
                     4.x pause/resume), Seerr (Titel/Poster je TMDB-Nummer, einen Tag gemerkt), Jellyfin (Sessions, Zähler), Recyclarr (Serverversion)
  tools/buecher/     Bücher: ein Buch ist eine „ref“ (ISBN-13 oder dnb:<Katalognummer> für Bücher ohne ISBN). Suche nach Titel
                     und Autor (DNB-Freitext, sonst Open Library), Nachschlagen (DNB + Open Library, einen Tag gemerkt),
                     Erstausgabe, eBay-Spanne (ISBN, sonst Titel und Autor), KI-Schätzung für den Weiterverkauf im Hintergrund
                     (ein Arbeiter, Status per estimate.json), Verlauf in buecher.json
  templates/buecher/ Handy-Seite (index, Scanner, Ergebnis), Einrichten (settings)
  tools/tonies/      Tonies: eine Figur ist ein „key“ (ha:<Geräte-ID> oder m:<Artikelnummer> für von Hand Eingetragenes = noch verpackt).
                     Abgleich mit Home Assistant (Job alle 6 h; was nicht mehr gemeldet wird, bleibt noch 7 Tage; eine leere
                     Antwort löscht nie), Angaben aus dem Katalog, Beschreibungen im Hintergrund (ein Arbeiter), Zustand in
                     tonies.json. /tonies/liste = nur lesen, über den Tonie-Port ohne Anmeldung
  tools/tonies/gehoert.py  Hitliste: liest den Verlauf der Boxen aus Home Assistant (Job alle 5 min, nur weiter ab dem
                     letzten Stand – nach einem Fehler derselbe Zeitraum noch einmal), macht daraus „Male“ (Figur auf Box,
                     mind. 60 s gespielt, Pause bis 10 min = dasselbe Mal) und merkt je Tag, Figur und Box [wie oft,
                     Sekunden] in tonies_gehoert.json; was gerade läuft, steht unter „open“ und zählt schon mit
  integrations/tonie_api.py  Katalog (tonies-json, verkleinert unter tonies/katalog.json und tonies/titel.json), Suche,
                     Produktseite von tonies.com (__NEXT_DATA__) → kurzer Anriss; prüft Bild- und Seitenadressen
  templates/tonies/  Liste (index: angemeldet, geteilt, nicht freigegeben), Hitliste (ranking), Einrichten (settings)
  static/            admin.css (Admin-Seiten), style.css + family.css (Familien-Seite, Einkaufen, Bücher), isbn-scan.js (EAN-13-Leser),
                     family-icon.png, einkauf-icon.png (Home-Bildschirm)
PRODUCT.md, DESIGN.md  Für wen das Dashboard ist und wie es aussieht (Farben, Schrift, Bausteine, Touch-Regeln)
deploy/              proxmox-install.sh (neuer Container auf dem Proxmox-Host), install.sh (im Container), systemd-Unit,
                     admin-dashboard-ctl
tests/mocks.py       Fake-Systeme für lokale Tests
tests/smoke.py       Schnelltest: Anmeldung, Rechte, Familien-Seite, Kalender, Einkaufen (auch Einkaufs-Port mit echtem waitress), Dienste,
                     Bücher, Tonies (auch Tonie-Port); ruft tests/scan_test.js auf, wenn node da ist
tests/scan_test.js   Strichcode-Leser mit erzeugten Bildern (unscharf, verrauscht, dick/dünn gedruckt, rückwärts, hochkant)
```

**Neues Tool:** Ordner `app/tools/<name>/` mit Blueprint und `TOOL = Tool(...)` anlegen (optional `jobs=[...]`
für Hintergrund-Aufgaben), Templates unter `app/templates/<name>/`, in `app/tools/__init__.py` eintragen (`TOOLS`,
`NAV_GROUPS`, `SETUP_ORDER`). Für den Assistenten gehören ins `TOOL`-Objekt: `about` (zwei, drei Sätze, was es im Alltag
bringt), `needs` und `optional` (Zugänge aus `integrations`, die es braucht bzw. nutzen kann), bei Bedarf `note` (was
außerhalb nötig ist) und `more` (Endpunkt und Text für den Feinschliff im Tool). Mehr braucht es nicht – die Seite im
Assistenten und unter „Tools“ entsteht daraus.
Zugänge über `app.integrations.<system>()`, Fehler als `IntegrationError` fangen, Daten über `app.storage`.
Jedes POST-Formular braucht `<input type="hidden" name="_csrf" value="{{ csrf_token() }}">`.

## Sicherheit

Das Dashboard kann Container stoppen, DNS-Einträge ändern und kennt die Zugangsdaten deiner Systeme (sie liegen im
Container in `/var/lib/admin-dashboard`, nur für den Dienstbenutzer lesbar, unverschlüsselt).
Es spricht nur HTTP. **Nicht über den Router freigeben.** Für Zugriff von unterwegs: VPN (z. B. FRITZ!Box-VPN)
oder Proxy Manager mit HTTPS **und** Zugriffsliste.

- **„Nur von zu Hause“** (Dienste, Sicherheit): Zugriffsliste mit dem Heimnetz und der eigenen Internet-Adresse.
  Die zweite ist nötig, weil der Router Zugriffe von zu Hause auf die eigene Subdomain umschreibt (NAT-Loopback);
  ein Job führt sie alle 5 Minuten nach.
- **Anmeldung:** nach 5 Fehlversuchen je Absender (bzw. 30 insgesamt in 10 Minuten) nur noch ein Versuch pro Minute.
- **Familien-Konto:** darf nur die in `auth.FAMILY_ENDPOINTS` aufgezählten Endpunkte. Neue Endpunkte dort bewusst eintragen.
- **Ausgeschaltete Tools:** ihre Seiten geben auf allen Ports 404 (auch Einkaufs- und Tonie-Port), ihre Aufgaben ruhen.
  Nur der Admin wird auf die Seite zum Einschalten geleitet. Assistent und „Tools“ sind nur für den Admin.
- **Startpasswort:** Der Installer setzt ein Zufallspasswort (`/root/admin-dashboard.creds` im Container); der Assistent
  bittet als Erstes um ein eigenes.
- **Einkaufs-Port (8081):** öffentlich über `einkaufen.…`, deshalb nur `auth.SHOP_ENDPOINTS` (Liste, Anmelden, `static`,
  `health`), alles andere 404, Anmeldung nur mit dem Familien-Passwort, `noindex`. Welcher Port es war, hängt am Socket
  (`app.shop_only` in `run.py`), nicht an `SERVER_PORT` – den setzt waitress hinter dem Proxy auf 443. Der Sicherheits-Check
  meldet einen Proxy Host auf diesen Port deshalb nicht als offene Admin-Oberfläche.
- **Tonie-Port (8082):** für `tonies.…`, ohne Anmeldung – deshalb nur `auth.TONIE_ENDPOINTS` (`/tonies/liste`, `static`,
  `health`) und nur `GET`/`HEAD`; alles andere 404, auch die Liste, solange „Liste teilen“ aus ist (Standard). Dort wird
  keine Sitzung gelesen und kein Cookie gesetzt (`_Sessions` in `app/__init__.py`) – ein Admin-Cookie aus dem Heimnetz gilt
  dort nichts. `noindex`, nicht einbettbar, `Referrer-Policy: no-referrer`. Hängt wie der Einkaufs-Port am Socket
  (`app.tonie_only`). Die Seite zeigt nur Bild, Serie, Titel, Eckdaten, Anriss und Titelliste; Kreativ-Tonies ohne den selbst
  vergebenen Namen (der nennt oft ein Kind), Ausgeblendetes gar nicht. Der Sicherheits-Check meldet einen Proxy Host auf
  diesen Port nicht als offene Admin-Oberfläche.
- **Tonies:** Das Familien-Konto darf ansehen, im Katalog suchen und von Hand Eingetragenes hinzufügen/entfernen;
  abgleichen, ausblenden und teilen nur der Admin. Texte von außen (Home Assistant, Katalog, tonies.com) setzt die Seite nur
  als Text; Bildadressen nur über `https` von tonies-Adressen, Links nur zu tonies.com. Von der Beschreibung bleibt nur ein
  kurzer Anriss gespeichert, der ganze Text steht bei tonies.com. Die Hitliste (was die Kinder wann hören) bleibt im Haus:
  nur für Angemeldete, nicht in `auth.TONIE_ENDPOINTS` – über den Tonie-Port gibt `/tonies/hitliste` 404, und die geteilte
  Liste nennt keine Hörzahlen.
- **Einkaufsliste:** geschrieben wird nur in die unter 🛒 Einkaufen gewählten To-do-Listen und nur über feste Dienste
  (`todo.update_item` mit Status, `todo.add_item`); Löschen gibt es nicht.
- **Home Assistant am Tablet:** schaltbar ist nur, was unter Familie → Einrichten ausgewählt wurde, und nur über feste
  Dienste (an/aus, Szene/Skript starten, Taste drücken). Schlösser, Alarmanlagen und Thermostat-Sollwerte bleiben außen vor.
- **Termine am Tablet:** geschrieben wird nur in den unter Familie → Einrichten gewählten Kalender, je Termin eine Datei
  `dash-….ics`. Löschen lässt sich am Tablet nur genau so eine Datei, also nur, was dort angelegt wurde.
- **Bücher:** Das Familien-Konto darf nachschlagen, schätzen lassen und den Verlauf pflegen (`auth.FAMILY_ENDPOINTS`),
  die KI-Auswahl und „Verlauf löschen“ nur der Admin. Nicht über den Einkaufs-Port erreichbar. KI höchstens 100-mal am Tag,
  höchstens 20 Schätzungen warten gleichzeitig; Texte von außen (DNB, eBay, KI) setzt die Seite nur als Text, eBay-Links nur zu ebay.*.
- **Kontakte:** Für das Alter bei Geburtstagen liest das Dashboard aus dem Adressbuch nur Name und Geburtstag (CardDAV,
  gleiche Zugangsdaten wie der Kalender). Am Tablet kommt davon nur das Alter an.
- **Fotos am Tablet:** abrufbar sind nur die Rückblicke von heute und die aktuelle Fotorahmen-Auswahl (100 Bilder, stündlich neu).
- **Hinter dem Proxy:** `X-Forwarded-Proto`/`-For` gelten nur von der Adresse des Proxy Managers (waitress `trusted_proxy`,
  siehe `run.py`): Secure-Cookie über HTTPS, echte Absender-Adresse. Nach dem ersten Einrichten des Proxy Managers den Dienst
  einmal neu starten (`systemctl restart admin-dashboard`).
- **HTTPS für Proxmox:** Der IONOS-Schlüssel (der aus den Einstellungen oder ein eigener) landet im DNS-Plugin von Proxmox
  (`/etc/pve/priv/acme/plugins.cfg`, nur root). Der A-Record zeigt auf die LAN-IP und darf nicht in DynDNS stehen (die Seite
  warnt). `Sys.Modify` für den Token ist nur zum Einrichten nötig, die Verlängerung macht Proxmox allein.
- **Medien-Apps:** Die Schlüssel für Radarr, Sonarr, Prowlarr, SABnzbd und Seerr geben volle Kontrolle über die App. Aktionen
  im Tool sind nur für den Admin (nicht in `auth.FAMILY_ENDPOINTS`) und gehen nur über feste Wege (freigeben/ablehnen, pausieren,
  Download entfernen mit Sperrliste). Der Sicherheits-Check meldet einen Proxy Host auf Radarr, Sonarr, Prowlarr, SABnzbd oder
  qBittorrent (Adresse aus den Einstellungen) ohne Zugriffsliste als offene Admin-Oberfläche; Seerr und Jellyfin nicht (eigener
  Login, für die Familie gedacht). Poster lädt der Browser von image.tmdb.org.
- Texte aus Formularen oder fremden Systemen nie in `onclick="…('{{ … }}')"` setzen, sondern `data-confirm` am Formular nutzen.
