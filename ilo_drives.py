#!/usr/bin/env python3
"""
ilo_drives.py - Visual drive dashboard for HPE ProLiant Gen10 servers (iLO 5, Redfish API).

Pulls physical drives, logical drives and controllers from iLO and draws them on a front
panel that matches the server's chassis. The chassis is detected from iLO (model name plus
the drive boxes and bays the controller reports) and laid out following HPE's documented
drive box and bay numbering for that model. If a photo profile exists for the chassis
(photos/<chassis>.json), drives are overlaid on that photo; a drawn diagram is always
available as well.

Examples
  python3 ilo_drives.py --host 10.0.0.50 --user admin
        Writes drive_report.html and opens it in your browser.
  python3 ilo_drives.py --host 10.0.0.50 --user admin --serve 8080 --interval 60
        Live dashboard at http://localhost:8080.
  python3 ilo_drives.py --host 10.0.0.50 --user admin --check
        One-line status with Nagios-style exit code (0 OK, 1 warning, 2 critical, 3 error).
  python3 ilo_drives.py --demo
        Sample data, no iLO needed.

Password: --password, the ILO_PASSWORD environment variable, or an interactive prompt.
A read-only iLO account (Login privilege) is enough.   Requires: pip install requests
"""
import argparse
import base64
import getpass
import json
import math
import os
import re
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MIB = 1024 * 1024
HERE = os.path.dirname(os.path.abspath(__file__))


class ILOError(Exception):
    pass


# =========================================================================== clients
class _Base:
    def get(self, path):
        raise NotImplementedError

    def members(self, path):
        if not path:
            return []
        coll = self.get(path)
        out = []
        for m in (coll or {}).get("Members", []):
            item = m if len(m) > 1 else self.get(m["@odata.id"])
            if item:
                out.append(item)
        return out

    def link_ids(self, path):
        coll = self.get(path) if path else None
        return [m.get("@odata.id") for m in (coll or {}).get("Members", [])]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ILOClient(_Base):
    def __init__(self, host, user, password, verify=False, timeout=20):
        try:
            import requests
            import urllib3
        except ImportError:
            sys.exit("This script needs the 'requests' package:  pip install requests")
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        self.base = (host if host.startswith("http") else f"https://{host}").rstrip("/")
        self.s = requests.Session()
        self.s.verify = verify
        self.s.headers.update({"Accept": "application/json", "OData-Version": "4.0"})
        self.timeout, self.user, self.password = timeout, user, password
        self.session_uri = None

    def _url(self, path):
        return path if path.startswith("http") else self.base + path

    def __enter__(self):
        try:
            r = self.s.post(self._url("/redfish/v1/SessionService/Sessions/"),
                            json={"UserName": self.user, "Password": self.password},
                            timeout=self.timeout)
        except Exception as e:
            raise ILOError(f"Cannot reach iLO at {self.base}: {e}")
        if r.status_code in (401, 403):
            raise ILOError("iLO rejected the username or password.")
        token = r.headers.get("X-Auth-Token")
        if r.ok and token:
            self.s.headers["X-Auth-Token"] = token
            self.session_uri = r.headers.get("Location")
        else:
            self.s.auth = (self.user, self.password)
        return self

    def __exit__(self, *exc):
        if self.session_uri:  # free the iLO session slot
            try:
                self.s.delete(self._url(self.session_uri), timeout=self.timeout)
            except Exception:
                pass
        return False

    def get(self, path):
        try:
            r = self.s.get(self._url(path), timeout=self.timeout)
        except Exception as e:
            raise ILOError(f"Request to {path} failed: {e}")
        if r.status_code == 404:
            return None
        if r.status_code in (401, 403):
            raise ILOError(f"Not authorised to read {path}.")
        r.raise_for_status()
        return r.json()


# =========================================================================== helpers
LOC_RE = re.compile(r"(?P<port>\w+):(?P<box>\d+):(?P<bay>\d+)")
LOC_KV_RE = re.compile(r"Box[=\s]*(?P<box>\d+).*?Bay[=\s]*(?P<bay>\d+)", re.I)
ENC_RE = re.compile(r"(?P<port>\w+):(?P<box>\d+)$")


def parse_location(text):
    """'1I:2:3' or 'Port=1I:Box=2:Bay=3' -> (port, box, bay)."""
    text = text or ""
    m = LOC_RE.search(text)
    if m:
        return m["port"], int(m["box"]), int(m["bay"])
    m = LOC_KV_RE.search(text)
    if m:
        port = re.search(r"Port[=\s]*(\w+)", text, re.I)
        return (port.group(1) if port else ""), int(m["box"]), int(m["bay"])
    return "", None, None


def _dig(d, *keys):
    for k in keys:
        if isinstance(d, list):
            d = d[k] if isinstance(k, int) and len(d) > k else None
        elif isinstance(d, dict):
            d = d.get(k)
        else:
            return None
    return d


def _oem(d):
    return _dig(d, "Oem", "Hpe") or _dig(d, "Oem", "Hp") or {}


# =========================================================================== collect
def norm_hpe_drive(d, ctrl):
    loc = d.get("Location") or ""
    port, box, bay = parse_location(loc)
    cap = d.get("CapacityMiB")
    endur = d.get("SSDEnduranceUtilizationPercentage")
    reasons = [r for r in (d.get("DiskDriveStatusReasons") or []) if r and r != "None"]
    speed = d.get("InterfaceSpeedMbps")
    return {
        "id": d.get("@odata.id"), "location": loc, "port": port, "box": box, "bay": bay,
        "model": (d.get("Model") or "").strip(), "serial": (d.get("SerialNumber") or "").strip(),
        "capacity_bytes": cap * MIB if cap else (d.get("CapacityGB") or 0) * 10**9,
        "media": d.get("MediaType"), "protocol": d.get("InterfaceType"),
        "speed_gbps": round(speed / 1000, 1) if speed else None,
        "rpm": d.get("RotationalSpeedRpm") or None,
        "firmware": _dig(d, "FirmwareVersion", "Current", "VersionString"),
        "health": _dig(d, "Status", "Health"), "state": _dig(d, "Status", "State"),
        "temp_c": d.get("CurrentTemperatureCelsius"), "power_on_hours": d.get("PowerOnHours"),
        "life_left": None if endur is None else max(0, 100 - endur),
        "predicted_failure": any("predict" in r.lower() for r in reasons), "reasons": reasons,
        "use": d.get("DiskDriveUse"), "encrypted": d.get("EncryptedDrive"), "controller": ctrl,
    }


def norm_dmtf_drive(d, ctrl):
    label = (_dig(d, "PhysicalLocation", "PartLocation", "ServiceLabel")
             or _dig(d, "Location", 0, "Info") or d.get("Name") or "")
    port, box, bay = parse_location(label)
    oem = _oem(d)
    return {
        "id": d.get("@odata.id"), "location": label, "port": port, "box": box, "bay": bay,
        "model": (d.get("Model") or "").strip(), "serial": (d.get("SerialNumber") or "").strip(),
        "capacity_bytes": d.get("CapacityBytes") or 0, "media": d.get("MediaType"),
        "protocol": d.get("Protocol"),
        "speed_gbps": d.get("NegotiatedSpeedGbs") or d.get("CapableSpeedGbs"),
        "rpm": d.get("RotationSpeedRPM") or None, "firmware": d.get("Revision"),
        "health": _dig(d, "Status", "Health"), "state": _dig(d, "Status", "State"),
        "temp_c": oem.get("CurrentTemperatureCelsius"), "power_on_hours": oem.get("PowerOnHours"),
        "life_left": d.get("PredictedMediaLifeLeftPercent"),
        "predicted_failure": bool(d.get("FailurePredicted")), "reasons": [], "use": None,
        "encrypted": d.get("EncryptionStatus") == "Encrypted", "controller": ctrl,
    }


def collect(client, host_label=""):
    system = client.get("/redfish/v1/Systems/1/") or {}
    manager = client.get("/redfish/v1/Managers/1/") or {}
    data = {
        "host": host_label,
        "system": {
            "hostname": system.get("HostName") or "", "model": system.get("Model") or "",
            "serial": (system.get("SerialNumber") or "").strip(), "power": system.get("PowerState"),
            "health": _dig(system, "Status", "HealthRollup") or _dig(system, "Status", "Health"),
            "bios": system.get("BiosVersion"), "ilo": manager.get("FirmwareVersion"),
        },
        "controllers": [], "drives": [], "volumes": [], "enclosures": [],
        "collected": datetime.now().isoformat(timespec="seconds"),
    }

    # HPE Smart Array (SR controllers): the richest source on iLO 5
    for c in client.members("/redfish/v1/Systems/1/SmartStorage/ArrayControllers/"):
        name = c.get("Model") or c.get("Name") or "Smart Array"
        data["controllers"].append({
            "name": name, "location": c.get("Location"),
            "firmware": _dig(c, "FirmwareVersion", "Current", "VersionString"),
            "health": _dig(c, "Status", "Health"), "cache_mib": c.get("CacheMemorySizeMiB")})
        base = (c.get("@odata.id") or "").rstrip("/")
        links = c.get("Links") or {}
        for e in client.members(_dig(links, "StorageEnclosures", "@odata.id") or base + "/StorageEnclosures/"):
            m = ENC_RE.search(e.get("Location") or "")
            if m:
                data["enclosures"].append({"port": m["port"], "box": int(m["box"]),
                                           "bays": e.get("DriveBayCount")})
        for d in client.members(_dig(links, "PhysicalDrives", "@odata.id") or base + "/DiskDrives/"):
            data["drives"].append(norm_hpe_drive(d, name))
        for v in client.members(_dig(links, "LogicalDrives", "@odata.id") or base + "/LogicalDrives/"):
            dd = _dig(v, "Links", "DataDrives", "@odata.id")
            data["volumes"].append({
                "name": v.get("LogicalDriveName") or f"Logical drive {v.get('LogicalDriveNumber')}",
                "number": v.get("LogicalDriveNumber"), "raid": v.get("Raid"),
                "capacity_bytes": (v.get("CapacityMiB") or 0) * MIB,
                "health": _dig(v, "Status", "Health"), "state": _dig(v, "Status", "State"),
                "member_ids": client.link_ids(dd) if dd else [], "controller": name})

    # Standard DMTF storage (MR controllers, NVMe, newer firmware) if Smart Array gave nothing
    if not data["drives"]:
        for st in client.members("/redfish/v1/Systems/1/Storage/"):
            ctrls = st.get("StorageControllers") or [{}]
            name = ctrls[0].get("Model") or st.get("Name") or "Storage"
            data["controllers"].append({
                "name": name, "location": st.get("Id"), "firmware": ctrls[0].get("FirmwareVersion"),
                "health": _dig(ctrls[0], "Status", "Health") or _dig(st, "Status", "Health"),
                "cache_mib": None})
            for ref in st.get("Drives") or []:
                d = client.get(ref["@odata.id"])
                if d:
                    data["drives"].append(norm_dmtf_drive(d, name))
            for v in client.members(_dig(st, "Volumes", "@odata.id")):
                data["volumes"].append({
                    "name": v.get("Name"), "number": v.get("Id"),
                    "raid": v.get("RAIDType") or v.get("VolumeType"),
                    "capacity_bytes": v.get("CapacityBytes") or 0,
                    "health": _dig(v, "Status", "Health"), "state": _dig(v, "Status", "State"),
                    "member_ids": [x["@odata.id"] for x in _dig(v, "Links", "Drives") or []],
                    "controller": name})
    return data


# =========================================================================== evaluate
RANK = {"ok": 0, "warn": 1, "crit": 2}


def health_level(h):
    h = (h or "").lower()
    return "crit" if h == "critical" else "warn" if h == "warning" else "ok"


def worst(*levels):
    return max(levels, key=RANK.get)


def evaluate(data, temp_warn=55, life_warn=10):
    issues, by_id = [], {}
    for i, d in enumerate(data["drives"]):
        lvl, notes = health_level(d["health"]), []
        if d["health"] and d["health"] != "OK":
            notes.append(f"iLO reports health {d['health']}")
        if d["predicted_failure"]:
            lvl = worst(lvl, "warn")
            notes.append("Predictive failure: plan a replacement")
        notes += [f"Status reason: {r}" for r in d["reasons"] if "predict" not in r.lower()]
        if d["temp_c"] is not None and d["temp_c"] >= temp_warn:
            lvl = worst(lvl, "warn")
            notes.append(f"Running hot: {d['temp_c']} °C (warning at {temp_warn} °C)")
        if d["life_left"] is not None and d["life_left"] <= life_warn:
            lvl = worst(lvl, "warn")
            notes.append(f"SSD wear: {d['life_left']}% life left")
        d["level"], d["notes"], d["volumes"] = lvl, notes, []
        by_id[(d["id"] or "").rstrip("/")] = i
        issues += [{"level": lvl, "where": d["location"] or d["model"], "text": n} for n in notes]

    for v in data["volumes"]:
        v["members"] = sorted({by_id[m.rstrip("/")] for m in v.pop("member_ids", [])
                               if m and m.rstrip("/") in by_id})
        v["level"] = health_level(v["health"])
        for i in v["members"]:
            data["drives"][i]["volumes"].append(v["name"])
        if v["level"] != "ok":
            issues.append({"level": v["level"], "where": v["name"],
                           "text": f"Logical drive health {v['health']} ({v['state']})"})
    for c in data["controllers"]:
        c["level"] = health_level(c["health"])
        if c["level"] != "ok":
            issues.append({"level": c["level"], "where": c["name"], "text": f"Controller health {c['health']}"})

    # Drive status LED as HPE documents it for Smart Carrier drives
    for d in data["drives"]:
        configured = bool(d["volumes"])
        if (d["health"] or "").lower() == "critical":
            d["led"] = "amber"
        elif d["predicted_failure"]:
            d["led"] = "amber-green" if configured else "amber-blink"
        elif "rebuild" in (d["state"] or "").lower() or "rebuild" in " ".join(d["reasons"]).lower():
            d["led"] = "green-blink"
        else:
            d["led"] = "green" if configured else "off"

    data["overall"] = worst("ok", *[i["level"] for i in issues])
    data["issues"] = issues
    return data


# =========================================================================== chassis templates
# Front panels live in a 1650-unit-wide box covering the whole front face, rack ears included.
# Height is 150 units per rack U, so a 1U face is 1650 x 150 and a 2U face is 1650 x 300.
# One unit is about 0.29 mm on a real 19-inch face, which is what makes a template reusable
# as the geometry behind a photo: photos/<id>.json names the four corners of that same face
# in image pixels, and every bay is projected into the photo from these coordinates.
#
# Drive box / bay numbering follows HPE's user guide and the drive-bay ID label on the chassis:
#   1U SFF: two carriers per column, odd bay on top, even bay below, columns left to right.
#   2U SFF: upright carriers, bays left to right within each box.
#   LFF:    rows top to bottom, bays 1-4 left to right. On a 2U 8LFF the top row is the media row.
W, UH, EAR = 1650, 150, 95
W2U, H2U = W, 2 * UH            # kept for the generic layout
BEZEL = (100, 1545)             # usable bezel between the rack ears


def _ears(h):
    return [{"type": "ear", "rect": [0, 0, EAR, h]},
            {"type": "ear", "side": "right", "rect": [W - 100, 0, W, h]}]


EARS = _ears(H2U)
LFF_COLS = [(100, 452), (458, 803), (808, 1183), (1188, 1545)]


def _spans(a, b, n, gap):
    """n equal spans filling a..b with `gap` of bezel showing between them."""
    step = (b - a + gap) / n
    return [(a + k * step, a + k * step + step - gap) for k in range(n)]


def _lff_row(box, y0, y1, n=4, x0=100, x1=1545, start=1):
    return [{"box": box, "bay": start + k, "rect": [cx0, y0, cx1, y1], "ff": "LFF"}
            for k, (cx0, cx1) in enumerate(_spans(x0, x1, n, 6))]


def _sff_box(box, x0, x1, n=8, y0=34, y1=292, start=1):
    """2U: a run of upright SFF carriers, bays left to right."""
    return [{"box": box, "bay": start + k, "rect": [cx0, y0, cx1, y1], "ff": "SFF"}
            for k, (cx0, cx1) in enumerate(_spans(x0, x1, n, 4))]


# 1U SFF geometry, measured off the DL360p Gen8 photo: columns on an 80 mm pitch, two
# 15.75 mm carriers per column. Every 1U SFF panel here reuses it, so one photo profile's
# corners place the bays on any of them.
SFF1U_X0, SFF1U_PITCH, SFF1U_W = 109, 274, 245
SFF1U_ROWS = ((20, 72), (78, 132))


def _sff_1u(box, count, first_col=0, start=1, bottom_only=0):
    """1U: `count` bays as stacked pairs, odd on top. The last `bottom_only` bays sit
    alone on the bottom row (the columns above them carry the optical / media module)."""
    bays, col, n = [], first_col, 0
    paired = count - bottom_only
    while n < paired:
        for row in (0, 1):
            if n >= paired:
                break
            x0 = SFF1U_X0 + col * SFF1U_PITCH
            y0, y1 = SFF1U_ROWS[row]
            bays.append({"box": box, "bay": start + n, "rect": [x0, y0, x0 + SFF1U_W, y1], "ff": "SFF"})
            n += 1
        col += 1
    for k in range(bottom_only):
        x0 = SFF1U_X0 + (col + k) * SFF1U_PITCH
        y0, y1 = SFF1U_ROWS[1]
        bays.append({"box": box, "bay": start + paired + k, "rect": [x0, y0, x0 + SFF1U_W, y1], "ff": "SFF"})
    return bays


def _panel_1u(x):
    """The front panel module on the right of a 1U chassis: ports and a label pull tab."""
    return {"type": "module", "rect": [x, 6, 1545, 144], "label": "",
            "ports": [{"rect": [x + 26, 24, x + 86, 52], "label": "USB"},
                      {"rect": [x + 104, 24, x + 158, 52], "label": "iLO"},
                      {"rect": [x + 26, 92, x + 158, 126], "label": "Serial label"}]}


def _media_1u(x0, x1):
    """The optical-drive / SID strip that sits above bays 7-8 on a 1U 8 SFF chassis."""
    return {"type": "module", "rect": [x0, 6, x1, 74], "label": "",
            "ports": [{"rect": [x0 + 14, 14, x0 + 330, 52], "label": "Optical drive / SID"},
                      {"rect": [x0 + 360, 22, x0 + 404, 44], "label": "Display"},
                      {"rect": [x0 + 420, 22, x0 + 470, 44], "label": "USB"},
                      {"rect": [x0 + 486, 22, x0 + 536, 44], "label": "USB"}]}


TEMPLATES = {
    # ------------------------------------------------------------------ 1U, iLO 4 (Gen8)
    "dl360pg8-8sff": {
        "title": "ProLiant DL360p Gen8, 8 SFF", "W": W, "H": UH, "u": 1, "gen": "Gen8", "ilo": "iLO 4",
        "parts": _ears(UH) + [_media_1u(1030, 1545)],
        "leds": {"uid": [1468, 112], "nic": [1442, 112], "health": [1416, 112], "power": [1512, 112]},
        "bays": _sff_1u(1, 8, bottom_only=2),
    },
    # ------------------------------------------------------------------ 1U, iLO 4 (Gen9)
    "dl360g9-8sff": {
        "title": "ProLiant DL360 Gen9, 8 SFF", "W": W, "H": UH, "u": 1, "gen": "Gen9", "ilo": "iLO 4",
        "parts": _ears(UH) + [_panel_1u(1200)],
        "leds": {"power": [1240, 70], "health": [1278, 70], "nic": [1316, 70], "uid": [1354, 70]},
        "bays": _sff_1u(1, 8),
    },
    "dl360g9-4lff": {
        "title": "ProLiant DL360 Gen9, 4 LFF", "W": W, "H": UH, "u": 1, "gen": "Gen9", "ilo": "iLO 4",
        "parts": _ears(UH) + [_panel_1u(1250)],
        "leds": {"power": [1290, 70], "health": [1328, 70], "nic": [1366, 70], "uid": [1404, 70]},
        "bays": _lff_row(1, 14, 136, n=4, x0=100, x1=1230),
    },
    # ------------------------------------------------------------------ 1U, iLO 5 (Gen10)
    "dl360g10-8sff": {
        "title": "ProLiant DL360 Gen10, 8 SFF", "W": W, "H": UH, "u": 1, "gen": "Gen10", "ilo": "iLO 5",
        "parts": _ears(UH) + [_panel_1u(1200)],
        "leds": {"power": [1240, 70], "health": [1278, 70], "nic": [1316, 70], "uid": [1354, 70]},
        "bays": _sff_1u(1, 8),
    },
    "dl360g10-10sff": {
        "title": "ProLiant DL360 Gen10, 10 SFF", "W": W, "H": UH, "u": 1, "gen": "Gen10", "ilo": "iLO 5",
        "parts": _ears(UH) + [_panel_1u(1380)],
        "leds": {"power": [1416, 70], "health": [1448, 70], "nic": [1480, 70], "uid": [1512, 70]},
        "bays": _sff_1u(1, 8) + _sff_1u(2, 2, first_col=4),
    },
    "dl360g10-4lff": {
        "title": "ProLiant DL360 Gen10, 4 LFF", "W": W, "H": UH, "u": 1, "gen": "Gen10", "ilo": "iLO 5",
        "parts": _ears(UH) + [_panel_1u(1250)],
        "leds": {"power": [1290, 70], "health": [1328, 70], "nic": [1366, 70], "uid": [1404, 70]},
        "bays": _lff_row(1, 14, 136, n=4, x0=100, x1=1230),
    },
    # ------------------------------------------------------------------ 1U, iLO 6 (Gen11)
    "dl360g11-8sff": {
        "title": "ProLiant DL360 Gen11, 8 SFF", "W": W, "H": UH, "u": 1, "gen": "Gen11", "ilo": "iLO 6",
        "parts": _ears(UH) + [_panel_1u(1200)],
        "leds": {"power": [1240, 70], "health": [1278, 70], "nic": [1316, 70], "uid": [1354, 70]},
        "bays": _sff_1u(1, 8),
    },
    # ------------------------------------------------------------------ 2U, iLO 4 (Gen8)
    "dl380pg8-8sff": {
        "title": "ProLiant DL380p Gen8, 8 SFF", "W": W, "H": H2U, "u": 2, "gen": "Gen8", "ilo": "iLO 4",
        "parts": EARS + [
            {"type": "blank", "rect": [508, 5, 1190, 295], "label": "Box 2 and 3: drive cage blanks"},
            {"type": "module", "rect": [1196, 5, 1545, 295], "label": "",
             "ports": [{"rect": [1220, 30, 1520, 86], "label": "Optical drive bay"},
                       {"rect": [1230, 212, 1290, 242], "label": "USB"},
                       {"rect": [1310, 212, 1370, 242], "label": "USB"}]}],
        "leds": {"power": [1400, 150], "health": [1440, 150], "nic": [1480, 150], "uid": [1515, 150]},
        "bays": _sff_box(1, 100, 504),
    },
    "dl380pg8-25sff": {
        "title": "ProLiant DL380p Gen8, 25 SFF", "W": W, "H": H2U, "u": 2, "gen": "Gen8", "ilo": "iLO 4",
        "parts": EARS,
        "leds": {"power": [1575, 60], "health": [1575, 110], "nic": [1575, 160], "uid": [1575, 210]},
        "bays": _sff_box(1, 100, 1540, n=25),
    },
    # ------------------------------------------------------------------ 2U, iLO 4 (Gen9)
    "dl380g9-12lff": {
        "title": "ProLiant DL380 Gen9, 12 LFF", "W": W, "H": H2U, "u": 2, "gen": "Gen9", "ilo": "iLO 4",
        "parts": EARS,
        "leds": {"health": [1600, 40], "power": [1600, 70], "nic": [1600, 100], "uid": [1600, 130]},
        "bays": _lff_row(1, 6, 97) + _lff_row(2, 104, 196) + _lff_row(3, 202, 292),
    },
    "dl380g9-24sff": {
        "title": "ProLiant DL380 Gen9, 24 SFF", "W": W, "H": H2U, "u": 2, "gen": "Gen9", "ilo": "iLO 4",
        "parts": EARS + [
            {"type": "module", "rect": [1316, 5, 1545, 295], "label": "",
             "ports": [{"rect": [1340, 30, 1520, 80], "label": "Serial label pull tab"},
                       {"rect": [1350, 200, 1410, 230], "label": "USB"},
                       {"rect": [1440, 200, 1500, 230], "label": "USB"}]}],
        "leds": {"power": [1360, 120], "health": [1400, 120], "nic": [1440, 120], "uid": [1480, 120]},
        "bays": _sff_box(1, 100, 504) + _sff_box(2, 508, 908) + _sff_box(3, 912, 1312),
        "box_blank_label": "Box {box}: empty or universal media bay",
    },
    # ------------------------------------------------------------------ 2U, iLO 5 (Gen10)
    "dl380g10-8lff": {
        "title": "ProLiant DL380 Gen10, 8 LFF", "W": W, "H": H2U, "u": 2, "gen": "Gen10", "ilo": "iLO 5",
        "parts": EARS + [
            {"type": "blank", "rect": [100, 5, 452, 100], "label": "Box 1, optional drives"},
            {"type": "blank", "rect": [458, 5, 803, 100]},
            {"type": "module", "rect": [808, 5, 1545, 100], "label": "LFF power switch module",
             "ports": [{"rect": [1290, 38, 1335, 58], "label": "USB 3.0"},
                       {"rect": [1352, 34, 1405, 62], "label": "iLO"},
                       {"rect": [1425, 38, 1490, 58], "label": "Display"},
                       {"rect": [830, 12, 1270, 48], "label": "Optical drive bay"}]},
        ],
        "leds": {"uid": [1427, 33], "nic": [1456, 33], "health": [1479, 33], "power": [1512, 33]},
        "bays": [dict(b, optional=True) for b in
                 [{"box": 1, "bay": 1, "rect": [108, 10, 444, 50], "ff": "SFF"},
                  {"box": 1, "bay": 2, "rect": [108, 55, 444, 95], "ff": "SFF"}]]
                + _lff_row(2, 105, 197) + _lff_row(3, 203, 292),
    },
    "dl380g10-12lff": {
        "title": "ProLiant DL380 Gen10, 12 LFF", "W": W, "H": H2U, "u": 2, "gen": "Gen10", "ilo": "iLO 5",
        "parts": EARS,
        "leds": {"health": [1600, 40], "power": [1600, 70], "nic": [1600, 100], "uid": [1600, 130]},
        "bays": _lff_row(1, 6, 97) + _lff_row(2, 104, 196) + _lff_row(3, 202, 292),
    },
    "dl380g10-sff": {
        "title": "ProLiant DL380 Gen10, 8/16/24 SFF", "W": W, "H": H2U, "u": 2, "gen": "Gen10", "ilo": "iLO 5",
        "parts": EARS + [
            {"type": "module", "rect": [1316, 5, 1545, 295], "label": "",
             "ports": [{"rect": [1340, 30, 1520, 80], "label": "Serial label pull tab"},
                       {"rect": [1350, 200, 1410, 230], "label": "iLO"},
                       {"rect": [1440, 200, 1500, 230], "label": "USB 3.0"}]}],
        "leds": {"power": [1360, 120], "health": [1400, 120], "nic": [1440, 120], "uid": [1480, 120]},
        "bays": _sff_box(1, 100, 504) + _sff_box(2, 508, 908) + _sff_box(3, 912, 1312),
        "box_blank_label": "Box {box}: empty or universal media bay",
    },
    "dl385g10-24sff": {
        "title": "ProLiant DL385 Gen10, 8/16/24 SFF", "W": W, "H": H2U, "u": 2, "gen": "Gen10", "ilo": "iLO 5",
        "parts": EARS + [
            {"type": "module", "rect": [1316, 5, 1545, 295], "label": "",
             "ports": [{"rect": [1340, 30, 1520, 80], "label": "Serial label pull tab"},
                       {"rect": [1350, 200, 1410, 230], "label": "iLO"},
                       {"rect": [1440, 200, 1500, 230], "label": "USB 3.0"}]}],
        "leds": {"power": [1360, 120], "health": [1400, 120], "nic": [1440, 120], "uid": [1480, 120]},
        "bays": _sff_box(1, 100, 504) + _sff_box(2, 508, 908) + _sff_box(3, 912, 1312),
        "box_blank_label": "Box {box}: empty or universal media bay",
    },
    # ------------------------------------------------------------------ 2U, iLO 6 (Gen11)
    "dl380g11-8sff": {
        "title": "ProLiant DL380 Gen11, 8 SFF", "W": W, "H": H2U, "u": 2, "gen": "Gen11", "ilo": "iLO 6",
        "parts": EARS + [
            {"type": "blank", "rect": [508, 5, 1310, 295], "label": "Box 2 and 3: drive cage blanks"},
            {"type": "module", "rect": [1316, 5, 1545, 295], "label": "",
             "ports": [{"rect": [1340, 30, 1520, 80], "label": "Serial label pull tab"},
                       {"rect": [1350, 200, 1410, 230], "label": "iLO"},
                       {"rect": [1440, 200, 1500, 230], "label": "USB 3.0"}]}],
        "leds": {"power": [1360, 120], "health": [1400, 120], "nic": [1440, 120], "uid": [1480, 120]},
        "bays": _sff_box(1, 100, 504),
    },
}

# Model names iLO reports, matched left to right. The first entry whose words all appear in
# the model string wins; bay counts then pick between that model's layouts.
MATCH = [
    (("dl360", "gen11"), {"sff": "dl360g11-8sff"}),
    (("dl360", "gen10"), {"sff": "dl360g10-8sff", "sff10": "dl360g10-10sff", "lff": "dl360g10-4lff"}),
    (("dl360", "gen9"), {"sff": "dl360g9-8sff", "lff": "dl360g9-4lff"}),
    (("dl360p", "gen8"), {"sff": "dl360pg8-8sff"}),
    (("dl360", "gen8"), {"sff": "dl360pg8-8sff"}),
    (("dl380", "gen11"), {"sff": "dl380g11-8sff"}),
    (("dl385", "gen10"), {"sff": "dl385g10-24sff"}),
    (("dl380", "gen10"), {"sff": "dl380g10-sff", "lff8": "dl380g10-8lff", "lff12": "dl380g10-12lff"}),
    (("dl380", "gen9"), {"sff": "dl380g9-24sff", "lff12": "dl380g9-12lff"}),
    (("dl380p", "gen8"), {"sff": "dl380pg8-8sff", "sff25": "dl380pg8-25sff"}),
    (("dl380", "gen8"), {"sff": "dl380pg8-8sff", "sff25": "dl380pg8-25sff"}),
]


def model_library():
    """One row per built-in front panel, for --list-models and the picker in the report."""
    rows = []
    for tid, t in TEMPLATES.items():
        ff = sorted({b["ff"] for b in t["bays"]})
        rows.append({"id": tid, "title": t["title"], "gen": t.get("gen", ""), "ilo": t.get("ilo", ""),
                     "u": t.get("u", 2), "bays": len(t["bays"]), "ff": "/".join(ff),
                     "boxes": sorted({b["box"] for b in t["bays"]})})
    return rows


def front_boxes(data):
    boxes = {}
    for e in data["enclosures"]:
        boxes[e["box"]] = max(boxes.get(e["box"], 0), e["bays"] or 0)
    for d in data["drives"]:
        if d["box"]:
            boxes[d["box"]] = max(boxes.get(d["box"], 0), d["bay"] or 0)
    return {b: n for b, n in boxes.items() if b in (1, 2, 3)}


def detect_chassis(data, override=None):
    if override:
        if override not in TEMPLATES and override != "generic":
            sys.exit(f"Unknown chassis '{override}'. Run --list-models to see them all.")
        return override, "set with --chassis"
    model = (data["system"]["model"] or "").lower().replace("-", " ")
    front = front_boxes(data)
    widest = max(front.values()) if front else 0
    lff = any(d["ff"] == "LFF" for d in data["drives"] if d.get("ff")) or widest in (0, 4)
    for words, picks in MATCH:
        if not all(w in model for w in words):
            continue
        if "plus" in model and "plus" not in " ".join(words):
            break                      # a Gen10 Plus is a different chassis: fall through to generic
        if "sff25" in picks and (widest > 20 or sum(front.values()) > 20):
            return picks["sff25"], f"front boxes hold {sum(front.values())} bays, so the 25 SFF front"
        if "sff10" in picks and (widest > 8 or 2 in front):
            return picks["sff10"], f"front boxes {sorted(front)} hold {sum(front.values())} SFF bays"
        if widest > 4:
            return picks["sff"], f"front boxes {sorted(front)} have up to {widest} bays (SFF)"
        if "lff12" in picks and front.get(1, 0) > 2:
            return picks["lff12"], "Box 1 holds 4 LFF bays"
        if "lff8" in picks:
            return picks["lff8"], f"LFF drives in front boxes {sorted(front)}, Box 1 is the media row"
        if "lff" in picks and lff:
            return picks["lff"], f"{widest} LFF bays in Box 1"
        return picks["sff"], f"model name matched {' '.join(words)}"
    return "generic", "no matching template for this model; drawn as a generic grid"


def generic_template(data, columns=4):
    drives = sorted(data["drives"], key=lambda d: (d["box"] or 99, d["bay"] or 99, d["location"]))
    n = max(len(drives), 1)
    rows = math.ceil(n / columns)
    x0, x1, y0, y1 = 100, 1545, 6, 294
    w, h = (x1 - x0) / columns, (y1 - y0) / rows
    bays = [{"box": d["box"], "bay": d["bay"], "ff": "LFF",
             "rect": [x0 + (k % columns) * w + 3, y0 + (k // columns) * h + 3,
                      x0 + (k % columns + 1) * w - 3, y0 + (k // columns + 1) * h - 3]}
            for k, d in enumerate(drives)]
    return {"title": data["system"]["model"] or "Server", "W": W2U, "H": H2U, "parts": EARS,
            "leds": {}, "bays": bays, "u": 2, "gen": "", "ilo": ""}


# ---- photo overlay via a perspective (homography) transform
def _solve(A, b):
    n = len(A)
    M = [row[:] + [v] for row, v in zip(A, b)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(M[r][i]))
        M[i], M[p] = M[p], M[i]
        for r in range(n):
            if r != i:
                f = M[r][i] / M[i][i]
                M[r] = [a - f * c for a, c in zip(M[r], M[i])]
    return [M[i][n] / M[i][i] for i in range(n)]


def homography(src, dst):
    A, b = [], []
    for (x, y), (u, v) in zip(src, dst):
        A.append([x, y, 1, 0, 0, 0, -u * x, -u * y]); b.append(u)
        A.append([0, 0, 0, x, y, 1, -v * x, -v * y]); b.append(v)
    return _solve(A, b) + [1]


def project(h, x, y):
    w = h[6] * x + h[7] * y + 1
    return [round((h[0] * x + h[1] * y + h[2]) / w, 1), round((h[3] * x + h[4] * y + h[5]) / w, 1)]


def load_photo(tpl_id, tpl, profile_path=None):
    path = profile_path or os.path.join(HERE, "photos", f"{tpl_id}.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        prof = json.load(f)
    img = os.path.join(os.path.dirname(path), prof["image"])
    if not os.path.exists(img):
        print(f"note: photo {img} not found, using the drawn diagram", file=sys.stderr)
        return None
    with open(img, "rb") as f:
        raw = f.read()
    mime = "image/png" if img.lower().endswith(".png") else "image/jpeg"
    size = _image_size(raw)
    if not size:
        return None
    h = homography([(0, 0), (tpl["W"], 0), (tpl["W"], tpl["H"]), (0, tpl["H"])], prof["corners"])
    bays = {}
    for b in tpl["bays"]:
        x0, y0, x1, y1 = b["rect"]
        bays[f"{b['box']}:{b['bay']}"] = {
            "quad": [project(h, x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))],
            "led": project(h, *_led_point(b)), "label": project(h, *_label_point(b)),
            "edge": project(h, x0 - 8, (y0 + y1) / 2),
            "size": abs(project(h, x0, y1)[1] - project(h, x0, y0)[1])}
    return {"src": f"data:{mime};base64," + base64.b64encode(raw).decode(), "w": size[0], "h": size[1],
            "bays": bays, "leds": {k: project(h, *p) for k, p in tpl.get("leds", {}).items()}}


def _image_size(raw):
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
    i = 2
    while i < len(raw) - 9:  # JPEG: find SOFn marker
        if raw[i] != 0xFF:
            i += 1
            continue
        marker, seg = raw[i + 1], int.from_bytes(raw[i + 2:i + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(raw[i + 7:i + 9], "big"), int.from_bytes(raw[i + 5:i + 7], "big")
        i += 2 + seg
    return None


def _led_point(b):
    x0, y0, x1, y1 = b["rect"]
    if b["ff"] == "SFF" and (y1 - y0) > (x1 - x0):  # vertical SFF carrier: LED near the top
        return (x0 + x1) / 2, y0 + (y1 - y0) * 0.07
    return x0 + (x1 - x0) * 0.86, y0 + (y1 - y0) * 0.2


def _label_point(b):
    x0, y0, x1, y1 = b["rect"]
    return x0 + (x1 - x0) * 0.25, y0 + (y1 - y0) * 0.5


def fit_panel(data, tpl_id, tpl, reason, photo_profile=None, use_photo=True):
    """Put this server's drives into one chassis template's bays."""
    index = {(d["box"], d["bay"]): i for i, d in enumerate(data["drives"])}
    bays, placed = [], set()
    for b in tpl["bays"]:
        i = index.get((b["box"], b["bay"]))
        if i is not None:
            placed.add(i)
        bays.append(dict(b, drive=i, led_at=_led_point(b), label_at=_label_point(b)))
    return {
        "id": tpl_id, "title": tpl["title"], "reason": reason, "W": tpl["W"], "H": tpl["H"],
        "u": tpl.get("u", 2), "gen": tpl.get("gen", ""), "ilo": tpl.get("ilo", ""),
        "parts": tpl["parts"], "leds": tpl.get("leds", {}), "bays": bays,
        "box_blank_label": tpl.get("box_blank_label"),
        "boxes_present": sorted({d["box"] for d in data["drives"] if d["box"]} |
                                {e["box"] for e in data["enclosures"]}),
        "photo": load_photo(tpl_id, tpl, photo_profile) if use_photo and tpl_id in TEMPLATES else None,
        "unplaced": [i for i in range(len(data["drives"])) if i not in placed],
    }


def build_panel(data, override=None, columns=4, photo_profile=None, use_photo=True, picker=True):
    """The detected panel in data['panel'], plus every other model in data['panels']
    so the report's model picker can redraw the same drives on another chassis."""
    tpl_id, reason = detect_chassis(data, override)
    tpl = TEMPLATES.get(tpl_id) or generic_template(data, columns)
    data["panel"] = fit_panel(data, tpl_id, tpl, reason, photo_profile, use_photo)
    panels = {tpl_id: data["panel"]}
    if picker:
        for other, otpl in TEMPLATES.items():
            if other != tpl_id:
                panels[other] = fit_panel(data, other, otpl, "chosen in the model picker",
                                          None, use_photo)
        if tpl_id != "generic":
            panels["generic"] = fit_panel(data, "generic", generic_template(data, columns),
                                          "chosen in the model picker", None, False)
    data["panels"] = panels
    data["library"] = [r for r in model_library() if r["id"] in panels] + \
                      ([{"id": "generic", "title": "Generic grid, one tile per drive", "gen": "",
                         "ilo": "any", "u": 0, "bays": len(data["drives"]), "ff": "–", "boxes": []}]
                       if "generic" in panels and tpl_id != "generic" else [])
    return data


# =========================================================================== demo data
def demo_client():
    R = "/redfish/v1/Systems/1/SmartStorage/ArrayControllers/0/"
    db = {
        "/redfish/v1/Systems/1/": {"HostName": "srv-storage01", "Model": "ProLiant DL380 Gen10",
                                   "SerialNumber": "CZJ0000DEMO", "PowerState": "On",
                                   "BiosVersion": "U30 v2.90",
                                   "Status": {"Health": "OK", "HealthRollup": "Warning"}},
        "/redfish/v1/Managers/1/": {"FirmwareVersion": "iLO 5 v3.10"},
        "/redfish/v1/Systems/1/SmartStorage/ArrayControllers/": {"Members": [{"@odata.id": R}]},
        R: {"@odata.id": R, "Model": "HPE Smart Array P408i-a SR Gen10", "Location": "Slot=0",
            "CacheMemorySizeMiB": 2048, "Status": {"Health": "OK", "State": "Enabled"},
            "FirmwareVersion": {"Current": {"VersionString": "5.61"}},
            "Links": {"PhysicalDrives": {"@odata.id": R + "DiskDrives/"},
                      "LogicalDrives": {"@odata.id": R + "LogicalDrives/"},
                      "StorageEnclosures": {"@odata.id": R + "StorageEnclosures/"}}},
        R + "StorageEnclosures/": {"Members": [
            {"@odata.id": R + "StorageEnclosures/0/", "Location": "1I:2", "DriveBayCount": 4},
            {"@odata.id": R + "StorageEnclosures/1/", "Location": "2I:3", "DriveBayCount": 4}]},
    }
    spec = [  # box, bay, media, model, MiB, rpm, temp, POH, endurance used, health, reasons, use
        (2, 1, "SSD", "MK000960GWXFF", 915715, 0, 31, 21410, 6, "OK", [], "Data"),
        (2, 2, "SSD", "MK000960GWXFF", 915715, 0, 32, 21410, 7, "OK", [], "Data"),
        (2, 3, "HDD", "MB004000JWFVN", 3815447, 7200, 38, 34875, None, "OK", [], "Data"),
        (2, 4, "HDD", "MB004000JWFVN", 3815447, 7200, 39, 34875, None, "OK", [], "Data"),
        (3, 1, "HDD", "MB004000JWFVN", 3815447, 7200, 41, 34870, None, "OK", [], "Data"),
        (3, 2, "HDD", "MB004000JWFVN", 3815447, 7200, 44, 34870, None, "Warning", ["PredictiveFailure"], "Data"),
        (3, 3, "HDD", "MB004000JWFVN", 3815447, 7200, 40, 34866, None, "OK", [], "Data"),
        (3, 4, "HDD", "MB004000JWFVN", 3815447, 7200, 36, 12020, None, "OK", [], "Spare"),
    ]
    dd = []
    for n, (box, bay, media, model, mib, rpm, temp, poh, endur, health, reasons, use) in enumerate(spec):
        uri = f"{R}DiskDrives/{n}/"
        dd.append({"@odata.id": uri})
        d = {"@odata.id": uri, "Location": f"{'1I' if box == 2 else '2I'}:{box}:{bay}",
             "Model": model, "SerialNumber": f"DEMO{n + 1:04d}X", "CapacityMiB": mib,
             "MediaType": media, "InterfaceType": "SAS" if media == "HDD" else "SATA",
             "InterfaceSpeedMbps": 12000 if media == "HDD" else 6000, "RotationalSpeedRpm": rpm,
             "FirmwareVersion": {"Current": {"VersionString": "HPD7" if media == "HDD" else "HPG4"}},
             "Status": {"Health": health, "State": "Enabled"}, "CurrentTemperatureCelsius": temp,
             "PowerOnHours": poh, "DiskDriveStatusReasons": reasons or ["None"], "DiskDriveUse": use}
        if endur is not None:
            d["SSDEnduranceUtilizationPercentage"] = endur
        db[uri] = d
    db[R + "DiskDrives/"] = {"Members": dd}
    db[R + "LogicalDrives/"] = {"Members": []}
    for name, num, raid, mib, members in [("System", 1, "1", 915715, [0, 1]),
                                          ("Data", 2, "6", 3815447 * 3, [2, 3, 4, 5, 6])]:
        u = f"{R}LogicalDrives/{num}/"
        db[R + "LogicalDrives/"]["Members"].append({"@odata.id": u})
        db[u] = {"@odata.id": u, "LogicalDriveName": name, "LogicalDriveNumber": num, "Raid": raid,
                 "CapacityMiB": mib, "Status": {"Health": "OK", "State": "Enabled"},
                 "Links": {"DataDrives": {"@odata.id": u + "DataDrives/"}}}
        db[u + "DataDrives/"] = {"Members": [{"@odata.id": f"{R}DiskDrives/{m}/"} for m in members]}

    class Demo(_Base):
        def get(self, path):
            return db.get(path)
    return Demo()


# =========================================================================== output
def human_bytes(b):
    if not b:
        return "-"
    if b >= 1e12:
        return f"{b / 1e12:.1f}".rstrip("0").rstrip(".") + " TB"
    return f"{b / 1e9:.0f} GB"


def print_terminal(data):
    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    paint = {"ok": "\033[32m", "warn": "\033[33m", "crit": "\033[31m"}

    def c(lvl, s):
        return f"{paint[lvl]}{s}\033[0m" if color else s

    s, p = data["system"], data["panel"]
    print(f"{s['hostname'] or data['host']}  {s['model']}  S/N {s['serial']}  {s['ilo'] or ''}")
    print(f"Front panel: {p['title']} ({p['reason']})")
    print(f"{'Box:Bay':<9}{'Model':<18}{'Size':>8}  {'Type':<10}{'Temp':>6}  {'Health':<9}Notes")
    for d in sorted(data["drives"], key=lambda d: (d["box"] or 99, d["bay"] or 99)):
        kind = f"{d['media'] or ''} {d['protocol'] or ''}".strip()
        temp = f"{d['temp_c']}°C" if d["temp_c"] is not None else "-"
        print(f"{str(d['box']) + ':' + str(d['bay']):<9}{d['model'][:17]:<18}{human_bytes(d['capacity_bytes']):>8}  "
              f"{kind:<10}{temp:>6}  {c(d['level'], d['health'] or '?'):<9}{'; '.join(d['notes'])}")
    print("Overall:", c(data["overall"], data["overall"].upper()))


def check_line(data):
    word = {"ok": "OK", "warn": "WARNING", "crit": "CRITICAL"}[data["overall"]]
    if not data["issues"]:
        return f"DRIVES {word} - {len(data['drives'])} drives healthy"
    return f"DRIVES {word} - " + "; ".join(f"{i['where']}: {i['text']}" for i in data["issues"])


def render_html(data, live=False, interval=60):
    return (HTML_TEMPLATE.replace("__DATA__", json.dumps(data).replace("</", "<\\/"))
            .replace("__LIVE__", "true" if live else "false").replace("__INTERVAL__", str(int(interval))))


def serve(fetch, port, interval):
    state = {"data": None, "error": None}

    def poll():
        while True:
            try:
                state["data"], state["error"] = fetch(), None
            except Exception as e:  # keep serving the last good data
                state["error"] = str(e)
                print(f"[{datetime.now():%H:%M:%S}] poll failed: {e}", file=sys.stderr)
            time.sleep(interval)

    threading.Thread(target=poll, daemon=True).start()
    while state["data"] is None and state["error"] is None:
        time.sleep(0.2)
    if state["data"] is None:
        sys.exit(f"First poll failed: {state['error']}")

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/api/data"):
                payload = dict(state["data"], poll_error=state["error"])
                # the page keeps the pictures it loaded; only the drive data is re-sent
                payload["panels"] = {k: dict(v, photo=None) for k, v in payload["panels"].items()}
                payload["panel"] = payload["panels"][payload["panel"]["id"]]
                body, ctype = json.dumps(payload).encode(), "application/json"
            else:
                body = render_html(state["data"], live=True, interval=interval).encode()
                ctype = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    print(f"Live dashboard on http://localhost:{port}  (refreshing from iLO every {interval}s, Ctrl+C to stop)")
    ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()


def main():
    p = argparse.ArgumentParser(description="Visual drive dashboard for HPE iLO 5 (Redfish).")
    p.add_argument("--host", help="iLO hostname or IP")
    p.add_argument("--user", default=os.environ.get("ILO_USER", "Administrator"))
    p.add_argument("--password", help="or set ILO_PASSWORD")
    p.add_argument("--verify-tls", action="store_true", help="verify iLO's certificate")
    p.add_argument("--out", default="drive_report.html", help="HTML report path")
    p.add_argument("--no-open", action="store_true", help="don't open the report in a browser")
    p.add_argument("--serve", type=int, metavar="PORT", help="run a live dashboard on this port")
    p.add_argument("--interval", type=int, default=60, help="live refresh seconds (default 60)")
    p.add_argument("--json", action="store_true", help="print normalised JSON and exit")
    p.add_argument("--check", action="store_true", help="one-line status + Nagios exit code")
    p.add_argument("--temp-warn", type=int, default=55, help="drive temperature warning, °C")
    p.add_argument("--life-warn", type=int, default=10, help="SSD life-left warning, %%")
    p.add_argument("--chassis", help="force a front panel (see --list-models)")
    p.add_argument("--list-models", action="store_true", help="list the built-in front panels and exit")
    p.add_argument("--no-picker", action="store_true",
                   help="report holds only the detected model, not the whole picker")
    p.add_argument("--columns", type=int, default=4, help="bays per row for the generic layout")
    p.add_argument("--photo-profile", help="photo profile JSON (default photos/<chassis>.json)")
    p.add_argument("--no-photo", action="store_true", help="always use the drawn front panel")
    p.add_argument("--demo", action="store_true", help="use built-in sample data")
    a = p.parse_args()

    if a.list_models:
        print(f"{'--chassis':<17}{'Generation':<12}{'iLO':<8}{'U':>2}  {'Bays':>5}  {'Form':<9}Picture")
        for r in model_library():
            pic = os.path.join(HERE, "photos", f"{r['id']}.json")
            src = "–"
            if os.path.exists(pic):
                with open(pic, encoding="utf-8") as f:
                    src = json.load(f).get("source", "photos/" + r["id"] + ".json")
            print(f"{r['id']:<17}{r['gen']:<12}{r['ilo']:<8}{r['u']:>2}  {r['bays']:>5}  {r['ff']:<9}{src}")
        print(f"{'generic':<17}{'any':<12}{'any':<8}{'–':>2}  {'–':>5}  {'–':<9}drawn grid, any other model")
        return

    if not a.demo and not a.host:
        p.error("--host is required (or use --demo)")
    password = None
    if not a.demo:
        password = a.password or os.environ.get("ILO_PASSWORD") or getpass.getpass(f"iLO password for {a.user}: ")

    def fetch():
        client = demo_client() if a.demo else ILOClient(a.host, a.user, password, a.verify_tls)
        with client as c:
            data = collect(c, a.host or "demo")
        evaluate(data, a.temp_warn, a.life_warn)
        return build_panel(data, a.chassis, a.columns, a.photo_profile, not a.no_photo,
                           picker=not a.no_picker)

    if a.serve:
        serve(fetch, a.serve, a.interval)
        return
    try:
        data = fetch()
    except ILOError as e:
        if a.check:
            print(f"DRIVES UNKNOWN - {e}")
            sys.exit(3)
        sys.exit(f"Error: {e}")
    if not data["drives"]:
        print("iLO returned no drives. Storage data can be missing until the server has completed "
              "POST once since the last iLO reset.", file=sys.stderr)

    if a.json:
        data["panels"] = {k: dict(v, photo=bool(v["photo"])) for k, v in data["panels"].items()}
        data["panel"] = data["panels"][data["panel"]["id"]]
        print(json.dumps(data, indent=2))
    elif a.check:
        print(check_line(data))
    else:
        print_terminal(data)
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(render_html(data))
        print(f"Report written to {os.path.abspath(a.out)}")
        if not a.no_open:
            webbrowser.open("file://" + os.path.abspath(a.out))
    sys.exit(RANK[data["overall"]])


# =========================================================================== HTML
HTML_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Drives</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Barlow:wght@400;500;600&family=Barlow+Condensed:wght@500;600&display=swap" rel="stylesheet">
<style>
:root{
  --page:#e7e9ec; --ink:#1d2227; --muted:#5d6670; --line:#c8cdd3; --card:#f5f6f7;
  --steel:#b9bec4; --carrier:#2a2e33; --carrier-hi:#3b4046; --carrier-ink:#eef0f2; --carrier-muted:#a3abb3;
  --ok:#1f9d63; --warn:#d99a00; --crit:#d0392b; --focus:#2f7fd8;
  --led-green:#35e08a; --led-amber:#ffad1f; --led-red:#ff4a3d; --led-off:#4a4f55;
  --sans:"Barlow",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  --cond:"Barlow Condensed","Arial Narrow",var(--sans);
  color-scheme:light; box-sizing:border-box;
  padding-top:env(safe-area-inset-top,0px); padding-bottom:env(safe-area-inset-bottom,0px);
}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){
  --page:#16191d; --ink:#e4e7ea; --muted:#99a2ab; --line:#30353b; --card:#1e2227;
  --steel:#4b5157; --carrier:#121417; --carrier-hi:#24282d; color-scheme:dark;}}
:root[data-theme="dark"]{
  --page:#16191d; --ink:#e4e7ea; --muted:#99a2ab; --line:#30353b; --card:#1e2227;
  --steel:#4b5157; --carrier:#121417; --carrier-hi:#24282d; color-scheme:dark;}
*,*::before,*::after{box-sizing:inherit}
html{scroll-padding-top:env(safe-area-inset-top,0px)}
body{margin:0;background:var(--page);color:var(--ink);font:16px/1.5 var(--sans)}
main{max-width:1240px;margin:0 auto;padding:28px 20px 48px}
header{display:flex;flex-wrap:wrap;gap:12px 32px;align-items:end;justify-content:space-between;margin-bottom:18px}
h1{font:600 2rem/1.1 var(--sans);margin:0}
.facts{display:flex;flex-wrap:wrap;gap:4px 22px;margin:6px 0 0;font-size:.92rem}
.facts dt{display:inline;color:var(--muted)} .facts dd{display:inline;margin:0 0 0 6px}
.verdict{display:flex;align-items:center;gap:12px;padding:10px 16px;border-radius:10px;background:var(--card);border:1px solid var(--line)}
.verdict strong{display:block;font-weight:600} .verdict span{color:var(--muted);font-size:.88rem}
.dot{display:inline-block;width:11px;height:11px;border-radius:50%;background:var(--led-off);flex:none;vertical-align:-1px}
.dot.ok{background:var(--ok)} .dot.warn{background:var(--warn)} .dot.crit{background:var(--crit)}

.panelbar{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;justify-content:space-between;margin-bottom:10px}
.panelbar p{margin:0;color:var(--muted);font-size:.9rem;flex:1 1 220px}
.pick{display:flex;align-items:center;gap:8px;font-size:.9rem}
.pick label{color:var(--muted)}
.pick select{font:inherit;font-size:.9rem;color:var(--ink);background:var(--card);border:1px solid var(--line);
  border-radius:8px;padding:6px 10px;max-width:min(58vw,340px)}
.pick select:focus-visible{outline:3px solid var(--focus);outline-offset:1px}
.pick button{font:500 .85rem var(--sans);color:var(--ink);background:none;border:0;
  border-bottom:1px solid var(--line);cursor:pointer;padding:2px 0}
.pick button[hidden]{display:none}
.swapped{margin:-6px 0 10px;font-size:.88rem;color:var(--muted)}
.seg{display:inline-flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
.seg button{font:500 .9rem var(--sans);color:var(--ink);background:var(--card);border:0;padding:6px 14px;cursor:pointer}
.seg button[aria-pressed="true"]{background:var(--ink);color:var(--page)}
.seg button:focus-visible{outline:3px solid var(--focus);outline-offset:-3px}
.panelwrap{overflow-x:auto;border-radius:8px}
.panelwrap svg{display:block;width:100%;min-width:760px;height:auto}
svg .bay{cursor:pointer;outline:none}
svg .bay .hit{fill:transparent;stroke:transparent;stroke-width:3;transition:fill .15s}
svg .bay:hover .hit{stroke:rgba(255,255,255,.7)}
svg .bay.warn .hit{fill:rgba(255,173,31,.22);stroke:var(--led-amber)}
svg .bay.crit .hit{fill:rgba(255,74,61,.3);stroke:var(--led-red)}
svg .bay.sel .hit,svg .bay:focus-visible .hit{stroke:var(--focus);stroke-width:7}
svg .lbl{fill:#fff;font-family:var(--cond);font-weight:600;paint-order:stroke;stroke:rgba(0,0,0,.75);stroke-linejoin:round}
svg .lbl.sub{font-weight:500;fill:#d6dbe0}
.led{fill:var(--led-off)}
.led.green{fill:var(--led-green);filter:url(#glow)}
.led.green-blink{fill:var(--led-green);filter:url(#glow);animation:blink 1s steps(2) infinite}
.led.amber{fill:var(--led-amber);filter:url(#glow)}
.led.amber-blink{fill:var(--led-amber);filter:url(#glow);animation:blink 1s steps(2) infinite}
.led.amber-green{fill:var(--led-amber);filter:url(#glow);animation:ag 1s steps(1) infinite}
.led.red-blink{fill:var(--led-red);filter:url(#glow);animation:blink 1s steps(2) infinite}
@keyframes blink{50%{opacity:.15}}
@keyframes ag{0%{fill:var(--led-amber)}50%{fill:var(--led-green)}}
@media (prefers-reduced-motion:reduce){.led{animation:none!important}}
.legend{display:flex;gap:6px 18px;flex-wrap:wrap;font-size:.85rem;color:var(--muted);margin:10px 0 24px}
.legend span{display:inline-flex;align-items:center;gap:6px}
.legend svg{width:12px;height:12px}
.unplaced{margin:-12px 0 22px;font-size:.9rem}
.chip{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line);border-radius:6px;padding:3px 9px;margin:4px 6px 0 0;background:var(--card);cursor:pointer;font:inherit;color:inherit}

.grid2{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(0,1fr);gap:22px;align-items:start}
@media (max-width:860px){.grid2{grid-template-columns:1fr}}
section{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px 20px}
h2{font:600 1.1rem/1.3 var(--sans);margin:0 0 12px}
.detail-head{display:flex;gap:16px;align-items:center;margin-bottom:14px}
.detail-head .big{font:600 2.6rem/1 var(--cond);white-space:nowrap}
.detail-head .big small{font-size:.45em;color:var(--muted);display:block;font-weight:500}
.detail-head .sub{color:var(--muted);font-size:.92rem}
dl.kv{display:grid;grid-template-columns:auto 1fr;gap:6px 18px;margin:0}
dl.kv dt{color:var(--muted)} dl.kv dd{margin:0;overflow-wrap:anywhere}
.meter{height:8px;border-radius:4px;background:var(--line);position:relative;margin-top:5px;max-width:260px}
.meter i{position:absolute;inset:0 auto 0 0;border-radius:4px;background:var(--ok)}
.meter i.warn{background:var(--warn)}
.meter b{position:absolute;top:-3px;bottom:-3px;width:2px;background:var(--muted)}
.notes{margin:14px 0 0;padding:10px 12px;border-radius:8px;border-left:4px solid var(--warn);background:color-mix(in srgb,var(--warn) 12%,transparent)}
.notes.crit{border-color:var(--crit);background:color-mix(in srgb,var(--crit) 12%,transparent)}
.notes p{margin:0}
.vol{padding:12px 0;border-top:1px solid var(--line)} .vol:first-child{border-top:0;padding-top:0}
.vol-top{display:flex;justify-content:space-between;gap:10px;align-items:baseline}
.raid{font:600 .85rem/1 var(--cond);padding:3px 7px;border-radius:4px;background:var(--ink);color:var(--page);margin-right:8px}
.mini{margin-top:9px;max-width:300px}
.mini svg{display:block;width:100%;height:auto}
.muted{color:var(--muted)}
.ctrl{margin-top:16px;padding-top:14px;border-top:1px solid var(--line);font-size:.92rem}
.tablewrap{overflow-x:auto;margin-top:22px}
table{border-collapse:collapse;width:100%;font-size:.92rem;min-width:760px}
th{font-weight:600;text-align:left;color:var(--muted);padding:6px 10px;border-bottom:1px solid var(--line)}
td{white-space:nowrap;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:middle}
tr[data-i]{cursor:pointer} tr[data-i]:hover td{background:color-mix(in srgb,var(--ink) 5%,transparent)}
tr.sel td{background:color-mix(in srgb,var(--focus) 12%,transparent)}
td .meter{margin:0;width:90px}
.num-r{text-align:right;font-variant-numeric:tabular-nums}
footer{margin-top:22px;color:var(--muted);font-size:.85rem}
.stale{color:var(--crit)}
</style>
</head>
<body>
<main>
  <header>
    <div><h1 id="title"></h1><dl class="facts" id="facts"></dl></div>
    <div class="verdict" id="verdict"></div>
  </header>

  <div class="panelbar">
    <p id="chassis"></p>
    <div class="pick" id="pick">
      <label for="modelpick">Server model</label>
      <select id="modelpick"></select>
      <button type="button" id="modelreset" hidden>Back to detected</button>
    </div>
    <div class="seg" id="viewseg" role="group" aria-label="Front panel view"></div>
  </div>
  <div class="panelwrap" id="panel"></div>
  <p class="swapped" id="swapped"></p>
  <div class="legend" id="legend"></div>
  <div class="unplaced" id="unplaced"></div>

  <div class="grid2">
    <section id="detail" aria-live="polite"></section>
    <section><h2>Logical drives</h2><div id="vols"></div><div class="ctrl" id="ctrls"></div></section>
  </div>
  <div class="tablewrap"><table id="table"></table></div>
  <footer id="foot"></footer>
</main>
<script>
let DATA = __DATA__;
const LIVE = __LIVE__, INTERVAL = __INTERVAL__;
let PANELS = DATA.panels || {[DATA.panel.id]: DATA.panel};
const DETECTED = DATA.panel.id;
const PHOTOS = {};                       // pictures are embedded once and kept across live refreshes
Object.entries(PANELS).forEach(([k, p]) => { if (p.photo) PHOTOS[k] = p.photo; });
let panelId = DETECTED;
const cur = () => PANELS[panelId] || PANELS[DETECTED];
const curPhoto = () => PHOTOS[panelId];
let sel = null, view = "photo";
try { const v = localStorage.getItem("ilo-drives-view"); if (v === "diagram" || v === "photo") view = v; } catch (e) {}
try { const m = localStorage.getItem("ilo-drives-model"); if (m && PANELS[m]) panelId = m; } catch (e) {}
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const LABEL = {ok:"Healthy", warn:"Needs attention", crit:"Failed"};
const LEDTXT = {"green":"Solid green: member of a logical drive", "green-blink":"Flashing green: rebuilding or migrating",
  "amber-green":"Flashing amber/green: predicted to fail, in a logical drive", "amber-blink":"Flashing amber: predicted to fail, not configured",
  "amber":"Solid amber: failed", "off":"Off: not configured by the controller (spare or unassigned)"};

function size(b){ if(!b) return "–"; if(b>=1e12) return (b/1e12).toFixed(1).replace(/\.0$/,"")+" TB"; return Math.round(b/1e9)+" GB"; }
function kind(d){ const p=[d.media, d.protocol]; if(d.rpm) p.push((d.rpm/1000).toFixed(1).replace(/\.0$/,"")+"k rpm"); return p.filter(Boolean).join(" "); }
function where(d){ return d.box!=null ? `Box ${d.box}, bay ${d.bay}` : (d.location || "?"); }
function meter(pct, lvl, mark){ pct=Math.max(0,Math.min(100,pct));
  return `<div class="meter"><i class="${lvl}" style="width:${pct}%"></i>${mark!=null?`<b style="left:${mark}%"></b>`:""}</div>`; }
function tempBar(d){ return d.temp_c==null ? "" : meter(d.temp_c/70*100, d.temp_c>=55?"warn":"ok", 55/70*100); }
function lifeBar(d){ return d.life_left==null ? "" : meter(d.life_left, d.life_left<=10?"warn":"ok"); }
const pts = a => a.map(p=>p.join(",")).join(" ");
const rectPts = r => [[r[0],r[1]],[r[2],r[1]],[r[2],r[3]],[r[0],r[3]]];

const DEFS = `<defs><filter id="glow" x="-200%" y="-200%" width="500%" height="500%"><feGaussianBlur stdDeviation="2.2" result="b"/>
  <feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
  <pattern id="vent" width="14" height="10" patternUnits="userSpaceOnUse"><rect x="1" y="2" width="11" height="5" rx="1.5" fill="#0b0d0f"/></pattern>
  <pattern id="grille" width="7" height="9" patternUnits="userSpaceOnUse"><rect x="1" y="1" width="4" height="6" rx="1" fill="#0b0d0f"/></pattern></defs>`;

function systemLeds(P, at){
  const s = DATA.system, h = (s.health||"").toLowerCase();
  const health = h==="critical" ? "red-blink" : h==="warning" ? "amber-blink" : "green";
  const power = (s.power||"").toLowerCase()==="on" ? "green" : "amber";
  const r = at===P.leds ? 7 : 6;
  return ["health","power"].filter(k=>at[k]).map(k =>
    `<circle class="led ${k==="health"?health:power}" cx="${at[k][0]}" cy="${at[k][1]}" r="${r}"><title>${k==="health"?"System health: "+esc(s.health||"unknown"):"Power: "+esc(s.power||"unknown")}</title></circle>`).join("");
}

function diagramParts(P){
  return P.parts.map(p => {
    const [x0,y0,x1,y1] = p.rect, w=x1-x0, h=y1-y0;
    if(p.type==="ear"){
      const right = p.side==="right";
      return `<rect x="${x0}" y="${y0}" width="${w}" height="${h}" rx="6" fill="#23272b"/>` +
        (right ? DATA.system.model.replace(/^ProLiant /,"").split(" ").map((t,k,a)=>
                   `<text x="${x0+w/2}" y="${y1-24-(a.length-1-k)*18}" text-anchor="middle" class="lbl sub" font-size="15">${esc(t)}</text>`).join("") : "");
    }
    if(p.type==="blank") return `<rect x="${x0}" y="${y0}" width="${w}" height="${h}" rx="3" fill="#2a2e33"/>
      <rect x="${x0+20}" y="${y0+h*.3}" width="${w-40}" height="${h*.4}" fill="url(#vent)"/>`;
    if(p.type==="module") return `<rect x="${x0}" y="${y0}" width="${w}" height="${h}" rx="3" fill="#2a2e33"/>` +
      (p.ports||[]).map(q=>`<rect x="${q.rect[0]}" y="${q.rect[1]}" width="${q.rect[2]-q.rect[0]}" height="${q.rect[3]-q.rect[1]}" rx="3" fill="#15181b" stroke="#4a5057"/>
        <text x="${(q.rect[0]+q.rect[2])/2}" y="${q.rect[3]+16}" text-anchor="middle" class="lbl sub" font-size="13">${esc(q.label)}</text>`).join("");
    return "";
  }).join("");
}

function emptyBoxes(P){
  if(!P.box_blank_label) return "";
  const boxes = {};
  P.bays.forEach(b => { (boxes[b.box] ||= []).push(b); });
  return Object.entries(boxes).filter(([box]) => !P.boxes_present.includes(+box)).map(([box, bs]) => {
    const x0=Math.min(...bs.map(b=>b.rect[0])), x1=Math.max(...bs.map(b=>b.rect[2])), y0=bs[0].rect[1], y1=bs[0].rect[3];
    return `<rect x="${x0}" y="${y0}" width="${x1-x0}" height="${y1-y0}" rx="3" fill="#2a2e33"/>
      <rect x="${x0+20}" y="${y0+40}" width="${x1-x0-40}" height="${(y1-y0)*.35}" fill="url(#vent)"/>
      <text x="${(x0+x1)/2}" y="${y1-30}" text-anchor="middle" class="lbl sub" font-size="15">${esc(P.box_blank_label.replace("{box}",box))}</text>`;
  }).join("");
}

function bayDiagram(b, d){
  const [x0,y0,x1,y1] = b.rect, w=x1-x0, h=y1-y0, vertical = h>w;
  let g = `<rect x="${x0}" y="${y0}" width="${w}" height="${h}" rx="3" fill="${d?"#2c3035":"#202326"}" stroke="#41464c"/>`;
  if(vertical){
    g += `<rect x="${x0+w*.15}" y="${y0+h*.12}" width="${w*.7}" height="${h*.22}" fill="url(#grille)"/>`;
  } else {
    g += `<rect x="${x0+w*.03}" y="${y0+h*.12}" width="${w*.13}" height="${h*.76}" rx="3" fill="#1b1e21" stroke="#3a3f45"/>
          <rect x="${x0+w*.79}" y="${y0+h*.35}" width="${w*.13}" height="${h*.5}" fill="url(#grille)"/>`;
  }
  if(!d) return g + (vertical ? "" : `<text x="${x0+w*.25}" y="${y0+h*.58}" class="lbl sub" font-size="${h*.2}">Empty</text>`);
  if(vertical){
    g += `<text transform="translate(${x0+w*.62},${y1-12}) rotate(-90)" class="lbl" font-size="${w*.42}">${b.bay}  ${esc(size(d.capacity_bytes))}</text>`;
  } else {
    g += `<text x="${x0+w*.22}" y="${y0+h*.42}" class="lbl" font-size="${h*.3}">${b.bay}<tspan class="lbl sub" font-size="${h*.18}" dx="10">${esc(size(d.capacity_bytes))} ${esc(d.media||"")}</tspan></text>
          <text x="${x0+w*.22}" y="${y0+h*.72}" class="lbl sub" font-size="${h*.17}">${esc(d.model)}</text>`;
  }
  return g;
}

function bayPhoto(q, b, d){
  if(!d) return "";
  const f = q.size;
  return `<text x="${q.label[0]}" y="${q.label[1]-f*.02}" class="lbl" font-size="${f*.34}" stroke-width="${f*.06}">${b.bay}<tspan class="lbl sub" font-size="${f*.2}" dx="${f*.12}">${esc(size(d.capacity_bytes))}</tspan></text>
    <text x="${q.label[0]}" y="${q.label[1]+f*.26}" class="lbl sub" font-size="${f*.17}" stroke-width="${f*.05}">${esc(d.media||"")} ${d.rpm?esc((d.rpm/1000).toFixed(1).replace(/\.0$/,""))+"k":""}</text>`;
}

function boxLabels(P, ph){
  const seen = {}; let s = "";
  P.bays.forEach(b => {
    const [x0,y0,x1,y1] = b.rect;
    if(b.bay!==1 || seen[b.box] || (b.optional && b.drive==null)) return;
    if((y1-y0)>(x1-x0)){                       // SFF boxes sit side by side: label above the box
      if(ph || (P.box_blank_label && !P.boxes_present.includes(b.box))) return;
      const same = P.bays.filter(o=>o.box===b.box), right = Math.max(...same.map(o=>o.rect[2]));
      seen[b.box] = 1;
      s += `<text x="${(x0+right)/2}" y="${y0-9}" text-anchor="middle" class="lbl sub" font-size="17" stroke-width="3">Box ${b.box}</text>`;
      return;
    }
    const q = ph ? ph.bays[b.box+":"+b.bay] : null;
    if(ph && !q) return;
    seen[b.box] = 1;
    const pt = ph ? q.edge : [x0-8, (y0+y1)/2], f = (ph ? q.size : (y1-y0))*.19;
    s += `<text transform="translate(${pt[0]},${pt[1]}) rotate(-90)" text-anchor="middle" class="lbl sub" font-size="${f}" stroke-width="${f*.22}">Box ${b.box}</text>`;
  });
  return s;
}

function panelSVG(opts={}){
  const P = cur(), ph = (!opts.mini && view==="photo") ? curPhoto() : null, photo = !!ph;
  const W = photo ? ph.w : P.W, H = photo ? ph.h : P.H;
  let s = `<svg viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg" ${opts.mini?'aria-hidden="true"':'role="group" aria-label="Front panel of '+esc(P.title)+'"'}>${opts.mini?"":DEFS}`;
  if(opts.mini){
    const shown = P.bays.filter(b => !(b.optional && b.drive==null) && !(P.box_blank_label && !P.boxes_present.includes(b.box)));
    const bx0=Math.min(...shown.map(b=>b.rect[0]))-10, by0=Math.min(...shown.map(b=>b.rect[1]))-10;
    const bx1=Math.max(...shown.map(b=>b.rect[2]))+10, by1=Math.max(...shown.map(b=>b.rect[3]))+10;
    s = `<svg viewBox="${bx0} ${by0} ${bx1-bx0} ${by1-by0}" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
      <rect x="${bx0}" y="${by0}" width="${bx1-bx0}" height="${by1-by0}" rx="12" fill="var(--line)" opacity=".35"/>`;
    shown.forEach(b => {
      const on = b.drive!=null && opts.members.includes(b.drive), d = b.drive!=null ? DATA.drives[b.drive] : null;
      const fill = on ? (d.level==="ok" ? "var(--ink)" : `var(--${d.level})`) : "var(--line)";
      s += `<rect x="${b.rect[0]+4}" y="${b.rect[1]+4}" width="${b.rect[2]-b.rect[0]-8}" height="${b.rect[3]-b.rect[1]-8}" rx="6" fill="${fill}"/>`; });
    return s + "</svg>";
  }
  s += photo ? `<image href="${ph.src}" x="0" y="0" width="${W}" height="${H}"/>`
             : `<rect x="0" y="0" width="${W}" height="${H}" rx="8" fill="var(--steel)"/>` + diagramParts(P) + emptyBoxes(P);
  P.bays.forEach(b => {
    const i = b.drive, d = i!=null ? DATA.drives[i] : null;
    if(b.optional && !d) return;
    if(!photo && P.box_blank_label && !P.boxes_present.includes(b.box)) return;
    const q = photo ? ph.bays[b.box+":"+b.bay] : null;
    if(photo && !q) return;
    const poly = photo ? q.quad : rectPts(b.rect);
    const led = photo ? q.led : b.led_at, r = photo ? Math.max(4, q.size*.07) : Math.min(b.rect[3]-b.rect[1], b.rect[2]-b.rect[0])*.09;
    const cls = ["bay", d ? d.level : "empty", sel===i && d ? "sel" : ""].join(" ");
    const tip = d ? `${where(d)}: ${d.model}, ${size(d.capacity_bytes)}, ${LABEL[d.level]}` : `Box ${b.box}, bay ${b.bay}: empty`;
    s += `<g class="${cls}" ${d?`data-i="${i}" tabindex="0" role="button" aria-pressed="${sel===i}"`:""} aria-label="${esc(tip)}"><title>${esc(tip)}</title>
      ${photo ? "" : bayDiagram(b, d)}
      <polygon class="hit" points="${pts(poly)}"/>
      ${photo ? bayPhoto(q, b, d) : ""}
      <circle class="led ${d ? d.led : "off"}" cx="${led[0]}" cy="${led[1]}" r="${r}"/></g>`;
  });
  s += boxLabels(P, ph) + systemLeds(P, photo ? ph.leds : P.leds);
  return s + "</svg>";
}

function renderPicker(){
  const lib = DATA.library || [], groups = new Map();
  lib.forEach(r => { const g = r.u===1 ? "1U rack" : r.u===2 ? "2U rack" : "Other";
    if(!groups.has(g)) groups.set(g, []); groups.get(g).push(r); });
  $("pick").hidden = lib.length < 2;
  $("modelpick").innerHTML = [...groups].map(([g, rs]) => `<optgroup label="${esc(g)}">` + rs.map(r =>
    `<option value="${esc(r.id)}"${r.id===panelId?" selected":""}>${esc(r.title)}${
      r.id===DETECTED ? " — detected" : ""}${PHOTOS[r.id] ? "" : " (diagram only)"}</option>`).join("") +
    `</optgroup>`).join("");
  $("modelpick").onchange = e => {
    panelId = e.target.value; sel = null;
    try { localStorage.setItem("ilo-drives-model", panelId); } catch (err) {}
    render();
  };
  const reset = $("modelreset");
  reset.hidden = panelId === DETECTED;
  reset.onclick = () => { panelId = DETECTED; sel = null;
    try { localStorage.removeItem("ilo-drives-model"); } catch (err) {} render(); };
}

function render(){
  const s = DATA.system, drives = DATA.drives, P = cur();
  document.title = (s.hostname || DATA.host) + " drives";
  $("title").textContent = s.hostname || DATA.host;
  $("facts").innerHTML = [["Model", s.model], ["Serial", s.serial], ["iLO", s.ilo], ["Power", s.power]]
    .filter(x=>x[1]).map(([k,v])=>`<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join("");
  const bad = drives.filter(d=>d.level!=="ok").length, raw = drives.reduce((a,d)=>a+(d.capacity_bytes||0),0);
  $("verdict").innerHTML = `<i class="dot ${DATA.overall}"></i><div><strong>${LABEL[DATA.overall]}</strong>
    <span>${drives.length} drives, ${size(raw)} raw${bad?`, ${bad} need${bad==1?"s":""} attention`:""}</span></div>`;

  $("chassis").textContent = `${P.title} front panel (${P.reason})`;
  renderPicker();
  const shown = P.bays.filter(b => b.drive!=null).length;
  $("swapped").textContent = panelId===DETECTED ? "" :
    `Showing this server's ${drives.length} drives on a ${P.title}: ${shown} land in a front bay, ` +
    `${drives.length-shown} do not fit this chassis.`;
  $("viewseg").innerHTML = curPhoto() ? ["photo","diagram"].map(v=>`<button data-v="${v}" aria-pressed="${view===v}">${v==="photo"?"Photo":"Diagram"}</button>`).join("") : "";
  $("viewseg").querySelectorAll("button").forEach(b => b.onclick = () => { view=b.dataset.v; try{localStorage.setItem("ilo-drives-view",view)}catch(e){} render(); });
  $("panel").innerHTML = panelSVG();
  $("panel").querySelectorAll("g[data-i]").forEach(g => {
    g.onclick = () => select(+g.dataset.i);
    g.onkeydown = e => { if(e.key==="Enter"||e.key===" "){ e.preventDefault(); select(+g.dataset.i); } };
  });
  const usedLeds = [...new Set(drives.map(d=>d.led))];
  $("legend").innerHTML = usedLeds.map(l=>`<span><svg viewBox="0 0 12 12"><circle class="led ${l}" cx="6" cy="6" r="5"/></svg>${esc(LEDTXT[l]||l)}</span>`).join("") +
    `<span>Drive LEDs follow HPE's Smart Carrier status LED; amber outlines mark drives that need attention.</span>`;
  $("unplaced").innerHTML = P.unplaced.length ? `<span class="muted">Not on the front panel (rear, midplane or internal): </span>` +
    P.unplaced.map(i=>{const d=drives[i]; return `<button class="chip" data-i="${i}"><i class="dot ${d.level}"></i>${esc(where(d))}, ${esc(size(d.capacity_bytes))}</button>`;}).join("") : "";
  $("unplaced").querySelectorAll("button").forEach(b => b.onclick = () => select(+b.dataset.i));

  renderDetail(); renderVolumes(); renderTable();
  $("foot").innerHTML = `Collected from iLO at ${new Date(DATA.collected).toLocaleString()}` + (LIVE?`, refreshing every ${INTERVAL} s`:"") +
    (DATA.poll_error?` <span class="stale">Last refresh failed: ${esc(DATA.poll_error)}</span>`:"");
}

function select(i){ sel = i; render(); }

function renderDetail(){
  const box = $("detail");
  if(sel==null){ const f = DATA.drives.findIndex(d=>d.level!=="ok"); if(f>=0) sel=f; }
  if(sel==null){ box.innerHTML = `<h2>Drive details</h2><p class="muted">Select a bay on the front panel or a row in the table.</p>`; return; }
  const d = DATA.drives[sel], lvl = d.level;
  const rows = [
    ["Location", esc(where(d)) + (d.port?` <span class="muted">(port ${esc(d.port)})</span>`:"")],
    ["Serial", esc(d.serial)], ["Firmware", esc(d.firmware)],
    ["Interface", esc([kind(d), d.speed_gbps?d.speed_gbps+" Gb/s":""].filter(Boolean).join(", "))],
    ["Health", `${esc(d.health||"Unknown")} (${esc(d.state||"")})`],
    ["Drive LED", esc(LEDTXT[d.led]||d.led)],
    ["Role", esc(d.volumes.length ? d.volumes.join(", ") : (d.use||"Unassigned"))],
    ["Temperature", d.temp_c!=null ? `${d.temp_c} °C${tempBar(d)}` : null],
    ["Powered on", d.power_on_hours!=null ? `${d.power_on_hours.toLocaleString()} h (${(d.power_on_hours/8766).toFixed(1)} years)` : null],
    ["SSD life left", d.life_left!=null ? `${d.life_left}%${lifeBar(d)}` : null],
    ["Encrypted", d.encrypted==null?null:(d.encrypted?"Yes":"No")],
    ["Controller", esc(d.controller)],
  ].filter(r=>r[1]);
  box.innerHTML = `<h2>Drive details</h2>
    <div class="detail-head"><span class="big"><small>Box ${esc(d.box??"?")}</small>Bay ${esc(d.bay??"?")}</span>
      <div><div style="font-weight:600">${size(d.capacity_bytes)} ${esc(d.model)}</div>
      <div class="sub"><i class="dot ${lvl}" style="margin-right:6px"></i>${LABEL[lvl]}</div></div></div>
    <dl class="kv">${rows.map(([k,v])=>`<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>
    ${d.notes.length?`<div class="notes ${lvl}">${d.notes.map(n=>`<p>${esc(n)}</p>`).join("")}</div>`:""}`;
}

function renderVolumes(){
  const v = DATA.volumes;
  $("vols").innerHTML = v.length ? v.map(x => {
    const raid = x.raid!=null ? (/^\d/.test(x.raid)?"RAID "+x.raid:x.raid) : "";
    return `<div class="vol"><div class="vol-top"><div>${raid?`<span class="raid">${esc(raid)}</span>`:""}<strong style="font-weight:600">${esc(x.name)}</strong></div>
      <span>${size(x.capacity_bytes)}</span></div>
      <div class="muted" style="font-size:.88rem;margin-top:4px"><i class="dot ${x.level}" style="margin-right:6px"></i>${esc(x.health||"Unknown")}, ${x.members.length} drives: ${x.members.map(i=>esc(where(DATA.drives[i]))).join("; ")}</div>
      <div class="mini">${panelSVG({mini:true, members:x.members})}</div></div>`;
  }).join("") : `<p class="muted">iLO reported no logical drives. The drives may be in HBA (pass-through) mode.</p>`;
  const un = DATA.drives.filter(d=>!d.volumes.length);
  if(v.length && un.length) $("vols").innerHTML += `<p class="muted" style="margin:12px 0 0">Not in a logical drive: ${un.map(d=>esc(where(d))+(d.use&&d.use!=="Data"?" ("+esc(d.use)+")":"")).join("; ")}</p>`;
  $("ctrls").innerHTML = DATA.controllers.map(c => `<div><i class="dot ${c.level}" style="margin-right:6px"></i><strong style="font-weight:600">${esc(c.name)}</strong>
    <span class="muted">${[c.location, c.firmware?"firmware "+c.firmware:"", c.cache_mib?(c.cache_mib/1024)+" GB cache":""].filter(Boolean).map(esc).join(", ")}</span></div>`).join("");
}

function renderTable(){
  const order = DATA.drives.map((d,i)=>i).sort((a,b)=>{const A=DATA.drives[a],B=DATA.drives[b]; return (A.box??99)-(B.box??99)||(A.bay??99)-(B.bay??99);});
  $("table").innerHTML = `<thead><tr><th>Box</th><th>Bay</th><th>Model</th><th>Serial</th><th class="num-r">Size</th><th>Type</th>
    <th>Status</th><th>Temp</th><th class="num-r">Power-on</th><th>SSD life</th></tr></thead><tbody>` +
    order.map(i => { const d = DATA.drives[i];
      return `<tr data-i="${i}" class="${sel===i?"sel":""}"><td>${esc(d.box??"?")}</td><td>${esc(d.bay??"?")}</td><td>${esc(d.model)}</td><td>${esc(d.serial)}</td>
      <td class="num-r">${size(d.capacity_bytes)}</td><td>${esc(kind(d))}</td><td><i class="dot ${d.level}" style="margin-right:6px"></i>${esc(d.health||"?")}</td>
      <td>${d.temp_c!=null?`<div style="display:flex;gap:8px;align-items:center">${d.temp_c}°${tempBar(d)}</div>`:"–"}</td>
      <td class="num-r">${d.power_on_hours!=null?(d.power_on_hours/8766).toFixed(1)+" y":"–"}</td>
      <td>${d.life_left!=null?`<div style="display:flex;gap:8px;align-items:center">${d.life_left}%${lifeBar(d)}</div>`:"–"}</td></tr>`;
    }).join("") + "</tbody>";
  $("table").querySelectorAll("tr[data-i]").forEach(r => r.onclick = () => select(+r.dataset.i));
}

render();
if(LIVE) setInterval(async () => {
  try { const r = await fetch("/api/data", {cache:"no-store"});
        if(r.ok){ DATA = await r.json();
          PANELS = DATA.panels || {[DATA.panel.id]: DATA.panel};
          Object.entries(PHOTOS).forEach(([k, p]) => { if(PANELS[k]) PANELS[k].photo = p; });
          if(!PANELS[panelId]) panelId = DATA.panel.id;
          render(); } }
  catch(e){ $("foot").innerHTML += ' <span class="stale">Dashboard server unreachable.</span>'; }
}, INTERVAL*1000);
</script>
</body>
</html>
"""

if __name__ == "__main__":
    main()
