# Klingel-Dashboard Brume 2 – v4.6.3

Klingel-Dashboard für den **GL.iNet Brume 2 (GL-MT2500)**. Es läuft im Autostart der
Brume und ersetzt den PC (v2.x) bzw. das RP2350-Board (v3.x):

| Port (Standard) | Seite        | Inhalt |
|-----------------|--------------|--------|
| **8081**        | Dashboard 1  | Kamerabild, Klingel-Symbol, Öffner-Taste |
| **8082**        | Dashboard 2  | gleiche Oberfläche, **dasselbe Kamerabild**, eigenes Klingel-Topic |
| **8083**        | Einrichtung  | Broker, Öffner, Topics, Kameras, Ports, Kameratest |

* Beide Dashboards senden beim Drücken der Öffnen-Taste **denselben MQTT-Befehl an
  denselben Broker** (wiederholt, solange gedrückt; beim Loslassen der Loslassen-Befehl).
* Jedes Dashboard klingelt auf **genau einem eigenen Topic** (z. B. Dashboard 1 auf
  `doorbell/bell1`, Dashboard 2 auf `doorbell/bell2`; `+`/`#` erlaubt, leere Payload =
  jede Nachricht auf dem Topic). Der Klingelton startet ohne „Tippen zum Starten“.
* Läuft auch auf dem **iPad mini 1 (iOS 9)**: reines ES5-JavaScript, Kamerabild als MJPEG.
* Port 80/443 bleiben frei für die GL.iNet-Oberfläche.

---

## Warum es jetzt ein Kamerabild gibt

Browser können RTSP nicht abspielen, das H.264-Video muss vorher umgewandelt werden.

* **RP2350 (v3.x):** Das Board kann H.264 nicht umwandeln. v3.1 hat den Stream
  roh an den Browser geschickt und dort mit *jmuxer* abgespielt. jmuxer braucht
  *Media Source Extensions* – die gibt es auf dem iPad mini 1 (iOS 9) nicht. Dazu kam
  die Fehlermeldung „Kamera antwortet nicht“ schon beim RTSP-Verbindungsaufbau.
* **Brume 2 (v4.0):** Hier wandelt **ffmpeg** auf der Brume den RTSP-Stream in
  MJPEG um – wie damals auf dem PC (v2.x). Ein MJPEG-Bild zeigt jeder Browser an,
  auch Safari auf iOS 9. ffmpeg baut die RTSP-Verbindung genauso auf wie VLC.
* **Wichtig:** Das `ffmpeg` aus den OpenWrt-Paketquellen ist **ohne H.264-Decoder**
  gebaut (Patent-Option ist dort abgeschaltet). Der Installer lädt deshalb ein
  statisch gebautes ffmpeg (johnvansickle.com, ARM64) nach
  `/root/Klingel-Dashboard/bin/ffmpeg`. Dieses kann auch H.265.

Kommt im Browser trotzdem kein Video an, wechselt das Dashboard automatisch auf
**Einzelbilder** (`/snapshot.jpg`, mehrere pro Sekunde).

---

## Installation

1. Die Datei `klingel-dashboard-brume2_v4.6.3.sh` auf die Brume kopieren,
   z. B. mit WinSCP (Protokoll SCP, Benutzer `root`) nach `/root/` oder per
   ```
   scp -O klingel-dashboard-brume2_v4.6.3.sh root@<IP-der-Brume>:/root/
   ```
2. Per SSH auf der Brume anmelden und starten:
   ```
   ssh root@<IP-der-Brume>
   sh /root/klingel-dashboard-brume2_v4.6.3.sh
   ```
3. Der Installer
   * installiert bei Bedarf **python3** (`opkg`),
   * kopiert das Programm nach `/root/Klingel-Dashboard`,
   * lädt **ffmpeg mit H.264** (ca. 25 MB),
   * richtet den **Autostart** ein (`/etc/init.d/klingel-dashboard`, startet nach jedem
     Neustart und nach Abstürzen automatisch neu),
   * trägt den Ordner in `/etc/sysupgrade.conf` ein (bleibt bei Firmware-Updates erhalten),
   * zeigt am Ende die Adressen der Dashboards.
4. Einrichtung im Browser öffnen: `http://<IP-der-Brume>:8083`
   → Broker, Öffner-Topics, Kamera-URLs eintragen → **Kamera mit diesen Werten testen**
   → **Speichern & Neustart**.

**Update:** neue Paketdatei genauso ausführen. Die `config.ini` bleibt erhalten.

### Alles in einem Ordner

Nach der Installation liegt alles in `/root/Klingel-Dashboard`, neben den anderen
Programmen (z. B. `Outfit-Dashboard`, `mqtt-dashboard`):

```
/root/Klingel-Dashboard/
├── klingel_server.py        Programm
├── config.ini               Einstellungen (lesbar, von Hand änderbar)
├── web/                     Dashboard- und Einrichtungsseite
├── bin/ffmpeg               ffmpeg mit H.264/H.265
├── logs/klingel.log         Betriebsprotokoll (max. 256 KB, dann klingel.log.1)
├── logs/install.log         Protokoll der letzten Installation
├── files/klingel-dashboard.init   Autostart-Skript
├── paket/                   das ausgeführte Installationspaket (wird hierher verschoben)
├── install.sh  uninstall.sh  ANLEITUNG.md  VERSION
```

Außerhalb des Ordners gibt es nur die Kopie des Autostart-Skripts
`/etc/init.d/klingel-dashboard` (Vorlage: `files/klingel-dashboard.init`). OpenWrt startet
Dienste nur von dort. Es muss eine echte Datei sein, kein Verweis – sonst führt OpenWrt den
Dienst unter zwei Namen und startet das Programm doppelt (Fehler bis v4.3.2). Die Version 4.0.0
hieß noch `Klingel-Dashboard-Brume2`; der Installer übernimmt `config.ini` und ffmpeg daraus
und entfernt den alten Ordner.

**Brume ohne Internet:** `ffmpeg-release-arm64-static.tar.xz` von
<https://johnvansickle.com/ffmpeg/> auf dem PC laden und in denselben Ordner wie die
Paketdatei (oder nach `/root/Klingel-Dashboard/paket/`) legen. Der Installer nimmt
dann das lokale Archiv.

### Firewall

Die Brume läuft als Netzwerkteilnehmer über LAN- und WAN-Port. Damit die Dashboards
auch über den **WAN-Port** erreichbar sind, legt das Programm eine Firewall-Regel
`Klingel-Dashboard` für die drei Ports an (abschaltbar auf der Einrichtungsseite).

---

## Bedienung im Alltag

| Befehl (SSH)                                  | Wirkung |
|-----------------------------------------------|---------|
| `/etc/init.d/klingel-dashboard restart`       | Dienst neu starten |
| `/etc/init.d/klingel-dashboard stop` / `start`| anhalten / starten |
| `tail -f /root/Klingel-Dashboard/logs/klingel.log` | Protokoll ansehen (Kamera-, MQTT-, Klingelmeldungen) |
| `sh /root/Klingel-Dashboard/uninstall.sh` | Autostart und Firewall-Regel entfernen (Ordner bleibt) |
| `sh /root/Klingel-Dashboard/uninstall.sh --alles` | zusätzlich den ganzen Ordner löschen |

Die Einstellungen stehen lesbar in `/root/Klingel-Dashboard/config.ini`.
Nach einer Änderung von Hand: `/etc/init.d/klingel-dashboard restart`.

---

## Kamera einrichten

Es gibt **eine Kamera (einen RTSP-Stream)**, die auf **beiden Dashboards** angezeigt wird.
ffmpeg holt den Stream nur einmal ab und verteilt die Bilder an alle geöffneten Seiten.


* **Kamera-URL:** dieselbe wie in VLC, z. B. `rtsp://192.168.1.200:554/stream2`.
  Benutzer und Passwort am besten in die eigenen Felder eintragen – Sonderzeichen
  wie `@ # : /` im Passwort werden dann richtig behandelt.
* **Substream nehmen** (z. B. 640×360 oder 1280×720). Die Brume muss jedes Bild
  dekodieren; ein 4K- oder 1080p-Hauptstream mit 25 B/s belastet ihre CPU stark.
* **Bilder pro Sekunde** (Standard 8), **maximale Breite** (960) und
  **JPEG-Qualität** (75 %) bestimmen Last und Datenmenge fürs iPad.
* **Sparmodus:** nur Schlüsselbilder dekodieren – sehr wenig CPU, dafür meist nur
  etwa 1 Bild pro Sekunde.
* Die Kamera wird nur abgerufen, solange ein Dashboard sie anzeigt (+30 s).
  Mit **Kamera dauerhaft abrufen** liegt beim Klingeln sofort ein Bild bereit.
* **Kameraquelle `jpeg`:** statt RTSP eine Standbild-URL der Kamera
  (`http://…/snapshot.jpg`), braucht kein ffmpeg.

### Meldungen im Kamerabild

| Meldung | Bedeutung |
|---------|-----------|
| Anmeldung abgelehnt | Kamera-Benutzer/Passwort falsch |
| Pfad nicht gefunden (404/454) | Stream-Pfad in der URL falsch |
| Verbindung abgelehnt | falscher Port oder RTSP in der Kamera aus |
| Zeitüberschreitung / nicht erreichbar | IP falsch oder Kamera nicht im selben Netz wie die Brume |
| Transport passt nicht | RTSP-Transport auf `udp` bzw. `tcp` umstellen |
| ffmpeg ohne H.264-Decoder | Installer erneut ausführen |
| Video kommt nicht an – Einzelbildmodus | Browser zeigt MJPEG nicht an, Dashboard nutzt Einzelbilder |

Die vollständige ffmpeg-Ausgabe zeigt der Knopf **Kamera mit diesen Werten testen**.

---

## Aktivitäten-Protokoll

Auf der Einrichtungsseite (Port 8083) zeigt die Karte **„Aktivitäten seit dem Start“** alles,
was seit dem letzten Start des Dienstes passiert ist – neueste Einträge oben, aktualisiert
alle 2 Sekunden:

| Kategorie | Einträge |
|---|---|
| Klingel | welches Dashboard geklingelt hat und über welches Topic (auch Testklingeln) |
| Türöffner | gedrückt (Dashboard, iPad-Adresse) und losgelassen (Haltedauer); Warnung, wenn MQTT getrennt war |
| Kamera | Bild läuft, Fehler, abgeschaltet; Umschalten auf Kamera 1/2 an den iPads |
| MQTT | verbunden, getrennt, Verbindungsfehler |
| Audio/iPad | Ton freigegeben/gesperrt, Klingelton gespielt oder nicht |
| Wetter, System | Abruffehler; Start, gespeicherte Einstellungen |

Über die Schaltflächen lässt sich nach Kategorie filtern (mit Anzahl), **anhalten** stoppt die
Aktualisierung zum Lesen, **als Text speichern** lädt die (gefilterte) Liste als Textdatei.
Das Protokoll liegt nur im Arbeitsspeicher (max. 5000 Einträge, schont den Flash) und beginnt
nach jedem Neustart des Dienstes – auch nach „Speichern & Neustart“ – von vorn. Das dauerhafte
technische Protokoll bleibt `logs/klingel.log`.

Bewegungen erscheinen bewusst **nicht** im Protokoll (und auch nicht in `logs/klingel.log`) –
sie werden nur als rote Rahmen im Kamerabild angezeigt.

## Klingel-Bilder

Bei jedem Klingeln – egal ob Dashboard 1 oder 2 – speichert die Brume **je ein Bild beider
Kameras**. Die letzten **20 Klingel-Ereignisse** bleiben erhalten, ältere werden samt Bildern
automatisch gelöscht. Die Bilder liegen in `/root/Klingel-Dashboard/klingelbilder/` und
überstehen Neustarts und Updates.

* Anzeigen: Einrichtungsseite (Port 8083) → Karte **„Klingel-Bilder · letzte Ereignisse“**.
  Antippen vergrößert ein Bild, mit ‹ › blättert man durch alle.
* Ein Ereignis einzeln oder alle löschen geht direkt in der Karte.
* Ein- und ausschalten sowie die Anzahl (20–50) ebenfalls dort, danach „Speichern & Neustart“.

**Bildstreifen im Dashboard:** Unten in beiden Dashboards zeigt ein schmaler Streifen die Bilder
der **primären Kamera** der letzten 20 Klingel-Ereignisse (beide Klingeln, neuestes links,
mit Datum und Uhrzeit; bei Ereignissen beider Dashboards zusätzlich der Dashboard-Titel).

* Bild antippen → groß über dem Livebild, mit Datum und Uhrzeit der Aufnahme.
* Irgendwo auf den Bildschirm tippen → wieder verkleinert, zurück zum Livebild.
* Klingelt es, wird sofort auf das Livebild der primären Kamera gewechselt.
* Nach 2 Minuten ohne Bedienung geht die Anzeige ebenfalls von selbst zurück zum Livebild.
* Der Streifen erscheint nur, wenn „Klingel-Bilder“ eingeschaltet und eine Kamera eingerichtet ist.
* Wird am selben Dashboard innerhalb von 10 s mehrmals geklingelt, zählt das als ein Ereignis.
* Läuft eine Kamera gerade nicht (niemand schaut zu), startet die Brume sie für das Bild;
  das Bild ist dann ein paar Sekunden nach dem Klingeln entstanden.
* Mit Admin-Passwort sind die Bilder nur nach Anmeldung sichtbar.
* Zum Ausprobieren bei einem Dashboard auf **Test** drücken.

## Zweite Kamera und Bewegungsmarkierung

**Sekundäre Kamera:** In der Einrichtung (Karte „Sekundäre Kamera“) einen zweiten RTSP-Stream
eintragen und Kameraquelle auf `rtsp` stellen. Auf beiden Dashboards schaltet dann ein
**Tippen aufs Kamerabild** zwischen Kamera 1 und Kamera 2 um; oben rechts im Bild steht,
welche Kamera gerade läuft. **Beim Klingeln wird automatisch auf Kamera 1 (primär)
zurückgeschaltet.** Die zweite Kamera wird nur abgerufen, solange sie angezeigt wird (+30 s).

**Bewegungsmarkierung:** Verändert sich im Bild der primären Kamera ein Bereich deutlich,
wird er mit einem **roten Rahmen** markiert. Verändert er sich eine einstellbare Zeit lang
(Standard **5 Sekunden**) nicht mehr, verschwindet der Rahmen wieder. Einstellungen in der
Karte „Primäre Kamera“:

| Einstellung | Bedeutung |
|---|---|
| Bewegung im primären Bild rot markieren | an/aus |
| Markierung entfernen nach … Sekunden | 1–120 s ohne Veränderung |
| Empfindlichkeit | 1 = nur starke Bewegungen, 10 = schon kleine |

Die Brume rechnet dafür nur mit einem 64×48-Pixel-Graustufenbild (5 Bilder/s), das derselbe
ffmpeg-Prozess nebenbei liefert – kaum zusätzliche Last (geschätzt 2–3 % eines Kerns).
Verglichen wird mit einem Hintergrundbild, das sich langsam anpasst: Bleibt etwas stehen
(z. B. ein abgestelltes Paket), gehört es nach etwa 2 Sekunden zum Hintergrund, danach
läuft die Haltezeit ab. Ein plötzlicher Helligkeitswechsel
über mehr als die Hälfte des Bildes (Licht an, Tag/Nacht-Umschaltung der Kamera) wird ignoriert.
Funktioniert mit Kameraquelle `rtsp` (nicht im Sparmodus empfehlenswert, da dann nur
Schlüsselbilder ausgewertet werden).

## Außentemperatur

Oben rechts im Dashboard steht die aktuelle Außentemperatur mit Wettersymbol und Ort.
Die Daten kommen von **open-meteo.com** (kostenlos, ohne Anmeldung oder API-Schlüssel),
die Brume fragt sie alle 10 Minuten ab – die iPads selbst brauchen kein Internet.

Einrichtung (Port 8083 → Karte „Außentemperatur“):

* **Ort:** Ortsname oder Postleitzahl, z. B. `Hamburg`, `20095` oder `Musterstadt, DE`
  (mit Ländercode, wenn es den Namen mehrfach gibt)
* oder **Breiten- und Längengrad** (genauer, z. B. aus Google Maps: Rechtsklick auf den Ort)
* **Ort und Temperatur prüfen** zeigt sofort, welcher Ort gefunden wurde und die Temperatur.

Beim Antippen bzw. Darüberfahren zeigt die Anzeige zusätzlich Wetterlage, gefühlte
Temperatur und Tagesminimum/-maximum. Ist das Internet weg, bleibt der letzte Wert stehen
und wird nach drei Intervallen grau dargestellt.

## Dauerbetrieb auf den beiden iPads (6. Generation)

Die Seiten sind für den Dauerbetrieb auf einem iPad im Querformat (1024×768) ausgelegt.

1. Seite in Safari öffnen (`http://<IP-der-Brume>:8081` bzw. `:8082`) →
   Teilen → **Zum Home-Bildschirm**. Vom Home-Bildschirm gestartet läuft sie im Vollbild.
   Als Symbol erscheint eine orange Klingel mit **1** bzw. **2**, als Name der Titel des
   Dashboards (z. B. „EG“); die Einrichtung (Port 8083) bekommt ein Zahnrad.
   iOS übernimmt Symbol und Name beim Hinzufügen – war die Seite schon vorher auf dem
   Home-Bildschirm, das alte Symbol löschen und die Seite neu hinzufügen.
2. **Einstellungen → Anzeige & Helligkeit → Automatische Sperre → Nie**, iPad am Netzteil.
3. **Einstellungen → Bedienungshilfen → Geführter Zugriff** einschalten und in der Seite
   dreimal die Home-Taste drücken – dann bleibt das iPad fest auf dem Dashboard.
4. Nach dem Öffnen **einmal irgendwo auf die Seite tippen**. Safari lässt Ton erst nach
   einer Berührung zu (das lässt sich auf dem iPad nicht abschalten). Solange der Ton
   gesperrt ist, ist der AUDIO-Punkt rot und unten im Bild blinkt der Knopf
   **„Klingelton einschalten – hier tippen“**. Ein Probeklingeln gibt es nicht; zum Testen
   oben auf **AUDIO** tippen.
   Die Seite prüft alle 3 Minuten, ob der Ton noch freigegeben ist, und kontrolliert bei
   jedem Klingeln, ob der Ton wirklich läuft. Geht die Freigabe verloren, wird der Punkt
   rot und der Knopf erscheint wieder. Jedes Klingeln steht mit Ergebnis im Protokoll
   (`grep -E "KLINGEL|IPAD" /root/Klingel-Dashboard/logs/klingel.log`).
   Klappt die Freigabe nicht, steht der Grund im Ereignis-Log und in
   `/root/Klingel-Dashboard/logs/klingel.log` (Zeilen mit `[IPAD1]`/`[IPAD2]`). Danach bleibt der Ton frei,
   solange die Seite offen ist; die Seite lädt sich dafür nie selbst neu.
5. Lautstärke hoch, Lautlos-Schalter aus.
6. **Blockierungsmodus (Lockdown Mode):** Ist er auf dem iPad an, schaltet Safari Web Audio
   und WAV-Ton ab. Das Dashboard spielt den Klingelton dann als AAC/MP3 – das reicht.
   Wer Web Audio zusätzlich möchte: in Safari auf „Aa“ bzw. das Seitenmenü tippen →
   Website-Einstellungen → Blockierungsmodus für diese Website ausschalten.

Damit das Bild über Tage stabil bleibt, verbindet die Seite den Videostrom alle
20 Minuten unauffällig neu und bei Aussetzern sofort.

## Audio

Der Klingelton wird im Browser erzeugt und startet automatisch. Wo der Browser Ton
ohne Berührung blockiert (Safari auf dem iPad), gibt die **erste beliebige Berührung**
den Ton unsichtbar frei – ohne Overlay. Der grüne **AUDIO**-Punkt zeigt, dass er aktiv
ist. Für Ton bei gesperrtem iPad: Lautlos-Schalter aus, Seite im Vordergrund lassen
(Auto-Sperre am besten auf „Nie“).

---

## HTTP-Schnittstelle

| Dashboard (8081/8082) | |
|---|---|
| `GET /` | Dashboard |
| `GET /stream.mjpg` | Kamerabild als MJPEG |
| `GET /snapshot.jpg` | aktuelles Einzelbild |
| `GET /api/poll` | Klingel-Zähler, MQTT- und Kamerastatus |
| `POST /api/press`, `POST /api/release` | Öffner-Befehl senden |

| Einrichtung (8083) | |
|---|---|
| `GET/POST /api/settings` | Einstellungen lesen/speichern (danach Neustart) |
| `GET /api/status` | Version, IPs, MQTT, ffmpeg, Kameras |
| `POST /api/test_cam` | Kamera einmalig testen |
| `POST /api/test_bell` | Testklingeln (ohne MQTT) |
| `GET /cam/snapshot.jpg` | Vorschaubild |
| `GET /api/klingelbilder` | gespeicherte Klingel-Ereignisse (JSON) |
| `GET /klingelbilder/<id>_<kamera>.jpg` | Bild eines Ereignisses |
| `POST /api/klingelbilder/loeschen` | `{"id": "…"}` = ein Ereignis, `{}` = alle löschen |

---

## Versionsverlauf

* **v4.6.3** – Bildstreifen im Dashboard
  * unten im Dashboard die Bilder der primären Kamera der letzten 20 Klingel-Ereignisse
  * Antippen vergrößert mit Datum/Uhrzeit, Tippen auf den Bildschirm oder Klingeln = zurück zum Livebild
  * Klingel-Bilder: Standard und Minimum jetzt 20 Ereignisse (vorhandene 10 werden automatisch 20)

* **v4.6.2** – „Geister-Klingeln“ behoben
  * die Tonprüfung des Dashboards (alle 3 min und beim Aufwachen des Displays) spielte die
    Klingeldatei hörbar an und verließ sich auf 0,4 s Stille am Anfang; meldete das iPad die
    Abspielposition verspätet, war der Gong zu hören – ohne Eintrag im Protokoll oder in MQTT
  * die Prüfung läuft jetzt stumm, echtes Klingeln schaltet den Ton immer wieder ein

* **v4.6.1** – Bewegungen werden nicht mehr ins Aktivitäten-Protokoll geschrieben
  (die roten Rahmen im Kamerabild bleiben)

* **v4.6.0** – Klingel-Bilder
  * bei jedem Klingeln (beide Dashboards) je ein Bild beider Kameras speichern
  * die letzten 10 Ereignisse bleiben (einstellbar 1–50), auch nach Neustart
  * Anzeige in der Einrichtung mit Vergrößerung, Blättern und Löschen

* **v4.5.1** – App-Symbole für den Home-Bildschirm
  * eigenes Symbol je Seite (Klingel 1, Klingel 2, Zahnrad für die Einrichtung),
    Name = Dashboard-Titel, Web-App-Manifest, Favicon
  * Symbole auch bei Admin-Passwort abrufbar (iOS sendet dafür keine Anmeldung)

* **v4.5.0** – Aktivitäten-Protokoll in der Einrichtung
  * alle Aktivitäten seit dem Start: Klingel, Bewegung (Beginn/Ende), Türöffner,
    Kamera, MQTT, Audio der iPads, Wetter, System
  * Filter nach Kategorie mit Anzahl, Anhalten, Export als Textdatei

* **v4.4.0** – zweite Kamera und Bewegungsmarkierung
  * sekundärer RTSP-Stream, Umschalten per Tippen aufs Bild, beim Klingeln zurück auf Kamera 1
  * rote Rahmen um Bereiche mit starker Veränderung im primären Bild, Entfernen nach
    einstellbarer Zeit ohne Veränderung (Standard 5 s), Empfindlichkeit einstellbar
  * Einrichtung: Karten für primäre und sekundäre Kamera (je Vorschau und Test)

* **v4.3.3** – Autostart nur noch einmal
  * Ursache der doppelten Instanzen gefunden: `/etc/init.d/klingel-dashboard` war seit
    v4.0.1 ein Verweis. OpenWrt benennt einen Dienst nach dem Verweisziel – beim Booten hieß
    er `klingel-dashboard`, beim manuellen Start `klingel-dashboard.init`. Zwei Dienste
    starteten das Programm doppelt (v4.3.2: beendeten sich gegenseitig, kein Kamerabild)
  * Autostart-Skript ist wieder eine echte Datei; der Installer entfernt beide alten
    Dienste über `ubus` und warnt, falls OpenWrt noch zwei Dienste führt

* **v4.3.2** – nur noch eine Instanz
  * Fehler behoben: beim Update lief die alte Version weiter (hielt die Ports, iPads zeigten
    die alte Versionsnummer) und beide Instanzen warfen sich beim MQTT-Broker gegenseitig
    raus (gleiche Client-ID) – Verbindungsabbrüche alle paar Sekunden
  * das Programm beendet beim Start alle anderen laufenden Instanzen (auch alte Versionen)
    und hält eine Sperrdatei; bekommt es seine Ports nicht, beendet es sich ganz
  * Installer beendet übrig gebliebene Prozesse und prüft danach Version und Instanzzahl
  * Hinweis im Protokoll, wenn der Broker immer kurz nach der Anmeldung trennt
    (doppelte Client-ID)

* **v4.3.1** – Klingeln zuverlässiger
  * Fehler behoben: nach einem Neustart des Brume-Dienstes (z. B. nach „Speichern“)
    verpassten die iPads Klingeln, weil der Klingel-Zähler wieder bei 0 begann
  * jedes Klingeln wird kontrolliert: läuft der Ton nach 1,5 s nicht, wird die Tondatei
    neu geladen und erneut gestartet; klappt das nicht, wird der Punkt rot
  * Prüfung der Ton-Freigabe alle 3 Minuten und beim Wiedererscheinen der Seite
  * kein Probeklingeln mehr beim Einschalten des Tons (Test über „AUDIO“)
  * Ergebnis jedes Klingelns im Brume-Protokoll

* **v4.3.0** – aktuelle Außentemperatur
  * Temperatur, Wettersymbol und Ort in der Kopfzeile beider Dashboards
  * Daten von Open-Meteo (ohne API-Schlüssel), Abruf durch die Brume alle 10 min
  * Ort per Name/Postleitzahl (automatische Suche) oder Koordinaten, Test-Knopf
  * Abruf über Python-HTTPS, ersatzweise curl/wget; Installer ergänzt python3-openssl

* **v4.2.4** – Klingelton als AAC/MP3
  * Safari lehnte den WAV-Ton ab (Code 4) und Web Audio fehlte – typisch für den
    Blockierungsmodus (Lockdown Mode). Die Brume erzeugt den Klingelton jetzt mit ffmpeg
    zusätzlich als AAC (m4a) und MP3; das iPad nimmt das erste Format, das es abspielen kann
  * Diagnosezeile im Protokoll: Web Audio vorhanden?, unterstützte Tonformate

* **v4.2.3** – Tondatei auf dem iPad
  * Safari meldete „NotSupportedError“: sein Media-Player lehnte die Tondatei vom
    HTTP-Server ab. Der Klingelton wird jetzt vorab geladen und als Blob abgespielt;
    Teilantworten (Range) kommen zusätzlich als HTTP/1.1
  * Protokoll meldet auch Erfolg („Datei-Ton freigegeben“, „WebAudio aktiv“),
    gleiche Meldungen nur noch einmal

* **v4.2.2** – Ton-Freigabe auf dem iPad
  * echter Knopf „Klingelton einschalten“ im Bild, klingelt zur Bestätigung einmal
  * Web Audio wird erst beim Tippen angelegt (iOS-Vorgabe), bei Bedarf neu
  * Freigabe nur über echte Gesten (touchend/click), touchstart zählt auf iOS nicht
  * Audio-Fehler der iPads werden mit Grund in logs/klingel.log geschrieben

* **v4.2.1** – Klingelton auf dem iPad
  * Klingelton zusätzlich als Datei `klingel.wav` vom Brume-Server (mit Byte-Range,
    wie Safari es für Audio verlangt) – auf iOS zuverlässiger als reines Web Audio
  * Freischalten bei der ersten Berührung (touchend/click), Web Audio als Ersatz
  * gut sichtbarer Hinweis im Kamerabild, solange der Ton gesperrt ist
  * Tippen auf „AUDIO“ oben spielt den Klingelton zum Test
  * Audio-Zustand und JavaScript-Fehler erscheinen im Ereignis-Log

* **v4.2.0** – ein Klingel-Topic je Dashboard, Dauerbetrieb auf iPad (6. Gen.)
  * je Webseite genau ein Klingel-Signal (Topic + Payload), ein Klingel-Symbol
  * Hinweis „TON AUS – BITTE ANTIPPEN“, solange Safari den Ton sperrt
  * Videostrom wird alle 20 min neu verbunden (stabil im Dauerbetrieb)
  * veraltete Einträge in der config.ini werden entfernt

* **v4.1.0** – eine Kamera für beide Dashboards
  * nur noch ein RTSP-Stream (Abschnitt `[kamera]` in der config.ini), ein ffmpeg-Prozess
  * Einrichtungsseite mit einer Kamerakarte, Dashboard-Karten nur noch Port, Titel, Klingeln
  * alte config.ini: die Kamera von Dashboard 1 wird automatisch übernommen

* **v4.0.1** – alles in einem Ordner `/root/Klingel-Dashboard`
  * Ordner wird als Erstes angelegt (auch bei Abbruch sichtbar, mit `logs/install.log`)
  * Betriebsprotokoll `logs/klingel.log`, Autostart-Skript aus dem Ordner
  * Installationspaket wird nach `paket/` verschoben, `uninstall.sh --alles`

* **v4.0.0** – Version für GL.iNet Brume 2 (Python, nur Standardbibliothek)
  * Kamerabild über ffmpeg → MJPEG (iOS-9-tauglich), automatischer Einzelbild-Rückfall
  * statisches ffmpeg mit H.264/H.265, da das OpenWrt-Paket kein H.264 kann
  * klare Fehlermeldungen der Kamera, Kameratest mit Vorschau auf der Einrichtungsseite
  * Autostart über procd, Firewall-Regel, bleibt bei Firmware-Updates erhalten
  * zwei Dashboards (8081/8082), gemeinsamer Öffner, getrennte Klingel-Topics,
    Einrichtung auf 8083, Audio ohne „Tippen zum Starten“
* v3.1.0 – RP2350-MINI(ETH), direkter RTSP-Client (kein Bild)
* v3.0.0 – RP2350-MINI(ETH), Kamera nur über externe URL
* v2.3.1 – Python/Windows-Version mit ffmpeg
