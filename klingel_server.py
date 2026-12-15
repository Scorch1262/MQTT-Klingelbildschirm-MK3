#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Klingel-Dashboard Brume 2  –  v4.6.3
====================================

Laeuft auf einem GL.iNet Brume 2 (GL-MT2500, OpenWrt) im Autostart und stellt bereit:

  * Dashboard 1 (Standard-Port 8081) und Dashboard 2 (Standard-Port 8082)
      - dasselbe Kamerabild auf beiden (ein RTSP-Stream -> ffmpeg -> MJPEG, auch iOS 9)
      - Türöffner-Taste: beide Dashboards senden denselben MQTT-Befehl an denselben Broker
      - je Dashboard ein eigenes Klingel-Topic, Klingelton im Browser
      - aktuelle Außentemperatur (Open-Meteo, ohne API-Schlüssel)
  * Einrichtungsseite (Standard-Port 8083): Broker, Topics, Kameras, Ports, Kameratest

Nur Python-Standardbibliothek (Python >= 3.7), dazu ffmpeg mit H.264-Decoder.
Konfiguration: config.ini im Programmordner (menschenlesbar).
"""

import base64
import json
import math
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import select
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

APP_NAME = "Klingel-Dashboard Brume 2"
APP_VERSION = "4.6.3"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get("KLINGEL_CONFIG") or os.path.join(BASE_DIR, "config.ini")
WEB_DIR = os.path.join(BASE_DIR, "web")

NUM_SITES = 2
NUM_BELLS = 1                # je Dashboard genau ein Klingel-Topic
BELL_ACTIVE_S = 3.0          # Klingel-Symbol bleibt 3 s aktiv
CAM_LINGER_S = 30.0          # Kamera läuft nach dem letzten Zuschauer noch 30 s weiter
CAM_FIRST_FRAME_S = 20.0     # so lange darf das erste Bild dauern
CAM_STALL_S = 12.0           # kein neues Bild -> ffmpeg neu starten
START_TIME = time.time()
BOOT_ID = "%x" % int(START_TIME * 1000)   # ändert sich bei jedem Start -> Dashboards setzen Klingel-Zähler neu


LOG_DIR = os.path.join(BASE_DIR, "logs")
LOG_FILE = os.path.join(LOG_DIR, "klingel.log")
LOG_MAX = 256 * 1024          # danach -> klingel.log.1 (schont den Flash)
_LOG_LOCK = threading.Lock()


def log(tag, msg):
    line = "[%s] [%s] %s\n" % (time.strftime("%H:%M:%S"), tag, msg)
    sys.stdout.write(line)
    sys.stdout.flush()
    with _LOG_LOCK:
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > LOG_MAX:
                os.replace(LOG_FILE, LOG_FILE + ".1")
            with open(LOG_FILE, "a", encoding="utf-8") as fh:
                fh.write(time.strftime("%Y-%m-%d ") + line)
        except OSError:
            pass


# ═══════════════════════════════════════════════════════════════════════════
#   Aktivitäten-Protokoll (nur im Arbeitsspeicher, aktuelle Laufzeit)
# ═══════════════════════════════════════════════════════════════════════════

import collections

EVENTS = collections.deque(maxlen=5000)       # ältere Einträge fallen heraus
EVENT_LOCK = threading.Lock()
EVENT_SEQ = [0]
EVENT_COUNT = collections.Counter()           # je Kategorie seit Start (auch herausgefallene)
EVENT_CATS = {
    "klingel": "Klingel", "oeffner": "Türöffner", "kamera": "Kamera",
    "mqtt": "MQTT", "audio": "Audio/iPad", "wetter": "Wetter", "system": "System",
}


def event(cat, text, level="info"):
    """Aktivität merken (für die Einrichtungsseite). level: info | ok | warn | err"""
    with EVENT_LOCK:
        EVENT_SEQ[0] += 1
        EVENTS.append({"id": EVENT_SEQ[0], "t": round(time.time(), 1), "cat": cat, "lvl": level,
                       "text": str(text)[:300]})
        EVENT_COUNT[cat] += 1


def events_since(since, limit=1000):
    with EVENT_LOCK:
        out = [e for e in EVENTS if e["id"] > since]
        first = EVENTS[0]["id"] if EVENTS else 0
        counts = dict(EVENT_COUNT)
    return out[-limit:], first, counts


# ═══════════════════════════════════════════════════════════════════════════
#   Konfiguration (Schema -> config.ini, Einrichtungsseite, Validierung)
# ═══════════════════════════════════════════════════════════════════════════

def _f(sec, key, typ, default, label, hint="", **kw):
    d = {"sec": sec, "key": key, "type": typ, "default": default, "label": label, "hint": hint}
    d.update(kw)
    return d


def cam_fields(sec, typ, url):
    return [
        _f(sec, "kamera_typ", "choice", typ, "Kameraquelle",
           "rtsp = Videostream über ffmpeg (RTSP oder HTTP), jpeg = Standbild-URL der Kamera",
           options=["rtsp", "jpeg", "aus"]),
        _f(sec, "kamera_url", "str", url, "Kamera-URL",
           "dieselbe URL wie in VLC; Zugangsdaten besser in die Felder darunter"),
        _f(sec, "kamera_benutzer", "str", "", "Kamera-Benutzer"),
        _f(sec, "kamera_passwort", "pass", "", "Kamera-Passwort"),
        _f(sec, "rtsp_transport", "choice", "tcp", "RTSP-Transport",
           "tcp ist fast immer richtig", options=["tcp", "udp"]),
        _f(sec, "bilder_pro_sekunde", "int", 8, "Bilder pro Sekunde", min=1, max=25),
        _f(sec, "max_breite", "int", 960, "Maximale Bildbreite (Pixel)",
           "kleiner = weniger Last für Brume und iPad", min=160, max=1920),
        _f(sec, "jpeg_qualitaet", "int", 75, "JPEG-Qualität (%)", min=30, max=95),
        _f(sec, "sparmodus", "bool", False, "Sparmodus (nur Schlüsselbilder)",
           "sehr wenig CPU, dafür meist nur 1 Bild pro Sekunde oder weniger"),
        _f(sec, "immer_aktiv", "bool", False, "Kamera dauerhaft abrufen",
           "sonst nur, solange ein Dashboard sie anzeigt (+30 s)"),
        _f(sec, "bildmodus", "choice", "auto", "Bildmodus im Browser",
           "auto = Video (MJPEG), bei Problemen automatisch Einzelbilder",
           options=["auto", "mjpeg", "einzelbild"]),
    ]


def build_schema():
    s = [
        _f("allgemein", "einrichtung_port", "port", 8083, "Port der Einrichtungsseite"),
        _f("allgemein", "admin_passwort", "pass", "", "Passwort der Einrichtungsseite",
           "leer = kein Schutz, Benutzername beliebig"),
        _f("allgemein", "firewall_freigeben", "bool", True, "Ports in der Brume-Firewall freigeben",
           "nötig, wenn die Dashboards über den WAN-Port erreicht werden"),
        _f("allgemein", "ffmpeg_pfad", "str", "", "Pfad zu ffmpeg",
           "leer = automatisch (bin/ffmpeg im Programmordner, sonst System)"),

        _f("mqtt", "broker", "str", "192.168.1.100", "Broker (IP oder Hostname)"),
        _f("mqtt", "port", "port", 1883, "Broker-Port"),
        _f("mqtt", "benutzer", "str", "", "Benutzer", "leer = ohne Anmeldung"),
        _f("mqtt", "passwort", "pass", "", "Passwort"),
        _f("mqtt", "client_id", "str", "klingel-brume2", "Client-ID",
           "muss im Netz eindeutig sein – zwei Geräte mit gleicher ID werfen sich gegenseitig raus"),

        _f("oeffner", "topic_druecken", "str", "doorbell/opener", "Topic beim Drücken"),
        _f("oeffner", "payload_druecken", "str", "OPEN", "Payload beim Drücken"),
        _f("oeffner", "topic_loslassen", "str", "doorbell/opener", "Topic beim Loslassen",
           "leer = beim Loslassen nichts senden"),
        _f("oeffner", "payload_loslassen", "str", "CLOSE", "Payload beim Loslassen"),
        _f("oeffner", "wiederholung_ms", "int", 500, "Wiederholung solange gedrückt (ms)",
           "der Drücken-Befehl wird in diesem Abstand wiederholt", min=100, max=5000),
    ]
    # Außentemperatur aus dem Internet (Open-Meteo, ohne API-Schlüssel)
    s += [
        _f("wetter", "aktiv", "bool", True, "Außentemperatur anzeigen",
           "Daten von open-meteo.com, die Brume braucht dafür Internet"),
        _f("wetter", "ort", "str", "", "Ort",
           "Ortsname oder Postleitzahl, z. B. \"Hamburg\", \"20095\" oder \"Musterstadt, DE\""),
        _f("wetter", "breite", "str", "", "Breitengrad (optional)",
           "z. B. 53.55 – zusammen mit dem Längengrad genauer als der Ortsname"),
        _f("wetter", "laenge", "str", "", "Längengrad (optional)", "z. B. 9.99"),
        _f("wetter", "intervall_min", "int", 10, "Aktualisieren alle (Minuten)", min=5, max=120),
    ]
    # Primäre und sekundäre Kamera – beide auf beiden Dashboards (Umschalten per Tippen)
    s += cam_fields("kamera", "rtsp", "rtsp://192.168.1.200:554/stream2")
    s += cam_fields("kamera2", "aus", "")
    s += [
        _f("bewegung", "aktiv", "bool", True, "Bewegung im primären Bild rot markieren",
           "nur bei Kameraquelle rtsp; die Brume vergleicht ein kleines Graustufenbild"),
        _f("bewegung", "haltezeit_s", "int", 5, "Markierung entfernen nach (Sekunden ohne Veränderung)",
           min=1, max=120),
        _f("bewegung", "empfindlichkeit", "int", 5, "Empfindlichkeit (1 = nur starke, 10 = schon kleine Bewegungen)",
           min=1, max=10),
    ]
    s += [
        _f("klingelbilder", "aktiv", "bool", True, "Beim Klingeln Bilder beider Kameras speichern",
           "egal welches Dashboard klingelt; liegen im Ordner klingelbilder/ und bleiben nach einem Neustart erhalten"),
        _f("klingelbilder", "anzahl", "int", 20, "Anzahl gespeicherter Klingel-Ereignisse",
           "ältere Ereignisse und ihre Bilder werden automatisch gelöscht; die Dashboards zeigen "
           "unten die Bilder der primären Kamera der letzten 20", min=20, max=50),
    ]
    for n in range(1, NUM_SITES + 1):
        sec = "dashboard%d" % n
        s += [
            _f(sec, "port", "port", 8080 + n, "Port"),
            _f(sec, "titel", "str", "Eingang %d" % n, "Titel"),
        ]
        for b in range(1, NUM_BELLS + 1):
            s += [
                _f(sec, "klingel%d_name" % b, "str", "Klingel", "Name des Klingel-Symbols"),
                _f(sec, "klingel%d_topic" % b, "str", ("doorbell/bell%d" % n) if b == 1 else "",
                   "Klingel-Topic", "MQTT-Topic, das dieses Dashboard klingeln lässt; + und # erlaubt"),
                _f(sec, "klingel%d_payload" % b, "str", "RING", "Klingel-Payload",
                   "leer = jede Nachricht auf dem Topic klingelt"),
            ]
    return s


SCHEMA = build_schema()
CAM_KEYS = [f["key"] for f in SCHEMA if f["sec"] == "kamera"]
SECTION_TITLES = {
    "allgemein": "Allgemein",
    "mqtt": "MQTT-Broker",
    "oeffner": "Türöffner (beide Dashboards)",
    "kamera": "Primäre Kamera (beide Dashboards)",
    "kamera2": "Sekundäre Kamera (per Tippen aufs Bild umschalten)",
    "bewegung": "Bewegungsmarkierung (primäre Kamera)",
    "wetter": "Außentemperatur",
    "klingelbilder": "Klingel-Bilder",
}
for _n in range(1, NUM_SITES + 1):
    SECTION_TITLES["dashboard%d" % _n] = "Dashboard %d" % _n


def fid(f):
    return "%s.%s" % (f["sec"], f["key"])


def parse_bool(v):
    return str(v).strip().lower() in ("1", "ja", "true", "yes", "on", "an", "wahr")


def coerce(f, raw):
    """Rohwert (Text) -> typisierter Wert; wirft ValueError mit deutscher Meldung."""
    t = f["type"]
    if t == "bool":
        if isinstance(raw, bool):
            return raw
        return parse_bool(raw)
    if t in ("int", "port"):
        try:
            v = int(str(raw).strip())
        except ValueError:
            raise ValueError("%s: '%s' ist keine Zahl" % (f["label"], raw))
        lo, hi = (1, 65535) if t == "port" else (f.get("min", -10 ** 9), f.get("max", 10 ** 9))
        if v < lo or v > hi:
            raise ValueError("%s: %d liegt nicht zwischen %d und %d" % (f["label"], v, lo, hi))
        return v
    if t == "choice":
        v = str(raw).strip().lower()
        if v not in f["options"]:
            raise ValueError("%s: erlaubt sind %s" % (f["label"], ", ".join(f["options"])))
        return v
    v = str(raw).replace("\r", "").replace("\n", " ").strip()
    if len(v) > 300:
        raise ValueError("%s: zu lang" % f["label"])
    return v


def read_ini(path):
    data = {}
    sec = None
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            for line in fh:
                line = line.strip()
                if not line or line[0] in "#;":
                    continue
                if line.startswith("[") and line.endswith("]"):
                    sec = line[1:-1].strip().lower()
                    continue
                if "=" in line and sec:
                    k, v = line.split("=", 1)
                    data["%s.%s" % (sec, k.strip().lower())] = v.strip()
    except FileNotFoundError:
        return None
    return data


def load_config():
    raw = read_ini(CONFIG_PATH)
    cfg = {}
    problems = []
    migrated = False
    if raw is not None and not any(k.startswith("kamera.") for k in raw):
        # v4.0.x hatte je Dashboard eine Kamera -> Kamera von Dashboard 1 übernehmen
        for k in list(raw):
            if k.startswith("dashboard1.") and k.split(".", 1)[1] in CAM_KEYS:
                raw["kamera." + k.split(".", 1)[1]] = raw[k]
                migrated = True
    for f in SCHEMA:
        k = fid(f)
        if raw is not None and k in raw:
            try:
                cfg[k] = coerce(f, raw[k])
            except ValueError as e:
                problems.append(str(e))
                cfg[k] = f["default"]
        else:
            cfg[k] = f["default"]
    if raw is None:
        save_config(cfg)
        log("CFG", "config.ini neu angelegt: %s" % CONFIG_PATH)
    elif migrated or problems or any(k not in cfg for k in raw) or any(fid(f) not in raw for f in SCHEMA):
        # veraltete Eintraege (z. B. klingel2/klingel3 aus v4.1) entfernen
        save_config(cfg)
        log("CFG", "Kamera-Einstellungen von Dashboard 1 als gemeinsame Kamera übernommen" if migrated
            else "config.ini auf aktuelle Version gebracht")
    for p in problems:
        log("CFG", "WARNUNG %s -> Standardwert" % p)
    return cfg


def fmt_value(f, v):
    if f["type"] == "bool":
        return "ja" if v else "nein"
    return str(v)


def save_config(cfg):
    lines = [
        "# ================================================================",
        "#  %s  -  Konfiguration" % APP_NAME,
        "#  Wird auch von der Einrichtungsseite geschrieben.",
        "#  Nach Änderung von Hand: /etc/init.d/klingel-dashboard restart",
        "# ================================================================",
        "",
    ]
    cur = None
    for f in SCHEMA:
        if f["sec"] != cur:
            cur = f["sec"]
            if lines[-1] != "":
                lines.append("")
            lines.append("[%s]" % cur)
        c = f["label"]
        if f["type"] == "choice":
            c += " (" + " | ".join(f["options"]) + ")"
        elif f["type"] == "bool":
            c += " (ja | nein)"
        if f.get("hint"):
            c += " - " + f["hint"]
        lines.append("# " + c)
        lines.append("%s = %s" % (f["key"], fmt_value(f, cfg[fid(f)])))
    text = "\n".join(lines) + "\n"
    tmp = CONFIG_PATH + ".neu"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, CONFIG_PATH)


CFG = load_config()


def cam_cfg(sec="kamera"):
    """Einstellungen einer Kamera ("kamera" = primär, "kamera2" = sekundär)."""
    p = sec + "."
    return {k[len(p):]: v for k, v in CFG.items() if k.startswith(p)}


def site_cfg(n):
    """Teil-Konfiguration eines Dashboards als dict ohne Sektionspraefix."""
    p = "dashboard%d." % n
    return {k[len(p):]: v for k, v in CFG.items() if k.startswith(p)}


OPENER = {}     # Dashboard -> {"start", "last"} für das Aktivitäten-Protokoll


def site_title(n):
    return CFG.get("dashboard%d.titel" % n) or ("Dashboard %d" % n)


def site_bells(n):
    sc = site_cfg(n)
    out = []
    for b in range(1, NUM_BELLS + 1):
        t = sc["klingel%d_topic" % b]
        if t:
            out.append({"id": b, "name": sc["klingel%d_name" % b] or ("B%d" % b),
                        "topic": t, "payload": sc["klingel%d_payload" % b]})
    return out


# ═══════════════════════════════════════════════════════════════════════════
#   MQTT (minimaler 3.1.1-Client, QoS 0/1 empfangen, QoS 0 senden)
# ═══════════════════════════════════════════════════════════════════════════

def topic_matches(flt, topic):
    if flt == topic:
        return True
    fp, tp = flt.split("/"), topic.split("/")
    for i, part in enumerate(fp):
        if part == "#":
            return True
        if i >= len(tp):
            return False
        if part != "+" and part != tp[i]:
            return False
    return len(fp) == len(tp)


def _mqtt_str(s):
    b = s.encode("utf-8")
    return struct.pack("!H", len(b)) + b


def _mqtt_len(n):
    out = bytearray()
    while True:
        d = n % 128
        n //= 128
        if n:
            d |= 0x80
        out.append(d)
        if not n:
            return bytes(out)


class MQTTClient(threading.Thread):
    KEEPALIVE = 30

    def __init__(self, on_message):
        threading.Thread.__init__(self, daemon=True, name="mqtt")
        self.on_message = on_message
        self.sock = None
        self.connected = False
        self.state = "startet"
        self.send_lock = threading.Lock()
        self.stop_evt = threading.Event()
        self.last_tx = 0.0
        self.last_rx = 0.0
        self.pkt_id = 1
        self._t_ok = 0.0
        self.quick_drops = 0
        self.last_err = ""

    # -- Hilfen --------------------------------------------------------------
    def _send(self, data):
        with self.send_lock:
            if not self.sock:
                raise OSError("keine Verbindung")
            self.sock.sendall(data)
            self.last_tx = time.time()

    def _recv_exact(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise OSError("Verbindung vom Broker geschlossen")
            buf += chunk
        return bytes(buf)

    def _read_packet(self, first_byte):
        mult, rl = 1, 0
        for _ in range(4):
            d = self._recv_exact(1)[0]
            rl += (d & 0x7F) * mult
            mult *= 128
            if not d & 0x80:
                break
        else:
            raise OSError("MQTT-Protokollfehler")
        body = self._recv_exact(rl) if rl else b""
        return first_byte, body

    def topics(self):
        seen = []
        for n in range(1, NUM_SITES + 1):
            for b in site_bells(n):
                if b["topic"] not in seen:
                    seen.append(b["topic"])
        return seen

    # -- Ablauf --------------------------------------------------------------
    def run(self):
        while not self.stop_evt.is_set():
            host, port = CFG["mqtt.broker"], CFG["mqtt.port"]
            if not host:
                self.state = "kein Broker eingetragen"
                time.sleep(5)
                continue
            t_conn = [0.0]
            try:
                self.state = "verbinde mit %s:%d" % (host, port)
                self._t_ok = 0.0
                self._session(host, port)
            except Exception as e:  # noqa
                t_conn[0] = self._t_ok
                if t_conn[0] and time.time() - t_conn[0] < 20:
                    self.quick_drops += 1
                    if self.quick_drops == 3:
                        event("mqtt", "Broker trennt immer kurz nach der Anmeldung – doppelte Client-ID?", "warn")
                        log("MQTT", "HINWEIS: Broker trennt immer kurz nach der Anmeldung. Meist nutzt ein "
                                    "anderes Gerät/Programm dieselbe Client-ID '%s' – in der Einrichtung "
                                    "eine eindeutige Client-ID eintragen." % CFG["mqtt.client_id"])
                elif t_conn[0]:
                    self.quick_drops = 0
                msg = str(e) or e.__class__.__name__
                if isinstance(e, socket.timeout):
                    msg = "Zeitüberschreitung"
                elif isinstance(e, ConnectionRefusedError):
                    msg = "Verbindung abgelehnt (Port/Broker prüfen)"
                elif isinstance(e, socket.gaierror):
                    msg = "Hostname nicht auflösbar"
                if self.connected or msg != self.last_err:
                    # gleiche Meldung bei jedem Wiederholversuch nur einmal (bis zur nächsten Verbindung)
                    log("MQTT", "getrennt: %s" % msg)
                    event("mqtt", ("Verbindung getrennt: %s" if self.connected else "keine Verbindung: %s") % msg, "err")
                    self.last_err = msg
                self.state = "Fehler: %s" % msg
            finally:
                self.connected = False
                with self.send_lock:
                    if self.sock:
                        try:
                            self.sock.close()
                        except OSError:
                            pass
                    self.sock = None
            self.stop_evt.wait(3)

    def _session(self, host, port):
        s = socket.create_connection((host, port), timeout=6)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with self.send_lock:
            self.sock = s
        # CONNECT
        user, pw = CFG["mqtt.benutzer"], CFG["mqtt.passwort"]
        flags = 0x02
        payload = _mqtt_str(CFG["mqtt.client_id"] or ("klingel-%d" % os.getpid()))
        if user:
            flags |= 0x80
            payload += _mqtt_str(user)
            if pw:
                flags |= 0x40
                payload += _mqtt_str(pw)
        vh = _mqtt_str("MQTT") + bytes([4, flags]) + struct.pack("!H", self.KEEPALIVE)
        body = vh + payload
        self._send(b"\x10" + _mqtt_len(len(body)) + body)
        hdr, body = self._read_packet(self._recv_exact(1)[0])
        if hdr >> 4 != 2 or len(body) < 2:
            raise OSError("unerwartete Antwort statt CONNACK")
        if body[1] != 0:
            reasons = {1: "Protokollversion abgelehnt", 2: "Client-ID abgelehnt", 3: "Broker nicht verfügbar",
                       4: "Benutzer/Passwort falsch", 5: "nicht berechtigt"}
            raise OSError("Broker lehnt ab: %s" % reasons.get(body[1], "Code %d" % body[1]))
        # SUBSCRIBE
        tops = self.topics()
        if tops:
            pid = self._next_id()
            sb = struct.pack("!H", pid) + b"".join(_mqtt_str(t) + b"\x00" for t in tops)
            self._send(b"\x82" + _mqtt_len(len(sb)) + sb)
        self.connected = True
        self.last_err = ""
        self.state = "verbunden mit %s:%d" % (host, port)
        self._t_ok = time.time()
        self.last_rx = time.time()
        log("MQTT", "%s, abonniert: %s" % (self.state, ", ".join(tops) or "-"))
        event("mqtt", "%s" % self.state.replace("verbunden mit", "verbunden mit Broker"), "ok")
        s.settimeout(1.0)
        while not self.stop_evt.is_set():
            try:
                first = s.recv(1)
            except socket.timeout:
                first = None
            now = time.time()
            if first is not None:
                if not first:
                    raise OSError("Verbindung vom Broker geschlossen")
                s.settimeout(10)
                hdr, body = self._read_packet(first[0])
                s.settimeout(1.0)
                self.last_rx = now
                self._on_packet(hdr, body)
            if now - self.last_tx > self.KEEPALIVE / 2:
                self._send(b"\xc0\x00")
            if now - self.last_rx > self.KEEPALIVE * 1.5:
                raise OSError("Broker antwortet nicht mehr")

    def _next_id(self):
        self.pkt_id = self.pkt_id % 65535 + 1
        return self.pkt_id

    def _on_packet(self, hdr, body):
        typ = hdr >> 4
        if typ == 3:
            qos = (hdr >> 1) & 3
            tl = struct.unpack("!H", body[:2])[0]
            topic = body[2:2 + tl].decode("utf-8", "replace")
            off = 2 + tl
            if qos:
                pid = body[off:off + 2]
                off += 2
                if qos == 1:
                    self._send(b"\x40\x02" + pid)
                elif qos == 2:
                    self._send(b"\x50\x02" + pid)
            try:
                self.on_message(topic, body[off:])
            except Exception as e:  # noqa
                log("MQTT", "Fehler bei Nachricht: %s" % e)
        elif typ == 6:      # PUBREL (QoS 2) -> PUBCOMP
            self._send(b"\x70\x02" + body[:2])

    def publish(self, topic, payload):
        if not topic:
            return False
        if not self.connected:
            log("MQTT", "nicht verbunden - %s nicht gesendet" % topic)
            return False
        body = _mqtt_str(topic) + payload.encode("utf-8")
        try:
            self._send(b"\x30" + _mqtt_len(len(body)) + body)
            log("MQTT", "-> %s: %s" % (topic, payload))
            return True
        except OSError as e:
            log("MQTT", "Senden fehlgeschlagen: %s" % e)
            return False

    def stop(self):
        self.stop_evt.set()


# ═══════════════════════════════════════════════════════════════════════════
#   Klingel-Zustand
# ═══════════════════════════════════════════════════════════════════════════

BELL_LOCK = threading.Lock()
BELL_COUNT = {}     # (site, bell) -> Anzahl
BELL_UNTIL = {}     # (site, bell) -> Zeitpunkt bis aktiv


def ring(site, bell, reason):
    with BELL_LOCK:
        BELL_COUNT[(site, bell)] = BELL_COUNT.get((site, bell), 0) + 1
        BELL_UNTIL[(site, bell)] = time.time() + BELL_ACTIVE_S
    log("KLINGEL", "Dashboard %d / Klingel %d (%s)" % (site, bell, reason))
    title = CFG.get("dashboard%d.titel" % site) or ("Dashboard %d" % site)
    event("klingel", "%s klingelt (%s)" % (title, reason), "warn")
    threading.Thread(target=capture_ring, args=(site, title, reason), daemon=True, name="klingelbild").start()


def on_mqtt_message(topic, payload):
    text = payload.decode("utf-8", "replace").strip()
    log("MQTT", "<- %s: %s" % (topic, text[:80]))
    for n in range(1, NUM_SITES + 1):
        for b in site_bells(n):
            if not topic_matches(b["topic"], topic):
                continue
            if b["payload"] and b["payload"].strip() != text:
                continue
            ring(n, b["id"], "MQTT %s" % topic)


# ═══════════════════════════════════════════════════════════════════════════
#   ffmpeg
# ═══════════════════════════════════════════════════════════════════════════

FFMPEG = {"path": "", "version": "", "h264": False, "hevc": False, "checked": False}


def find_ffmpeg():
    cands = []
    if CFG["allgemein.ffmpeg_pfad"]:
        cands.append(CFG["allgemein.ffmpeg_pfad"])
    cands += [os.path.join(BASE_DIR, "bin", "ffmpeg"), shutil.which("ffmpeg") or "", "/usr/bin/ffmpeg"]
    best = None
    for c in cands:
        if not c or not os.path.isfile(c) or not os.access(c, os.X_OK):
            continue
        info = {"path": c, "version": "", "h264": False, "hevc": False, "checked": True}
        try:
            v = subprocess.run([c, "-hide_banner", "-version"], stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=20).stdout.decode("utf-8", "replace")
            m = re.search(r"ffmpeg version (\S+)", v)
            info["version"] = m.group(1) if m else "?"
            mm = re.match(r"n?(\d+)\.", info["version"])
            info["major"] = int(mm.group(1)) if mm else 99
            d = subprocess.run([c, "-hide_banner", "-decoders"], stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=20).stdout.decode("utf-8", "replace")
            info["h264"] = bool(re.search(r"^\s*V\S*\s+h264\s", d, re.M))
            info["hevc"] = bool(re.search(r"^\s*V\S*\s+hevc\s", d, re.M))
        except Exception as e:  # noqa
            log("FFMPEG", "%s nicht nutzbar: %s" % (c, e))
            continue
        if info["h264"]:
            best = info
            break
        if best is None:
            best = info
    FFMPEG.clear()
    FFMPEG.update(best or {"path": "", "version": "", "h264": False, "hevc": False, "checked": True})
    if FFMPEG["path"]:
        log("FFMPEG", "%s (Version %s, H.264: %s, H.265: %s)" % (
            FFMPEG["path"], FFMPEG["version"], "ja" if FFMPEG["h264"] else "NEIN",
            "ja" if FFMPEG["hevc"] else "nein"))
        if not FFMPEG["h264"]:
            log("FFMPEG", "WARNUNG: diesem ffmpeg fehlt der H.264-Decoder (OpenWrt-Paket). "
                          "install.sh installiert eine passende Version nach bin/ffmpeg.")
    else:
        log("FFMPEG", "WARNUNG: kein ffmpeg gefunden - RTSP-Kameras funktionieren nicht")


def explain_ffmpeg_error(text):
    t = text.lower()
    rules = [
        ("401", "Anmeldung abgelehnt - Kamera-Benutzer/Passwort prüfen"),
        ("unauthorized", "Anmeldung abgelehnt - Kamera-Benutzer/Passwort prüfen"),
        ("403", "Zugriff verweigert (403) - Benutzerrechte der Kamera prüfen"),
        ("404", "Pfad nicht gefunden (404) - Stream-Pfad der URL prüfen"),
        ("454", "Stream nicht gefunden (454) - Stream-Pfad der URL prüfen"),
        ("connection refused", "Verbindung abgelehnt - IP/Port prüfen, RTSP in der Kamera aktiv?"),
        ("no route to host", "Kamera nicht erreichbar (keine Route) - IP und Netz prüfen"),
        ("network is unreachable", "Netz nicht erreichbar - Brume-Netzwerk prüfen"),
        ("timed out", "Zeitüberschreitung - Kamera antwortet nicht"),
        ("timeout", "Zeitüberschreitung - Kamera antwortet nicht"),
        ("name or service not known", "Hostname nicht auflösbar"),
        ("invalid data found", "Kamera liefert unlesbare Daten - URL/Stream prüfen"),
        ("decoder (codec h264) not found", "ffmpeg ohne H.264-Decoder - install.sh erneut ausführen"),
        ("decoder (codec hevc) not found", "Kamera sendet H.265 - ffmpeg ohne H.265, Kamera auf H.264 stellen"),
        ("could not find codec parameters", "Videoformat nicht erkannt - anderen Stream (z. B. Substream) probieren"),
        ("nonmatching transport", "Transport passt nicht - RTSP-Transport auf udp/tcp umstellen"),
        ("unsupported transport", "Transport passt nicht - RTSP-Transport auf udp/tcp umstellen"),
        ("461", "Transport passt nicht - RTSP-Transport auf udp/tcp umstellen"),
        ("protocol not found", "URL-Schema nicht unterstützt (rtsp:// oder http:// verwenden)"),
    ]
    for key, msg in rules:
        if key in t:
            return msg
    return ""


def jpeg_size(data):
    i, n = 2, len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        m = data[i + 1]
        if m in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack("!HH", data[i + 5:i + 9])
            return w, h
        if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
            i += 2
            continue
        seg = struct.unpack("!H", data[i + 2:i + 4])[0]
        i += 2 + seg
    return 0, 0


def with_credentials(url, user, pw):
    if not user:
        return url
    p = urllib.parse.urlsplit(url)
    if "@" in p.netloc:
        return url
    cred = urllib.parse.quote(user, safe="")
    if pw:
        cred += ":" + urllib.parse.quote(pw, safe="")
    return urllib.parse.urlunsplit((p.scheme, cred + "@" + p.netloc, p.path, p.query, p.fragment))


def mask_url(url):
    return re.sub(r"(://[^:/@]+):[^@/]*@", r"\1:***@", url)


MOTION_W, MOTION_H, MOTION_FPS = 64, 48, 5
MOTION_CELL = 4                                   # Raster 16 x 12 Zellen


def ffmpeg_args(cam, url, single=False, motion_fd=None):
    q = int(round(2 + (95 - cam["jpeg_qualitaet"]) * 20.0 / 65.0))
    args = [FFMPEG["path"], "-hide_banner", "-nostdin", "-loglevel", "error"]
    if url.lower().startswith("rtsp"):
        args += ["-rtsp_transport", cam["rtsp_transport"]]
    if cam["sparmodus"] and not single:
        args += ["-skip_frame", "nokey"]
    args += ["-fflags", "nobuffer", "-flags", "low_delay",
             "-analyzeduration", "3000000", "-probesize", "3000000",
             "-i", url, "-an", "-sn", "-dn"]
    vf = []
    if not single:
        vf.append("select='isnan(prev_selected_t)+gte(t-prev_selected_t,%.3f)'"
                  % (1.0 / max(1, cam["bilder_pro_sekunde"]) * 0.95))
    vf.append("scale='min(%d,iw)':-2" % cam["max_breite"])
    vf.append("format=yuvj420p")
    args += ["-vf", ",".join(vf)]
    if not single:
        # keine Bildverdopplung: Bilder so weitergeben, wie der Filter sie auswaehlt
        args += (["-fps_mode", "passthrough"] if FFMPEG.get("major", 99) >= 5 else ["-vsync", "0"])
    args += ["-c:v", "mjpeg", "-q:v", str(q)]
    if single:
        args += ["-frames:v", "1", "-f", "image2", "pipe:1"]
    else:
        args += ["-flush_packets", "1", "-f", "mjpeg", "pipe:1"]
        if motion_fd is not None:
            # zweite Ausgabe: winziges Graustufenbild für die Bewegungserkennung
            args += ["-an", "-sn", "-dn",
                     "-vf", "fps=%d,scale=%d:%d,format=gray" % (MOTION_FPS, MOTION_W, MOTION_H),
                     "-flush_packets", "1", "-f", "rawvideo", "pipe:%d" % motion_fd]
    return args


class MotionDetector:
    """Vergleicht jedes Graustufenbild (64x48) mit einem Hintergrundbild, das sich langsam
    an die Szene anpasst (gleitender Mittelwert, ein stehendes Objekt ist nach ca. 2 s
    "Hintergrund"). So wird die ganze bewegte Fläche erfasst, nicht nur ihre Kanten.
    Raster 16x12: eine Zelle gilt als verändert, wenn genug Pixel deutlich abweichen – in
    zwei aufeinanderfolgenden Bildern (gegen Bildrauschen). Weicht mehr als die Hälfte
    aller Zellen ab (Licht an/aus, Tag/Nacht-Umschaltung), wird der Hintergrund neu gesetzt.
    Rechtecke umfassen zusammenhängende Zellen, die sich innerhalb der Haltezeit verändert haben."""

    def __init__(self):
        self.gw, self.gh = MOTION_W // MOTION_CELL, MOTION_H // MOTION_CELL
        self.prev = None
        self.prev_hit = [False] * (self.gw * self.gh)
        self.last = [0.0] * (self.gw * self.gh)
        self.lock = threading.Lock()
        self.frames = 0

    BG_ALPHA = 0.25          # Anpassung je Bild (5 Bilder/s -> ~95 % nach 2,4 s)

    def reset(self):
        with self.lock:
            self.prev = None
            self.prev_hit = [False] * (self.gw * self.gh)
            self.last = [0.0] * (self.gw * self.gh)

    def feed(self, frame, sens):
        sens = max(1, min(10, sens))
        thr = int(52 - sens * 4)                    # Grauwert-Unterschied pro Pixel (48 … 12)
        min_px = max(2, int(round(10 - sens * 0.8)))  # veränderte Pixel je Zelle (von 16)
        bg = self.prev
        self.frames += 1
        if bg is None or len(bg) != len(frame):
            self.prev = [float(v) for v in frame]
            return
        prev = bg
        W, C, gw, gh = MOTION_W, MOTION_CELL, self.gw, self.gh
        hits = [False] * (gw * gh)
        n_hit = 0
        for cy in range(gh):
            for cx in range(gw):
                cnt = 0
                for yy in range(cy * C, cy * C + C):
                    o = yy * W + cx * C
                    for xx in range(o, o + C):
                        d = frame[xx] - prev[xx]
                        if d > thr or -d > thr:
                            cnt += 1
                if cnt >= min_px:
                    hits[cy * gw + cx] = True
                    n_hit += 1
        a = self.BG_ALPHA
        if n_hit > gw * gh // 2:                    # Helligkeitssprung -> Hintergrund neu
            self.prev = [float(v) for v in frame]
            self.prev_hit = [False] * (gw * gh)
            return
        self.prev = [b + a * (f - b) for b, f in zip(bg, frame)]
        now = time.time()
        with self.lock:
            for i, h in enumerate(hits):
                if h and self.prev_hit[i]:
                    self.last[i] = now
            self.prev_hit = hits

    def boxes(self, hold):
        """-> Liste von [x, y, b, h] (0…1) der Bereiche mit Veränderung in den letzten `hold` s."""
        now = time.time()
        gw, gh = self.gw, self.gh
        with self.lock:
            act = [now - t < hold for t in self.last]
        seen = [False] * (gw * gh)
        out = []
        for i in range(gw * gh):
            if not act[i] or seen[i]:
                continue
            stack = [i]
            seen[i] = True
            x0 = x1 = i % gw
            y0 = y1 = i // gw
            while stack:
                k = stack.pop()
                kx, ky = k % gw, k // gw
                x0, x1, y0, y1 = min(x0, kx), max(x1, kx), min(y0, ky), max(y1, ky)
                for dy in (-1, 0, 1):        # Nachbarn inkl. Diagonale und 1 Zelle Lücke
                    for dx in (-2, -1, 0, 1, 2):
                        nx, ny = kx + dx, ky + dy
                        if 0 <= nx < gw and 0 <= ny < gh:
                            j = ny * gw + nx
                            if act[j] and not seen[j]:
                                seen[j] = True
                                stack.append(j)
            out.append([x0, y0, x1, y1])
        # überlappende Rechtecke zusammenfassen
        merged = True
        while merged and len(out) > 1:
            merged = False
            for a in range(len(out)):
                for b in range(a + 1, len(out)):
                    A, B = out[a], out[b]
                    if A[0] <= B[2] + 1 and B[0] <= A[2] + 1 and A[1] <= B[3] + 1 and B[1] <= A[3] + 1:
                        out[a] = [min(A[0], B[0]), min(A[1], B[1]), max(A[2], B[2]), max(A[3], B[3])]
                        del out[b]
                        merged = True
                        break
                if merged:
                    break
        res = []
        for b in out:   # halbe Zelle Rand, damit teilweise erfasste Randzellen mit drin sind
            x0 = max(0.0, (b[0] - 0.5) / gw)
            y0 = max(0.0, (b[1] - 0.5) / gh)
            x1 = min(1.0, (b[2] + 1.5) / gw)
            y1 = min(1.0, (b[3] + 1.5) / gh)
            res.append([round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)])
        return res


def grab_single_frame(cam, timeout=20):
    """Einmaliger Kameratest (Einrichtungsseite). -> (jpeg|None, meldung, log)"""
    typ = cam["kamera_typ"]
    url = cam["kamera_url"].strip()
    if typ == "aus" or not url:
        return None, "Kamera ist ausgeschaltet oder keine URL eingetragen", ""
    if typ == "jpeg":
        try:
            data = fetch_jpeg(url, cam["kamera_benutzer"], cam["kamera_passwort"], 10)
            return data, "OK", ""
        except Exception as e:  # noqa
            return None, http_error_text(e), str(e)
    if not FFMPEG.get("path"):
        return None, "ffmpeg fehlt - install.sh erneut ausführen", ""
    full = with_credentials(url, cam["kamera_benutzer"], cam["kamera_passwort"])
    try:
        r = subprocess.run(ffmpeg_args(cam, full, single=True), stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, "Zeitüberschreitung nach %d s - Kamera liefert kein Bild" % timeout, ""
    err = r.stderr.decode("utf-8", "replace").strip()
    err = err.replace(full, mask_url(full))
    if r.returncode == 0 and r.stdout[:2] == b"\xff\xd8":
        return r.stdout, "OK", err
    return None, explain_ffmpeg_error(err) or "ffmpeg-Fehler (Code %d)" % r.returncode, err[-1500:]


def http_error_text(e):
    if isinstance(e, urllib.error.HTTPError):
        if e.code == 401:
            return "Anmeldung abgelehnt (401) - Kamera-Benutzer/Passwort prüfen"
        if e.code == 404:
            return "Pfad nicht gefunden (404)"
        return "HTTP-Fehler %d" % e.code
    s = str(getattr(e, "reason", e))
    return explain_ffmpeg_error(s) or ("Fehler: %s" % s)


def fetch_jpeg(url, user, pw, timeout):
    pm = urllib.request.HTTPPasswordMgrWithDefaultRealm()
    if user:
        pm.add_password(None, url, user, pw)
    opener = urllib.request.build_opener(urllib.request.HTTPBasicAuthHandler(pm),
                                         urllib.request.HTTPDigestAuthHandler(pm))
    req = urllib.request.Request(url, headers={"User-Agent": "KlingelDashboard/" + APP_VERSION})
    with opener.open(req, timeout=timeout) as r:
        data = r.read(8 * 1024 * 1024)
    if data[:2] != b"\xff\xd8":
        raise ValueError("Antwort ist kein JPEG-Bild")
    return data


# ═══════════════════════════════════════════════════════════════════════════
#   Kamera-Worker
# ═══════════════════════════════════════════════════════════════════════════

class Camera(threading.Thread):
    def __init__(self, n=1, sec="kamera"):
        threading.Thread.__init__(self, daemon=True, name=sec)
        self.n = n
        self.tag = "KAMERA" if n == 1 else "KAMERA%d" % n
        self.cfg = cam_cfg(sec)
        self.motion = MotionDetector() if (n == 1 and CFG["bewegung.aktiv"]) else None
        self.cond = threading.Condition()
        self.frame = None
        self.frame_id = 0
        self.frame_time = 0.0
        self.size = (0, 0)
        self.fps = 0.0
        self.stamps = []
        self.state = "ruht"
        self.message = ""
        self.detail = ""
        self.last_demand = 0.0
        self.proc = None
        self.stop_evt = threading.Event()
        self.clients = {}           # cid -> {"frames": n, "last": t}
        self.clients_lock = threading.Lock()

    # -- Zuschauer ----------------------------------------------------------
    def demand(self):
        self.last_demand = time.time()

    def wanted(self):
        c = self.cfg
        if c["kamera_typ"] == "aus" or not c["kamera_url"].strip():
            return False
        return c["immer_aktiv"] or (time.time() - self.last_demand) < CAM_LINGER_S

    def client_frame(self, cid):
        if not cid:
            return
        with self.clients_lock:
            e = self.clients.setdefault(cid, {"frames": 0, "last": 0.0})
            e["frames"] += 1
            e["last"] = time.time()

    def client_frames(self, cid):
        with self.clients_lock:
            now = time.time()
            for k in [k for k, v in self.clients.items() if now - v["last"] > 600]:
                del self.clients[k]
            e = self.clients.get(cid)
            return e["frames"] if e else 0

    def wait_frame(self, last_id, timeout):
        with self.cond:
            if self.frame_id == last_id or self.frame is None:
                self.cond.wait(timeout)
            if self.frame is None or self.frame_id == last_id:
                return None, last_id
            return self.frame, self.frame_id

    def _publish(self, data):
        now = time.time()
        with self.cond:
            self.stamps.append(now)
            while self.stamps and now - self.stamps[0] > 4.0:
                self.stamps.pop(0)
            span = now - self.stamps[0] if len(self.stamps) > 1 else 0
            self.fps = (len(self.stamps) - 1) / span if span >= 1.0 else 0.0
            self.frame = data
            self.frame_id += 1
            self.frame_time = now
            if self.frame_id % 25 == 1:
                self.size = jpeg_size(data)
            self.cond.notify_all()
        if self.state != "laeuft":
            self.state = "laeuft"
            self.message = ""
            self.detail = ""
            log(self.tag, "Bild empfangen (%dx%d)" % jpeg_size(data))

    def status(self):
        age = time.time() - self.frame_time if self.frame_time else None
        st = {"state": self.state, "msg": self.message, "detail": self.detail,
              "fps": round(self.fps if self.state == "laeuft" else 0, 1),
              "w": self.size[0], "h": self.size[1],
              "age": round(age, 1) if age is not None else None,
              "typ": self.cfg["kamera_typ"], "n": self.n}
        if self.motion is not None and self.state == "laeuft" and self.cfg["kamera_typ"] == "rtsp":
            st["boxes"] = self.motion.boxes(CFG["bewegung.haltezeit_s"])
        return st

    # -- Ablauf -------------------------------------------------------------
    def run(self):
        backoff = 2.0
        while not self.stop_evt.is_set():
            if not self.wanted():
                if self.cfg["kamera_typ"] == "aus" or not self.cfg["kamera_url"].strip():
                    self.state, self.message = "aus", "keine Kamera eingetragen"
                else:
                    self.state, self.message = "ruht", ""
                self.fps = 0.0
                self.stop_evt.wait(0.3)
                backoff = 2.0
                continue
            ok = False
            try:
                if self.cfg["kamera_typ"] == "jpeg":
                    ok = self._run_jpeg()
                else:
                    ok = self._run_ffmpeg()
            except Exception as e:  # noqa
                self.state, self.message = "fehler", "interner Fehler: %s" % e
                log(self.tag, self.message)
            if self.stop_evt.is_set():
                break
            if ok:
                backoff = 2.0
            else:
                self.stop_evt.wait(backoff)
                backoff = min(backoff * 1.6, 15.0)

    def _run_ffmpeg(self):
        if not FFMPEG.get("path"):
            self.state, self.message = "fehler", "ffmpeg fehlt - install.sh erneut ausführen"
            self.stop_evt.wait(10)
            return False
        url = with_credentials(self.cfg["kamera_url"].strip(), self.cfg["kamera_benutzer"],
                               self.cfg["kamera_passwort"])
        mr = mw = None
        if self.motion is not None:
            mr, mw = os.pipe()
            self.motion.reset()
        args = ffmpeg_args(self.cfg, url, motion_fd=mw)
        if self.state != "laeuft":
            self.state, self.message = "verbinde", "verbinde mit Kamera ..."
        log(self.tag, "starte ffmpeg: %s%s" % (mask_url(url), " (mit Bewegungserkennung)" if mw else ""))
        err_lines = []
        try:
            proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0,
                                    pass_fds=(mw,) if mw is not None else ())
        finally:
            if mw is not None:
                os.close(mw)
        self.proc = proc

        if mr is not None:
            def read_motion(fd=mr):
                size = MOTION_W * MOTION_H
                buf = bytearray()
                try:
                    while True:
                        chunk = os.read(fd, 65536)
                        if not chunk:
                            break
                        buf += chunk
                        while len(buf) >= size:
                            frame = bytes(buf[:size])
                            del buf[:size]
                            try:
                                self.motion.feed(frame, CFG["bewegung.empfindlichkeit"])
                            except Exception as e:  # noqa
                                log(self.tag, "Bewegungserkennung: %s" % e)
                finally:
                    os.close(fd)
            threading.Thread(target=read_motion, daemon=True, name="bewegung").start()

        def read_err():
            for line in iter(proc.stderr.readline, b""):
                s = line.decode("utf-8", "replace").strip()
                if s:
                    err_lines.append(s.replace(url, mask_url(url)))
                    del err_lines[:-15]
        threading.Thread(target=read_err, daemon=True).start()

        buf = bytearray()
        started = time.time()
        got_any = False
        last_frame = started
        fd = proc.stdout.fileno()
        try:
            while not self.stop_evt.is_set():
                r, _, _ = select.select([fd], [], [], 1.0)
                now = time.time()
                if r:
                    chunk = os.read(fd, 262144)
                    if not chunk:
                        break
                    buf += chunk
                    while True:
                        s = buf.find(b"\xff\xd8")
                        if s < 0:
                            del buf[:-1]
                            break
                        e = buf.find(b"\xff\xd9", s + 2)
                        if e < 0:
                            if s:
                                del buf[:s]
                            if len(buf) > 8 * 1024 * 1024:
                                buf.clear()
                            break
                        self._publish(bytes(buf[s:e + 2]))
                        del buf[:e + 2]
                        got_any = True
                        last_frame = now
                if proc.poll() is not None and not r:
                    break
                if not got_any and now - started > CAM_FIRST_FRAME_S:
                    self.state = "fehler"
                    self.message = "kein Bild nach %d s - Kamera antwortet nicht" % CAM_FIRST_FRAME_S
                    break
                if got_any and now - last_frame > CAM_STALL_S:
                    self.state, self.message = "verbinde", "Bild steht seit %d s - verbinde neu" % CAM_STALL_S
                    break
                if not self.wanted():
                    break
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            self.proc = None
        if self.stop_evt.is_set() or (not self.wanted() and got_any):
            return True
        err = "\n".join(err_lines)
        if err_lines:
            hint = explain_ffmpeg_error(err)
            self.state = "fehler"
            self.message = hint or err_lines[-1][:160]
            self.detail = err[-1200:]
            log(self.tag, "ffmpeg: %s" % (err_lines[-1][:200]))
        elif proc.returncode not in (0, None) and self.state != "fehler":
            self.state, self.message = "fehler", "ffmpeg beendet (Code %s)" % proc.returncode
        if self.state == "laeuft":
            self.state, self.message = "verbinde", "Stream unterbrochen - verbinde neu"
        return got_any

    def _run_jpeg(self):
        url = self.cfg["kamera_url"].strip()
        interval = 1.0 / max(1, self.cfg["bilder_pro_sekunde"])
        if self.state != "laeuft":
            self.state, self.message = "verbinde", "lade Standbild ..."
        fails = 0
        got = False
        while not self.stop_evt.is_set() and self.wanted():
            t0 = time.time()
            try:
                self._publish(fetch_jpeg(url, self.cfg["kamera_benutzer"], self.cfg["kamera_passwort"], 8))
                got = True
                fails = 0
            except Exception as e:  # noqa
                fails += 1
                if fails >= 3:
                    self.state, self.message = "fehler", http_error_text(e)
                    self.detail = str(e)
                    return got
            self.stop_evt.wait(max(0.05, interval - (time.time() - t0)))
        return True

    def stop(self):
        self.stop_evt.set()
        p = self.proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass


CAMERAS = {}       # 1 = primär, 2 = sekundär


def cam_by_query(q):
    try:
        n = int(q.get("cam", "1"))
    except ValueError:
        n = 1
    return CAMERAS.get(n) or CAMERAS[1]


# ═══════════════════════════════════════════════════════════════════════════
#   Klingel-Bilder: beim Klingeln je ein Bild beider Kameras, die letzten N bleiben
# ═══════════════════════════════════════════════════════════════════════════

SNAP_DIR = os.environ.get("KLINGEL_BILDER") or os.path.join(os.path.dirname(os.path.abspath(CONFIG_PATH)),
                                                            "klingelbilder")
SNAP_INDEX = os.path.join(SNAP_DIR, "index.json")
SNAP_LOCK = threading.Lock()
SNAPS = []              # neuestes zuerst: {"id","t","site","title","reason","cams":{"1":{...},"2":{...}}}
SNAP_REV = [0]          # ändert sich bei jeder Änderung -> Einrichtungsseite lädt neu
SNAP_LAST = {}          # site -> Zeitpunkt der letzten Aufnahme (Entprellen)
SNAP_DEBOUNCE_S = 10.0  # mehrfaches Klingeln am selben Dashboard innerhalb dieser Zeit = ein Ereignis
SNAP_FRESH_S = 2.0      # so alt darf ein vorhandenes Livebild sein
SNAP_WAIT_S = 25.0      # so lange auf ein Bild warten, wenn die Kamera erst starten muss


def snaps_load():
    try:
        with open(SNAP_INDEX, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        items = [e for e in data.get("items", []) if isinstance(e, dict) and e.get("id")]
    except (OSError, ValueError):
        items = []
    for e in items:                       # Aufnahmen, die ein Neustart unterbrochen hat
        for c in e.get("cams", {}).values():
            if c.get("state") == "warte":
                c.update({"state": "fehler", "err": "Aufnahme durch Neustart unterbrochen"})
    with SNAP_LOCK:
        SNAPS[:] = items
        SNAP_REV[0] += 1
    snaps_prune()
    if items:
        log("BILDER", "%d Klingel-Ereignisse mit Bildern geladen" % len(items))


def snaps_save_locked():
    os.makedirs(SNAP_DIR, exist_ok=True)
    tmp = SNAP_INDEX + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"items": SNAPS}, fh, ensure_ascii=False)
    os.replace(tmp, SNAP_INDEX)


def snaps_prune():
    """Nur die letzten N Ereignisse behalten, verwaiste Bilddateien löschen."""
    keep_n = max(1, int(CFG["klingelbilder.anzahl"]))
    with SNAP_LOCK:
        changed = len(SNAPS) > keep_n
        del SNAPS[keep_n:]
        keep = set()
        for e in SNAPS:
            for n in e.get("cams", {}):
                keep.add("%s_%s.jpg" % (e["id"], n))
        if changed:
            try:
                snaps_save_locked()
            except OSError as ex:
                log("BILDER", "Index nicht gespeichert: %s" % ex)
            SNAP_REV[0] += 1
    try:
        names = os.listdir(SNAP_DIR)
    except OSError:
        return
    for name in names:
        if name.endswith(".jpg") and name not in keep:
            try:
                os.remove(os.path.join(SNAP_DIR, name))
            except OSError:
                pass


def snap_grab(cam):
    """Aktuelles Bild einer Kamera; startet sie bei Bedarf. -> (jpeg|None, fehlertext)"""
    t0 = time.time()
    if cam.frame is not None and t0 - cam.frame_time < SNAP_FRESH_S:
        return cam.frame, ""
    last = cam.frame_id
    while time.time() - t0 < SNAP_WAIT_S:
        cam.demand()                      # Kamera starten bzw. am Laufen halten
        frame, fid_ = cam.wait_frame(last, 1.0)
        if frame is not None:
            if cam.frame_time >= t0 - 0.5:
                return frame, ""
            last = fid_
    return None, cam.message or "kein Bild innerhalb von %d s" % SNAP_WAIT_S


def capture_ring(site, title, reason):
    if not CFG["klingelbilder.aktiv"] or not CAMERAS:
        return
    now = time.time()
    with SNAP_LOCK:
        if now - SNAP_LAST.get(site, 0) < SNAP_DEBOUNCE_S:
            return
        SNAP_LAST[site] = now
        sid = "%d" % int(now * 1000)
        while any(e["id"] == sid for e in SNAPS):
            sid = str(int(sid) + 1)
        cams = [(n, c) for n, c in sorted(CAMERAS.items())
                if c.cfg["kamera_typ"] != "aus" and c.cfg["kamera_url"].strip()]
        entry = {"id": sid, "t": round(now, 1), "site": site, "title": title, "reason": reason,
                 "cams": dict((str(n), {"state": "warte"}) for n, _ in cams)}
        SNAPS.insert(0, entry)
        SNAP_REV[0] += 1
    if not cams:
        log("BILDER", "keine Kamera eingerichtet – nur Zeitpunkt gespeichert")

    def one(n, cam):
        jpg, err = snap_grab(cam)
        res = {"state": "fehler", "err": err}
        if jpg:
            try:
                os.makedirs(SNAP_DIR, exist_ok=True)
                path = os.path.join(SNAP_DIR, "%s_%d.jpg" % (sid, n))
                with open(path + ".tmp", "wb") as fh:
                    fh.write(jpg)
                os.replace(path + ".tmp", path)
                w, h = jpeg_size(jpg)
                res = {"state": "ok", "w": w, "h": h, "dt": round(cam.frame_time - now, 1)}
            except OSError as ex:
                res = {"state": "fehler", "err": "Speichern fehlgeschlagen: %s" % ex}
        with SNAP_LOCK:
            entry["cams"][str(n)] = res
            SNAP_REV[0] += 1

    ths = [threading.Thread(target=one, args=(n, c), daemon=True) for n, c in cams]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    with SNAP_LOCK:
        try:
            snaps_save_locked()
        except OSError as ex:
            log("BILDER", "Index nicht gespeichert: %s" % ex)
        res = entry["cams"]
    snaps_prune()
    ok = [n for n in sorted(res) if res[n]["state"] == "ok"]
    bad = ["Kamera %s: %s" % (n, res[n].get("err", "")) for n in sorted(res) if res[n]["state"] != "ok"]
    if ok:
        event("klingel", "%s: Bild%s von Kamera %s gespeichert" % (title, "er" if len(ok) > 1 else "",
                                                                   " und ".join(ok)), "ok")
    for b in bad:
        event("klingel", "%s: kein Klingel-Bild – %s" % (title, b), "err")
    log("BILDER", "Ereignis %s (%s): ok=%s %s" % (sid, title, ",".join(ok) or "-", "; ".join(bad)))


def snaps_public():
    with SNAP_LOCK:
        return {"rev": SNAP_REV[0], "aktiv": bool(CFG["klingelbilder.aktiv"]),
                "max": int(CFG["klingelbilder.anzahl"]), "items": json.loads(json.dumps(SNAPS))}


STRIP_N = 20            # so viele Bilder zeigt der Streifen unten im Dashboard


def snaps_strip():
    """Für den Bildstreifen der Dashboards: nur die primäre Kamera, die letzten 20."""
    with SNAP_LOCK:
        out = []
        for e in SNAPS[:STRIP_N]:
            c = e.get("cams", {}).get("1")
            if c is None:
                continue                         # Ereignis ohne primäre Kamera
            out.append({"id": e["id"], "t": e["t"], "site": e["site"], "title": e["title"],
                        "state": c.get("state"), "err": c.get("err", "")})
        return {"rev": SNAP_REV[0], "items": out}


def snaps_delete(sid=None):
    with SNAP_LOCK:
        if sid:
            SNAPS[:] = [e for e in SNAPS if e["id"] != sid]
        else:
            del SNAPS[:]
            SNAP_LAST.clear()
        try:
            snaps_save_locked()
        except OSError as ex:
            log("BILDER", "Index nicht gespeichert: %s" % ex)
        SNAP_REV[0] += 1
    snaps_prune()


# ═══════════════════════════════════════════════════════════════════════════
#   Außentemperatur (Open-Meteo)
# ═══════════════════════════════════════════════════════════════════════════

WEATHER_API = os.environ.get("KLINGEL_WETTER_API", "https://api.open-meteo.com/v1/forecast")
GEOCODE_API = os.environ.get("KLINGEL_GEO_API", "https://geocoding-api.open-meteo.com/v1/search")
WEATHER_LOCK = threading.Lock()
WEATHER = {"ok": False, "msg": "noch nicht abgerufen", "temp": None}

# WMO-Wettercodes -> (Text, Symbol-Kennung)
WMO = {
    0: ("klar", "sonne"), 1: ("überwiegend klar", "sonne"), 2: ("teils bewölkt", "wolke-sonne"),
    3: ("bedeckt", "wolke"), 45: ("Nebel", "nebel"), 48: ("Reifnebel", "nebel"),
    51: ("leichter Niesel", "regen"), 53: ("Niesel", "regen"), 55: ("starker Niesel", "regen"),
    56: ("gefrierender Niesel", "regen"), 57: ("gefrierender Niesel", "regen"),
    61: ("leichter Regen", "regen"), 63: ("Regen", "regen"), 65: ("starker Regen", "regen"),
    66: ("gefrierender Regen", "regen"), 67: ("gefrierender Regen", "regen"),
    71: ("leichter Schnee", "schnee"), 73: ("Schnee", "schnee"), 75: ("starker Schnee", "schnee"),
    77: ("Schneegriesel", "schnee"), 80: ("Regenschauer", "regen"), 81: ("Regenschauer", "regen"),
    82: ("heftige Schauer", "regen"), 85: ("Schneeschauer", "schnee"), 86: ("Schneeschauer", "schnee"),
    95: ("Gewitter", "gewitter"), 96: ("Gewitter mit Hagel", "gewitter"), 99: ("Gewitter mit Hagel", "gewitter"),
}


def http_get_json(url, timeout=15):
    """JSON aus dem Internet holen. Reihenfolge: Python (HTTPS) -> curl -> wget -> HTTP.
    Auf OpenWrt fehlt manchmal das SSL-Modul von Python oder das Zertifikatspaket."""
    errors = []
    hdr = {"User-Agent": "KlingelDashboard/" + APP_VERSION, "Accept": "application/json"}
    try:
        req = urllib.request.Request(url, headers=hdr)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read(2 * 1024 * 1024).decode("utf-8"))
    except Exception as e:  # noqa
        errors.append("python: %s" % (getattr(e, "reason", None) or e))
    for tool, args in (("curl", ["-fsS", "--max-time", str(timeout), "-H", "Accept: application/json"]),
                       ("wget", ["-q", "-T", str(timeout), "-O", "-"])):
        exe = shutil.which(tool)
        if not exe:
            continue
        try:
            r = subprocess.run([exe] + args + [url], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=timeout + 5)
            if r.returncode == 0 and r.stdout:
                return json.loads(r.stdout.decode("utf-8"))
            errors.append("%s: %s" % (tool, r.stderr.decode("utf-8", "replace").strip()[:120] or r.returncode))
        except Exception as e:  # noqa
            errors.append("%s: %s" % (tool, e))
    if url.startswith("https://"):
        try:
            req = urllib.request.Request("http://" + url[8:], headers=hdr)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read(2 * 1024 * 1024).decode("utf-8"))
        except Exception as e:  # noqa
            errors.append("http: %s" % (getattr(e, "reason", None) or e))
    raise OSError("; ".join(errors) or "kein Abruf möglich")


def resolve_location(ort, breite, laenge):
    """-> (lat, lon, anzeigename)"""
    if breite.strip() and laenge.strip():
        lat, lon = float(breite.replace(",", ".")), float(laenge.replace(",", "."))
        return lat, lon, ort.strip() or ("%.2f, %.2f" % (lat, lon))
    name = ort.strip()
    if not name:
        raise ValueError("kein Ort eingetragen")
    land = ""
    m = re.match(r"^(.*?)[,\s]+([A-Za-z]{2})$", name)
    if m and "," in name:
        name, land = m.group(1).strip(), m.group(2).upper()
    q = {"name": name, "count": 10, "language": "de", "format": "json"}
    d = http_get_json(GEOCODE_API + "?" + urllib.parse.urlencode(q))
    res = d.get("results") or []
    if land:
        res = [r for r in res if (r.get("country_code") or "").upper() == land] or res
    if not res:
        raise ValueError("Ort \"%s\" nicht gefunden" % ort.strip())
    r = res[0]
    label = r.get("name", name)
    if r.get("admin1") and r.get("admin1") != label:
        label += ", " + r["admin1"]
    return float(r["latitude"]), float(r["longitude"]), label


def fetch_weather(lat, lon):
    q = {"latitude": "%.4f" % lat, "longitude": "%.4f" % lon, "timezone": "auto",
         "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,is_day,wind_speed_10m",
         "daily": "temperature_2m_max,temperature_2m_min", "forecast_days": 1}
    d = http_get_json(WEATHER_API + "?" + urllib.parse.urlencode(q))
    c = d.get("current") or {}
    if c.get("temperature_2m") is None:
        raise ValueError("Antwort ohne Temperatur")
    code = int(c.get("weather_code") or 0)
    txt, icon = WMO.get(code, ("", "wolke"))
    if icon == "sonne" and not c.get("is_day", 1):
        icon = "mond"
    if icon == "wolke-sonne" and not c.get("is_day", 1):
        icon = "wolke-mond"
    daily = d.get("daily") or {}

    def first(k):
        v = daily.get(k) or []
        return v[0] if v else None
    return {"temp": c.get("temperature_2m"), "gefuehlt": c.get("apparent_temperature"),
            "feuchte": c.get("relative_humidity_2m"), "wind": c.get("wind_speed_10m"),
            "code": code, "text": txt, "icon": icon, "max": first("temperature_2m_max"),
            "min": first("temperature_2m_min"), "zeit": c.get("time", "")}


def weather_public():
    with WEATHER_LOCK:
        w = dict(WEATHER)
    if not CFG["wetter.aktiv"]:
        return {"aktiv": False}
    w["aktiv"] = True
    w["alter_min"] = int((time.time() - w["stand"]) / 60) if w.get("stand") else None
    # älter als 3 Intervalle -> als veraltet kennzeichnen
    w["veraltet"] = w.get("stand") is None or (time.time() - w["stand"]) > 3 * 60 * CFG["wetter.intervall_min"]
    return w


class WeatherThread(threading.Thread):
    def __init__(self):
        threading.Thread.__init__(self, daemon=True, name="wetter")
        self.loc = None
        self.loc_key = None

    def run(self):
        time.sleep(3)
        while True:
            wait = 60 * CFG["wetter.intervall_min"]
            if CFG["wetter.aktiv"]:
                try:
                    self.update()
                except Exception as e:  # noqa
                    msg = str(e)[:200]
                    with WEATHER_LOCK:
                        WEATHER["ok"] = False
                        WEATHER["msg"] = msg
                    log("WETTER", "Fehler: %s" % msg)
                    if WEATHER.get("_err") != msg:
                        event("wetter", "Abruf fehlgeschlagen: %s" % msg, "err")
                    with WEATHER_LOCK:
                        WEATHER["_err"] = msg
                    wait = min(wait, 120)      # bei Fehler bald erneut
            time.sleep(wait)

    def update(self):
        key = (CFG["wetter.ort"], CFG["wetter.breite"], CFG["wetter.laenge"])
        if self.loc is None or self.loc_key != key:
            self.loc = resolve_location(*key)
            self.loc_key = key
            log("WETTER", "Ort: %s (%.4f, %.4f)" % (self.loc[2], self.loc[0], self.loc[1]))
        lat, lon, name = self.loc
        w = fetch_weather(lat, lon)
        with WEATHER_LOCK:
            first = WEATHER.get("stand") is None
            WEATHER.clear()
            WEATHER.update(w)
            WEATHER.update({"ok": True, "msg": "", "ort": name, "stand": time.time()})
        if first:
            log("WETTER", "%s: %.1f °C, %s" % (name, w["temp"], w["text"]))
            event("wetter", "%s: %.1f °C, %s" % (name, w["temp"], w["text"]), "ok")


# ═══════════════════════════════════════════════════════════════════════════
#   Netzwerk-Infos, Firewall
# ═══════════════════════════════════════════════════════════════════════════

def local_ips():
    ips = []
    try:
        out = subprocess.run(["ip", "-o", "-4", "addr", "show"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=5).stdout.decode()
        for line in out.splitlines():
            m = re.search(r"^\d+:\s+(\S+)\s+inet\s+([\d.]+)/", line)
            if m and not m.group(2).startswith("127."):
                ips.append({"dev": m.group(1), "ip": m.group(2)})
    except Exception:  # noqa
        pass
    if not ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("192.0.2.1", 9))
            ips.append({"dev": "?", "ip": s.getsockname()[0]})
            s.close()
        except OSError:
            pass
    return ips


def all_ports():
    return [CFG["dashboard%d.port" % n] for n in range(1, NUM_SITES + 1)] + [CFG["allgemein.einrichtung_port"]]


def sync_firewall():
    """Legt in OpenWrt eine Firewall-Regel für die Ports an (Zugriff auch über WAN)."""
    uci = shutil.which("uci")
    if not uci or not os.path.exists("/etc/config/firewall"):
        return
    name = "klingel_dashboard"

    def run(*a):
        return subprocess.run([uci] + list(a), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=10).stdout.decode().strip()
    try:
        if not CFG["allgemein.firewall_freigeben"]:
            if run("-q", "get", "firewall.%s" % name):
                run("delete", "firewall.%s" % name)
                run("commit", "firewall")
                subprocess.run(["/etc/init.d/firewall", "reload"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=60)
                log("FW", "Firewall-Regel entfernt")
            return
        want = " ".join(str(p) for p in all_ports())
        if run("-q", "get", "firewall.%s" % name) == "rule" and \
                run("-q", "get", "firewall.%s.dest_port" % name) == want:
            return
        run("set", "firewall.%s=rule" % name)
        run("set", "firewall.%s.name=Klingel-Dashboard" % name)
        run("set", "firewall.%s.src=wan" % name)
        run("set", "firewall.%s.proto=tcp" % name)
        run("set", "firewall.%s.dest_port=%s" % (name, want))
        run("set", "firewall.%s.target=ACCEPT" % name)
        run("commit", "firewall")
        subprocess.run(["/etc/init.d/firewall", "reload"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=60)
        log("FW", "Firewall-Regel gesetzt: TCP %s (WAN)" % want)
    except Exception as e:  # noqa
        log("FW", "Firewall konnte nicht angepasst werden: %s" % e)


# ═══════════════════════════════════════════════════════════════════════════
#   HTTP
# ═══════════════════════════════════════════════════════════════════════════

MQTT = None
SERVERS = []
RESTART_LOCK = threading.Lock()
RESTART_PENDING = [False]
TEMPLATES = {}


def template(name):
    p = os.path.join(WEB_DIR, name)
    with open(p, "r", encoding="utf-8") as fh:
        return fh.read()


def site_client_config(n):
    sc, cc = site_cfg(n), cam_cfg()
    return {
        "site": n, "title": sc["titel"] or ("Dashboard %d" % n), "version": APP_VERSION,
        "repeat_ms": CFG["oeffner.wiederholung_ms"],
        "cam": cc["kamera_typ"] != "aus" and bool(cc["kamera_url"].strip()),
        "bildmodus": cc["bildmodus"], "fps": cc["bilder_pro_sekunde"],
        "cam2": cam_cfg("kamera2")["kamera_typ"] != "aus" and bool(cam_cfg("kamera2")["kamera_url"].strip()),
        "cam2_bildmodus": cam_cfg("kamera2")["bildmodus"], "cam2_fps": cam_cfg("kamera2")["bilder_pro_sekunde"],
        "bewegung": bool(CFG["bewegung.aktiv"]) and cc["kamera_typ"] == "rtsp",
        "strip": bool(CFG["klingelbilder.aktiv"]) and cc["kamera_typ"] != "aus" and bool(cc["kamera_url"].strip()),
        "bells": [{"id": b["id"], "name": b["name"]} for b in site_bells(n)],
    }


def bells_state(n):
    now = time.time()
    out = {}
    with BELL_LOCK:
        for b in site_bells(n):
            k = (n, b["id"])
            out[str(b["id"])] = {"n": BELL_COUNT.get(k, 0), "a": BELL_UNTIL.get(k, 0) > now}
    return out


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, role, site=0):
        self.role = role
        self.site = site
        HTTPServer.__init__(self, addr, Handler)


class Handler(BaseHTTPRequestHandler):
    server_version = "KlingelDashboard/" + APP_VERSION
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):
        pass

    # -- Antworten ----------------------------------------------------------
    def _send(self, code, body, ctype="text/plain; charset=utf-8", extra=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _ranged(self, data, ctype):
        """Datei mit Range-Unterstuetzung (Safari auf iPad verlangt das fuer Audio)."""
        n = len(data)
        # Safaris Media-Player erwartet HTTP/1.1 fuer Teilantworten
        self.protocol_version = "HTTP/1.1"
        self.close_connection = True
        rng = self.headers.get("Range", "")
        m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                a = int(m.group(1))
                b = int(m.group(2)) if m.group(2) else n - 1
            else:
                a, b = max(0, n - int(m.group(2))), n - 1
            b = min(b, n - 1)
            if a > b:
                self.send_response(416)
                self.send_header("Connection", "close")
                self.send_header("Content-Range", "bytes */%d" % n)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            part = data[a:b + 1]
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (a, b, n))
        else:
            part = data
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Connection", "close")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(len(part)))
        self.send_header("Cache-Control", "max-age=3600")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(part)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _body_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 200000:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            return {}

    def _query(self):
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))

    def _route(self):
        return urllib.parse.urlsplit(self.path).path

    # -- Kamera -------------------------------------------------------------
    def _snapshot(self, cam):
        cam.demand()
        frame = cam.frame
        if frame is None or time.time() - cam.frame_time > 15:
            frame, _ = cam.wait_frame(cam.frame_id if frame is not None else 0, 8)
        if frame is None:
            return self._send(503, "Kein Kamerabild: %s" % (cam.message or cam.state))
        cam.client_frame(self._query().get("cid", ""))
        self._send(200, frame, "image/jpeg")

    def _mjpeg(self, cam):
        cid = self._query().get("cid", "")
        cam.demand()
        self.send_response(200)
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=klingelbild")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        last = 0
        idle = 0.0
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            while not RESTART_PENDING[0]:
                frame, fid_ = cam.wait_frame(last, 2.0)
                cam.demand()
                if frame is None:
                    idle += 2.0
                    if idle > 120:
                        break
                    continue
                idle = 0.0
                last = fid_
                self.wfile.write(b"--klingelbild\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                 + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")
                self.wfile.flush()
                cam.client_frame(cid)
        except (BrokenPipeError, ConnectionResetError, socket.timeout, OSError):
            pass

    # -- Auth ---------------------------------------------------------------
    def _auth_ok(self):
        pw = CFG["allgemein.admin_passwort"]
        if not pw:
            return True
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                dec = base64.b64decode(h[6:]).decode("utf-8", "replace")
                if dec.split(":", 1)[-1] == pw:
                    return True
            except ValueError:
                pass
        self._send(401, "Anmeldung erforderlich", extra={
            "WWW-Authenticate": 'Basic realm="Klingel Einrichtung", charset="UTF-8"'})
        return False

    # -- Routing ------------------------------------------------------------
    def do_HEAD(self):
        self.do_GET()

    def _app_icon(self):
        """App-Symbole und Web-App-Manifest (Home-Bildschirm). Ohne Anmeldung, da iOS beim
        Abholen des Symbols keine Zugangsdaten mitsendet. True = beantwortet."""
        p = self._route()
        name = "dashboard%d" % self.server.site if self.server.role == "site" else "setup"
        files = {"/apple-touch-icon.png": "apple-touch-icon", "/apple-touch-icon-precomposed.png": "apple-touch-icon",
                 "/icon-192.png": "icon-192", "/icon-512.png": "icon-512",
                 "/favicon.png": "favicon", "/favicon.ico": "favicon"}
        if p in files:
            path = os.path.join(WEB_DIR, "icons", "%s-%s.png" % (name, files[p]))
            try:
                with open(path, "rb") as fh:
                    data = fh.read()
            except OSError:
                self._send(204, b"")
                return True
            self._send(200, data, "image/png", extra={"Cache-Control": "public, max-age=86400"})
            return True
        if p == "/manifest.webmanifest":
            if self.server.role == "site":
                title = site_title(self.server.site)
                full = "Klingel – %s" % title
            else:
                title, full = "Einrichtung", "Klingel – Einrichtung"
            man = {"name": full, "short_name": title[:12], "start_url": "/", "scope": "/",
                   "display": "standalone", "orientation": "any",
                   "background_color": "#0a0c0f", "theme_color": "#0a0c0f",
                   "icons": [{"src": "/icon-192.png?v=" + APP_VERSION, "sizes": "192x192", "type": "image/png"},
                             {"src": "/icon-512.png?v=" + APP_VERSION, "sizes": "512x512", "type": "image/png"},
                             {"src": "/apple-touch-icon.png?v=" + APP_VERSION, "sizes": "180x180", "type": "image/png"}]}
            self._send(200, json.dumps(man, ensure_ascii=False), "application/manifest+json; charset=utf-8")
            return True
        return False

    def do_GET(self):
        try:
            if self._app_icon():
                return
            if self.server.role == "site":
                self._site_get(self.server.site)
            else:
                if self._auth_ok():
                    self._setup_get()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        try:
            if self.server.role == "site":
                self._site_post(self.server.site)
            else:
                if self._auth_ok():
                    self._setup_post()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _site_get(self, n):
        p = self._route()
        cam = cam_by_query(self._query())
        if p in ("/", "/index.html"):
            cfg = site_client_config(n)
            html = template("dashboard.html")
            html = html.replace("{{TITLE}}", _html_escape(cfg["title"]))
            html = html.replace("{{VERSION}}", APP_VERSION)
            html = html.replace("{{CONFIG_JSON}}", json.dumps(cfg, ensure_ascii=True).replace("</", "<\\/"))
            return self._send(200, html, "text/html; charset=utf-8")
        if p == "/stream.mjpg":
            return self._mjpeg(cam)
        if p == "/klingel.wav":
            return self._ranged(DOORBELL_WAV, "audio/wav")
        if p in ("/klingel.m4a", "/klingel.mp3"):
            ext = p[-3:]
            if ext not in DOORBELL_ENC:
                return self._send(404, "nicht vorhanden")
            return self._ranged(DOORBELL_ENC[ext], "audio/mp4" if ext == "m4a" else "audio/mpeg")
        if p == "/snapshot.jpg":
            return self._snapshot(cam)
        if p == "/api/klingelbilder":
            return self._json(snaps_strip())
        m = re.match(r"^/klingelbilder/(\d+)_1\.jpg$", p)      # nur primäre Kamera
        if m:
            try:
                with open(os.path.join(SNAP_DIR, "%s_1.jpg" % m.group(1)), "rb") as fh:
                    data = fh.read()
            except OSError:
                return self._send(404, "Bild nicht vorhanden")
            return self._send(200, data, "image/jpeg", extra={"Cache-Control": "private, max-age=31536000"})
        if p == "/api/config":
            return self._json(site_client_config(n))
        if p == "/api/poll":
            q = self._query()
            st = cam.status()
            st["client_frames"] = cam.client_frames(q.get("cid", ""))
            if q.get("view") == "1":
                cam.demand()
            return self._json({"mqtt": bool(MQTT and MQTT.connected), "bells": bells_state(n), "cam": st,
                               "wetter": weather_public(), "boot": BOOT_ID, "kb": SNAP_REV[0], "t": round(time.time(), 2)})
        if p in ("/api/press", "/api/release", "/mqtt/press", "/mqtt/release"):
            return self._site_post(n)
        self._send(404, "Nicht gefunden")

    def _site_post(self, n):
        p = self._route()
        if p == "/api/log":
            ln = min(int(self.headers.get("Content-Length") or 0), 2000)
            txt = self.rfile.read(ln).decode("utf-8", "replace").replace("\n", " ") if ln > 0 else ""
            log("IPAD%d" % n, "%s: %s" % (self.client_address[0], txt[:400]))
            short = txt.split(" | Mozilla")[0]
            if not short.startswith("AUDIO Diagnose"):
                cat = "kamera" if short.startswith("CAM ") else "audio"
                body = short.split(" ", 1)[1] if " " in short else short
                lvl = "err" if ("KEIN TON" in short or "abgelehnt" in short or "gesperrt" in short
                                or "Fehler" in short) else ("ok" if ("läuft" in short or "freigegeben" in short
                                                                    or "aktiv" in short) else "info")
                event(cat, "Dashboard %d (%s): %s" % (n, self.client_address[0], body), lvl)
            return self._json({"ok": True})
        if p in ("/api/press", "/mqtt/press"):
            ok = MQTT.publish(CFG["oeffner.topic_druecken"], CFG["oeffner.payload_druecken"])
            now = time.time()
            st = OPENER.setdefault(n, {"start": 0.0, "last": 0.0})
            if now - st["last"] > 3:            # Wiederholungen beim Halten nicht einzeln aufzählen
                st["start"] = now
                event("oeffner", "%s: Öffner gedrückt (%s)%s" % (site_title(n), self.client_address[0],
                                                                "" if ok else " – NICHT gesendet, MQTT getrennt"),
                      "warn" if ok else "err")
            st["last"] = now
            return self._json({"ok": ok, "mqtt": MQTT.connected})
        if p in ("/api/release", "/mqtt/release"):
            ok = True
            if CFG["oeffner.topic_loslassen"]:
                ok = MQTT.publish(CFG["oeffner.topic_loslassen"], CFG["oeffner.payload_loslassen"])
            st = OPENER.get(n)
            if st and st["start"]:
                event("oeffner", "%s: Öffner losgelassen nach %s s" % (site_title(n), ("%.1f" % (time.time() - st["start"])).replace(".", ",")))
                st["start"] = 0.0
                st["last"] = 0.0
            return self._json({"ok": ok, "mqtt": MQTT.connected})
        self._send(404, "Nicht gefunden")

    def _setup_get(self):
        p = self._route()
        if p in ("/", "/index.html"):
            html = template("setup.html").replace("{{VERSION}}", APP_VERSION)
            return self._send(200, html, "text/html; charset=utf-8")
        if p == "/api/schema":
            return self._json({"fields": SCHEMA, "sections": SECTION_TITLES, "num_sites": NUM_SITES,
                               "num_bells": NUM_BELLS})
        if p == "/api/settings":
            out = {}
            for f in SCHEMA:
                v = CFG[fid(f)]
                if f["type"] == "pass":
                    out[fid(f)] = ""
                    out[fid(f) + "__set"] = bool(v)
                else:
                    out[fid(f)] = v
            return self._json(out)
        if p == "/api/events":
            try:
                since = int(self._query().get("since", "0"))
            except ValueError:
                since = 0
            ev, first, counts = events_since(since)
            return self._json({"events": ev, "first": first, "counts": counts, "cats": EVENT_CATS,
                               "start": round(START_TIME, 1), "boot": BOOT_ID, "now": round(time.time(), 1)})
        if p == "/api/status":
            return self._json(system_status())
        if p == "/api/klingelbilder":
            return self._json(snaps_public())
        m = re.match(r"^/klingelbilder/(\d+)_(\d)\.jpg$", p)
        if m:
            try:
                with open(os.path.join(SNAP_DIR, "%s_%s.jpg" % (m.group(1), m.group(2))), "rb") as fh:
                    data = fh.read()
            except OSError:
                return self._send(404, "Bild nicht vorhanden")
            return self._send(200, data, "image/jpeg", extra={"Cache-Control": "private, max-age=31536000"})
        m = re.match(r"^/cam(?:/(\d+))?/(stream\.mjpg|snapshot\.jpg)$", p)
        if m:
            cam = CAMERAS.get(int(m.group(1) or 1)) or CAMERAS[1]
            return self._mjpeg(cam) if m.group(2) == "stream.mjpg" else self._snapshot(cam)
        self._send(404, "Nicht gefunden")

    def _setup_post(self):
        p = self._route()
        data = self._body_json()
        if p == "/api/settings":
            new, err = validate_settings(data)
            if err:
                return self._json({"ok": False, "error": err}, 400)
            try:
                save_config(new)
            except OSError as e:
                return self._json({"ok": False, "error": "Speichern fehlgeschlagen: %s" % e}, 500)
            log("CFG", "Einstellungen gespeichert - Neustart")
            event("system", "Einstellungen gespeichert – Dienst startet neu (Protokoll beginnt neu)", "warn")
            self._json({"ok": True, "restart": True})
            schedule_restart()
            return
        if p == "/api/test_cam":
            vals = data.get("values") or {}
            sec = "kamera2" if str(data.get("cam", "1")) == "2" else "kamera"
            cam = {}
            for f in SCHEMA:
                if f["sec"] != sec:
                    continue
                k = fid(f)
                v = vals.get(k, CFG[k])
                if f["type"] == "pass" and v == "" and not vals.get(k + "__clear"):
                    v = CFG[k]
                try:
                    cam[f["key"]] = coerce(f, v)
                except ValueError as e:
                    return self._json({"ok": False, "error": str(e), "log": ""})
            jpg, msg, logtxt = grab_single_frame(cam)
            if jpg:
                w, h = jpeg_size(jpg)
                return self._json({"ok": True, "image": base64.b64encode(jpg).decode(), "w": w, "h": h,
                                   "log": logtxt})
            return self._json({"ok": False, "error": msg, "log": logtxt})
        if p == "/api/test_wetter":
            v = data.get("values") or {}
            try:
                lat, lon, name = resolve_location(str(v.get("wetter.ort", "")), str(v.get("wetter.breite", "")),
                                                  str(v.get("wetter.laenge", "")))
                w = fetch_weather(lat, lon)
                return self._json({"ok": True, "ort": name, "lat": round(lat, 4), "lon": round(lon, 4),
                                   "temp": w["temp"], "text": w["text"]})
            except Exception as e:  # noqa
                return self._json({"ok": False, "error": str(e)[:300]})
        if p == "/api/test_bell":
            n, b = int(data.get("site") or 0), int(data.get("bell") or 0)
            if 1 <= n <= NUM_SITES and 1 <= b <= NUM_BELLS:
                ring(n, b, "Test")
                return self._json({"ok": True})
            return self._json({"ok": False}, 400)
        if p == "/api/klingelbilder/loeschen":
            sid = str(data.get("id") or "")
            if sid and not sid.isdigit():
                return self._json({"ok": False}, 400)
            snaps_delete(sid or None)
            event("klingel", "Klingel-Bilder gelöscht (%s)" % ("ein Ereignis" if sid else "alle"))
            return self._json({"ok": True})
        if p == "/api/restart":
            self._json({"ok": True})
            schedule_restart()
            return
        self._send(404, "Nicht gefunden")


def make_doorbell_wav():
    """Klingelton als WAV (22,05 kHz, 16 Bit, mono): 0,4 s Stille + Ding-Dong x2.
    Die Stille am Anfang erlaubt das unhoerbare Freischalten auf dem iPad."""
    import io
    import wave
    sr = 22050
    lead = 0.4
    notes = [(1047, 0.00, 0.80), (784, 0.45, 0.75), (1047, 2.20, 0.70), (784, 2.65, 0.70)]
    total = int(sr * (lead + 4.8))
    buf = [0.0] * total
    for freq, start, vol in notes:
        s0 = int(sr * (lead + start))
        for i in range(int(sr * 2.0)):
            j = s0 + i
            if j >= total:
                break
            t = i / float(sr)
            env = min(1.0, t / 0.01) * math.exp(-t * 3.8)
            buf[j] += vol * env * (math.sin(2 * math.pi * freq * t) + 0.18 * math.sin(2 * math.pi * freq * 2.76 * t))
    peak = max(abs(v) for v in buf) or 1.0
    scale = 0.9 * 32767 / peak
    frames = struct.pack("<%dh" % total, *[int(v * scale) for v in buf])
    out = io.BytesIO()
    w = wave.open(out, "wb")
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(sr)
    w.writeframes(frames)
    w.close()
    return out.getvalue()


DOORBELL_WAV = None
DOORBELL_ENC = {}      # "m4a"/"mp3" -> bytes (mit ffmpeg aus der WAV erzeugt)


def encode_doorbell():
    """AAC (m4a) und MP3 erzeugen – iPads im Blockierungsmodus spielen kein WAV."""
    ff = FFMPEG.get("path")
    if not ff or not DOORBELL_WAV:
        log("TON", "ffmpeg fehlt - nur WAV-Klingelton verfügbar")
        return
    import tempfile
    jobs = [("m4a", ["-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", "-f", "ipod"]),
            ("mp3", ["-c:a", "libmp3lame", "-b:a", "128k", "-f", "mp3"])]
    for ext, opts in jobs:
        try:
            fd, tmp = tempfile.mkstemp(suffix="." + ext)
            os.close(fd)
            r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "wav", "-i", "pipe:0"]
                               + opts + [tmp], input=DOORBELL_WAV, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=60)
            with open(tmp, "rb") as fh:
                data = fh.read()
            os.remove(tmp)
            if r.returncode == 0 and len(data) > 1000:
                DOORBELL_ENC[ext] = data
            else:
                log("TON", "%s nicht erzeugt: %s" % (ext, r.stderr.decode("utf-8", "replace").strip()[-200:]))
        except Exception as e:  # noqa
            log("TON", "%s nicht erzeugt: %s" % (ext, e))
    log("TON", "Klingelton bereit: wav%s" % "".join(", " + k for k in DOORBELL_ENC))


def _html_escape(s):
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def port_free(port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def validate_settings(data):
    new = dict(CFG)
    errors = []
    for f in SCHEMA:
        k = fid(f)
        if k not in data:
            continue
        v = data[k]
        if f["type"] == "pass":
            if data.get(k + "__clear"):
                new[k] = ""
                continue
            if v in ("", None):
                continue
        try:
            new[k] = coerce(f, v)
        except ValueError as e:
            errors.append(str(e))
    ports = [new["dashboard%d.port" % n] for n in range(1, NUM_SITES + 1)] + [new["allgemein.einrichtung_port"]]
    if len(set(ports)) != len(ports):
        errors.append("Die Ports der Dashboards und der Einrichtungsseite müssen verschieden sein")
    reserved = {22: "SSH", 53: "DNS", 80: "GL.iNet-Oberfläche", 443: "GL.iNet-Oberfläche",
                1883: "MQTT-Broker", 67: "DHCP"}
    current = set(all_ports())
    for p in ports:
        if p in reserved:
            errors.append("Port %d ist belegt (%s)" % (p, reserved[p]))
        elif p not in current and not port_free(p):
            errors.append("Port %d wird schon von einem anderen Programm benutzt" % p)
    if not new["oeffner.topic_druecken"]:
        errors.append("Topic beim Drücken darf nicht leer sein")
    la, lo = new["wetter.breite"].strip(), new["wetter.laenge"].strip()
    if la or lo:
        try:
            fla, flo = float(la.replace(",", ".")), float(lo.replace(",", "."))
            if not (-90 <= fla <= 90 and -180 <= flo <= 180):
                raise ValueError
        except ValueError:
            errors.append("Außentemperatur: Breiten- und Längengrad als Zahl angeben (z. B. 53.55 / 9.99) oder beide leer lassen")
    if new["wetter.aktiv"] and not (la and lo) and not new["wetter.ort"].strip():
        errors.append("Außentemperatur: Ort oder Koordinaten eintragen (oder Anzeige ausschalten)")
    for sec, name in (("kamera", "Primäre Kamera"), ("kamera2", "Sekundäre Kamera")):
        u = new[sec + ".kamera_url"].strip().lower()
        if new[sec + ".kamera_typ"] == "jpeg" and u and not u.startswith(("http://", "https://")):
            errors.append("%s: Standbild-URL muss mit http:// beginnen" % name)
    return new, ("; ".join(errors) if errors else "")


class ActivityMonitor(threading.Thread):
    """Beobachtet die Kameras und schreibt Zustandswechsel ins Protokoll."""

    def __init__(self):
        threading.Thread.__init__(self, daemon=True, name="aktivitaet")
        self.cam_state = {}

    def run(self):
        while True:
            time.sleep(0.5)
            try:
                self.check()
            except Exception as e:  # noqa
                log("SYS", "Aktivitätsmonitor: %s" % e)

    def check(self):
        for n, cam in CAMERAS.items():
            st = cam.status()
            key = (st["state"], st["msg"] if st["state"] == "fehler" else "")
            if self.cam_state.get(n) != key:
                old = self.cam_state.get(n)
                self.cam_state[n] = key
                name = "Kamera %d" % n
                if st["state"] == "laeuft":
                    event("kamera", "%s: Bild läuft (%dx%d)" % (name, st["w"], st["h"]), "ok")
                elif st["state"] == "fehler":
                    event("kamera", "%s: %s" % (name, st["msg"] or "Fehler"), "err")
                elif st["state"] == "ruht" and old is not None and old[0] == "laeuft":
                    event("kamera", "%s: abgeschaltet (kein Dashboard zeigt sie an)" % name)
        # Bewegungen werden bewusst nicht protokolliert (nur rote Rahmen im Bild)

def system_status():
    return {
        "name": APP_NAME, "version": APP_VERSION, "uptime_s": int(time.time() - START_TIME),
        "mqtt": bool(MQTT and MQTT.connected), "mqtt_state": MQTT.state if MQTT else "-",
        "ffmpeg": FFMPEG, "ips": local_ips(), "ports": all_ports(),
        "cam": CAMERAS[1].status(),
        "cam2": CAMERAS[2].status(),
        "wetter": weather_public(),
        "titles": {str(n): CFG["dashboard%d.titel" % n] for n in range(1, NUM_SITES + 1)},
        "python": sys.version.split()[0], "config": CONFIG_PATH,
    }


# ═══════════════════════════════════════════════════════════════════════════
#   Start, Neustart, Ende
# ═══════════════════════════════════════════════════════════════════════════

def shutdown_children():
    if not CAMERAS:
        return
    for c in CAMERAS.values():
        c.stop()
    for c in CAMERAS.values():
        p = c.proc
        if p and p.poll() is None:
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.kill()


def schedule_restart():
    with RESTART_LOCK:
        if RESTART_PENDING[0]:
            return
        RESTART_PENDING[0] = True

    def do():
        time.sleep(0.8)
        log("SYS", "Neustart ...")
        if MQTT:
            MQTT.stop()
        shutdown_children()
        for s in SERVERS:
            try:
                s.server_close()
            except OSError:
                pass
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, "-u"] + sys.argv)
    threading.Thread(target=do, daemon=True).start()


LOCK_PATH = os.environ.get("KLINGEL_LOCK", "/var/run/klingel-dashboard.lock"
                           if os.path.isdir("/var/run") and os.access("/var/run", os.W_OK)
                           else os.path.join(BASE_DIR, "logs", "klingel-dashboard.lock"))
_LOCK_FH = []


def _other_instances():
    """PIDs anderer laufender klingel_server.py (auch alter Versionen ohne Sperrdatei)."""
    me = os.getpid()
    out = []
    try:
        pids = [int(d) for d in os.listdir("/proc") if d.isdigit()]
    except OSError:
        return out
    for pid in pids:
        if pid == me:
            continue
        try:
            with open("/proc/%d/cmdline" % pid, "rb") as fh:
                args = fh.read().split(b"\0")
        except OSError:
            continue
        if any(a.endswith(b"klingel_server.py") for a in args) and any(b"python" in a for a in args[:2]):
            out.append(pid)
    return out


def _wait_gone(pid, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not os.path.exists("/proc/%d" % pid):
            return True
        try:
            with open("/proc/%d/stat" % pid) as fh:
                if fh.read().split(")")[-1].split()[0] == "Z":   # Zombie = beendet
                    return True
        except OSError:
            return True
        time.sleep(0.2)
    return False


def ensure_single_instance():
    """Nur eine Instanz darf laufen: zwei Instanzen werfen sich gegenseitig beim
    MQTT-Broker raus (gleiche Client-ID) und die alte hält die Ports fest."""
    others = _other_instances()
    for pid in others:
        log("SYS", "beende weitere laufende Instanz (PID %d)" % pid)
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            continue
    for pid in others:
        if not _wait_gone(pid, 8):
            log("SYS", "Instanz PID %d reagiert nicht – wird hart beendet" % pid)
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            _wait_gone(pid, 3)
    try:
        import fcntl
        fh = open(LOCK_PATH, "a+")
        t0 = time.time()
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() - t0 > 15:
                    log("SYS", "FEHLER: Sperrdatei %s bleibt belegt – beende" % LOCK_PATH)
                    sys.exit(1)
                time.sleep(0.5)
        fh.seek(0)
        fh.truncate()
        fh.write(str(os.getpid()))
        fh.flush()
        _LOCK_FH.append(fh)
    except ImportError:
        pass


def on_signal(signum, frame):
    log("SYS", "Beende (Signal %d)" % signum)
    shutdown_children()
    os._exit(0)


def main():
    global MQTT, DOORBELL_WAV
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    log("SYS", "%s v%s startet (Python %s)" % (APP_NAME, APP_VERSION, sys.version.split()[0]))
    event("system", "%s v%s gestartet" % (APP_NAME, APP_VERSION), "ok")
    log("SYS", "Konfiguration: %s" % CONFIG_PATH)
    ensure_single_instance()

    # Ports zuerst belegen: klappt das nicht, gar nicht erst MQTT/Kamera starten
    plan = [(CFG["dashboard%d.port" % n], "site", n) for n in range(1, NUM_SITES + 1)]
    plan.append((CFG["allgemein.einrichtung_port"], "setup", 0))
    for port, role, n in plan:
        srv = None
        for attempt in range(15):
            try:
                srv = Server(("0.0.0.0", port), role, n)
                break
            except OSError as e:
                if attempt == 14:
                    log("HTTP", "FEHLER: Port %d nicht nutzbar (%s) – Programm beendet sich, "
                                "Autostart versucht es erneut" % (port, e))
                    for s_ in SERVERS:
                        s_.server_close()
                    sys.exit(1)
                time.sleep(1)
        SERVERS.append(srv)

    find_ffmpeg()
    DOORBELL_WAV = make_doorbell_wav()
    threading.Thread(target=encode_doorbell, daemon=True).start()

    WeatherThread().start()
    snaps_load()
    CAMERAS[1] = Camera(1, "kamera")
    CAMERAS[2] = Camera(2, "kamera2")
    for c in CAMERAS.values():
        c.start()

    MQTT = MQTTClient(on_mqtt_message)
    MQTT.start()
    ActivityMonitor().start()

    for srv in SERVERS:
        threading.Thread(target=srv.serve_forever, daemon=True,
                         name="http%d" % srv.server_address[1]).start()

    threading.Thread(target=sync_firewall, daemon=True).start()

    ips = [i["ip"] for i in local_ips()] or ["<IP>"]
    log("SYS", "=" * 58)
    for ip in ips:
        for n in range(1, NUM_SITES + 1):
            log("SYS", "Dashboard %d:  http://%s:%d   (%s)" % (n, ip, CFG["dashboard%d.port" % n],
                                                             CFG["dashboard%d.titel" % n]))
        log("SYS", "Einrichtung:  http://%s:%d" % (ip, CFG["allgemein.einrichtung_port"]))
    log("SYS", "=" * 58)

    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
