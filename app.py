import os
import os
if not os.environ.get("VERCEL"):
    import eventlet
    eventlet.monkey_patch()  # ต้องอยู่บรรทัดแรกสุด ไม่งั้นการดึง tile จากเน็ตจะบล็อกทั้งเซิร์ฟเวอร์

"""
Rescue Command Console - สถานีแม่ (BASE) สำหรับ Raspberry Pi 5 / macOS
================================================================
รับตำแหน่งและ telemetry จากหน่วยลูก (ESP32 + LoRa) ผ่าน lora_gateway.py
แล้วแสดงผลบนคอนโซลแผนที่ + เรดาร์แบบเรียลไทม์

แหล่งข้อมูลที่รองรับ:
1. LoRa  - หน่วยลูกส่งผ่านคลื่นวิทยุ -> lora_gateway.py -> POST /api/location
2. เบราว์เซอร์ - มือถือที่เปิดหน้าเว็บนี้ ส่งพิกัดตัวเองเข้ามา (ใช้ทดสอบ/เสริม)

รัน:  python app.py
"""

from flask import Flask, request, jsonify, render_template, send_file, Response
from flask_socketio import SocketIO
from datetime import datetime, timezone
import json
import os
import time
import csv
import io
import threading
import requests

app = Flask(__name__, template_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'templates'), static_folder=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static'))
app.config["SECRET_KEY"] = "rescue-console-secret"
# ปิดแคชเทมเพลต/ไฟล์สแตติก เพื่อให้แก้ index.html หรือ style.css แล้วเห็นผลทันทีตอนรีเฟรช
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
socketio = SocketIO(app, async_mode='threading' if os.environ.get('VERCEL') else None, cors_allowed_origins="*")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(BASE_DIR, "state.json")
TILE_CACHE_DIR = os.path.join(BASE_DIR, "tile_cache")
BLANK_TILE = os.path.join(BASE_DIR, "static", "blank_tile.png")
os.makedirs(TILE_CACHE_DIR, exist_ok=True)

# แหล่ง tile แผนที่ - ลองแหล่งหลักก่อน ถ้าไม่ได้ค่อยลองสำรอง
TILE_SOURCES = [
    "https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png",
    "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",
]
SUBDOMAINS = ["a", "b", "c"]
TILE_FETCH_TIMEOUT = 6

MAX_TRACK_POINTS = 800
STALE_SECONDS = 45          # ไม่ได้ยินเสียงจากหน่วยเกินเท่านี้ = ถือว่าขาดการติดต่อ
COLORS = ["#4FA8FF", "#34D399", "#F59E0B", "#C084FC", "#22D3EE",
          "#FB7185", "#A3E635", "#FB923C", "#818CF8", "#2DD4BF"]


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def color_for(user_id: str) -> str:
    return COLORS[sum(ord(c) for c in user_id) % len(COLORS)]


def default_state():
    """ค่าเริ่มต้นของระบบ (ต้องเป็นค่าว่าง ไม่มีหมุดปลอมหรือหมุดเริ่มต้น)"""
    return {
        "users": {},        # ว่างไว้ เพื่อให้หมุดขึ้นเฉพาะจากฮาร์ดแวร์จริงเท่านั้น
        "waypoints": [],
        "mission": {"name": "ภารกิจใหม่", "started_at": now_iso()},
        "events": [],
    }


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            base = default_state()
            base.update(data)
            return base
        except (json.JSONDecodeError, OSError):
            pass
    return default_state()


state = load_state()


def save_state():
    try:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)   # เขียนแบบ atomic กันไฟล์พังตอนไฟดับกลางคัน
    except OSError as e:
        print(f"[state] บันทึกไม่สำเร็จ: {e}")


def log_event(kind, text, user_id=None):
    """บันทึกเหตุการณ์สำคัญไว้ทำรายงานหลังภารกิจ"""
    ev = {
        "id": str(int(time.time() * 1000)),
        "kind": kind,            # sos | sos_clear | lost | waypoint | join | note
        "text": text,
        "user_id": user_id,
        "timestamp": now_iso(),
    }
    state["events"].append(ev)
    state["events"] = state["events"][-500:]
    socketio.emit("event_logged", ev)
    return ev


def num(v):
    """แปลงเป็นตัวเลข ถ้าแปลงไม่ได้คืน None"""
    try:
        if v is None or v == "":
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ หน้าเว็บ ---

@app.route("/")
def index():
    return render_template("index.html", stale_seconds=STALE_SECONDS)


# ------------------------------------------------------------- ตำแหน่ง/telemetry ---

@app.route("/api/location", methods=["POST"])
def receive_location():
    """
    รับตำแหน่ง + telemetry จากหน่วยลูก
    """
    data = request.get_json(force=True, silent=True)
    if not data or "user_id" not in data:
        return jsonify({"error": "ต้องมี user_id"}), 400

    lat, lon = num(data.get("lat")), num(data.get("lon"))
    if lat is None or lon is None:
        return jsonify({"error": "ต้องมี lat และ lon ที่เป็นตัวเลข"}), 400

    # ตรวจสอบพิกัด: ถ้าเป็น 0,0 (GPS ค้นหาสัญญาณอยู่) หรือพิกัดหลุดขอบโลก ปฏิเสธทันที
    if (lat == 0.0 and lon == 0.0) or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return jsonify({"error": "พิกัดอยู่นอกช่วง หรือ GPS ยังล็อกพิกัดไม่ได้ (0,0)"}), 400

    uid = str(data["user_id"])
    existing = state["users"].get(uid, {})
    is_new = not existing
    track = existing.get("track", [])

    point = {
        "lat": lat, "lon": lon,
        "alt": num(data.get("alt")),
        "speed": num(data.get("speed")),
        "timestamp": data.get("timestamp") or now_iso(),
    }
    track.append(point)
    track = track[-MAX_TRACK_POINTS:]

    sos_flag = bool(data.get("sos", existing.get("sos", False)))
    was_sos = bool(existing.get("sos", False))

    user = {
        "user_id": uid,
        "name": data.get("name") or existing.get("name") or uid,
        "role": data.get("role") or existing.get("role") or "field",
        "vehicle": data.get("vehicle") or existing.get("vehicle") or "ground",
        "color": existing.get("color") or color_for(uid),
        "link": data.get("link") or existing.get("link") or "browser",
        "lat": lat, "lon": lon,
        "alt": point["alt"],
        "speed": point["speed"],
        "heading": num(data.get("heading")),
        "accuracy": num(data.get("accuracy")),
        "battery": num(data.get("battery")),
        "rssi": num(data.get("rssi")),
        "snr": num(data.get("snr")),
        "sats": num(data.get("sats")),
        "sos": sos_flag,
        "sos_ack": existing.get("sos_ack", False) if sos_flag else False,
        "seq": data.get("seq"),
        "last_update": point["timestamp"],
        "server_time": now_iso(),
        "track": track,
    }
    state["users"][uid] = user
    save_state()

    if is_new:
        log_event("join", f"{user['name']} เข้าร่วมภารกิจ", uid)
    if sos_flag and not was_sos:
        log_event("sos", f"{user['name']} ส่งสัญญาณขอความช่วยเหลือ", uid)
        socketio.emit("sos_raised", user)
    elif was_sos and not sos_flag:
        log_event("sos_clear", f"{user['name']} ยกเลิกสัญญาณขอความช่วยเหลือ", uid)

    socketio.emit("user_update", user)
    return jsonify({"status": "ok"})


@app.route("/api/users")
def get_users():
    return jsonify(list(state["users"].values()))


@app.route("/api/users/<user_id>", methods=["DELETE"])
def remove_user(user_id):
    u = state["users"].pop(user_id, None)
    if u:
        log_event("note", f"{u['name']} ถูกนำออกจากรายชื่อ", user_id)
    save_state()
    socketio.emit("user_removed", {"user_id": user_id})
    return jsonify({"status": "removed"})


@app.route("/api/users/<user_id>/sos", methods=["POST"])
def set_sos(user_id):
    u = state["users"].get(user_id)
    if not u:
        return jsonify({"error": "ไม่พบหน่วยนี้"}), 404
    data = request.get_json(force=True, silent=True) or {}
    u["sos"] = bool(data.get("sos", False))
    if not u["sos"]:
        u["sos_ack"] = False
        log_event("sos_clear", f"{u['name']} ยกเลิกสัญญาณขอความช่วยเหลือ", user_id)
    else:
        log_event("sos", f"{u['name']} ถูกตั้งสถานะขอความช่วยเหลือจากคอนโซล", user_id)
        socketio.emit("sos_raised", u)
    save_state()
    socketio.emit("user_update", u)
    return jsonify({"status": "ok", "sos": u["sos"]})


@app.route("/api/users/<user_id>/ack", methods=["POST"])
def ack_sos(user_id):
    u = state["users"].get(user_id)
    if not u:
        return jsonify({"error": "ไม่พบหน่วยนี้"}), 404
    u["sos_ack"] = True
    log_event("note", f"รับทราบสัญญาณจาก {u['name']} แล้ว", user_id)
    save_state()
    socketio.emit("user_update", u)
    return jsonify({"status": "acknowledged"})


# ---------------------------------------------------------------- waypoints ---

@app.route("/api/waypoints", methods=["GET", "POST"])
def waypoints():
    if request.method == "POST":
        data = request.get_json(force=True, silent=True) or {}
        lat, lon = num(data.get("lat")), num(data.get("lon"))
        if lat is None or lon is None:
            return jsonify({"error": "ต้องมี lat, lon"}), 400
        wp = {
            "id": str(int(time.time() * 1000)),
            "lat": lat, "lon": lon,
            "label": (data.get("label") or "หมุด")[:80],
            "type": data.get("type") or "note",
            "created_by": data.get("name") or "ไม่ทราบ",
            "timestamp": now_iso(),
        }
        state["waypoints"].append(wp)
        save_state()
        log_event("waypoint", f"ปักหมุด {wp['label']} โดย {wp['created_by']}")
        socketio.emit("waypoint_added", wp)
        return jsonify(wp)
    return jsonify(state["waypoints"])


@app.route("/api/waypoints/<wp_id>", methods=["DELETE"])
def delete_waypoint(wp_id):
    state["waypoints"] = [w for w in state["waypoints"] if w["id"] != wp_id]
    save_state()
    socketio.emit("waypoint_removed", {"id": wp_id})
    return jsonify({"status": "deleted"})


# ------------------------------------------------------------------ ภารกิจ ---

@app.route("/api/mission", methods=["GET", "POST"])
def mission():
    if request.method == "POST":
        data = request.get_json(force=True, silent=True) or {}
        if data.get("reset"):
            state["mission"] = {
                "name": (data.get("name") or "ภารกิจใหม่")[:60],
                "started_at": now_iso(),
            }
            state["users"] = {}
            state["waypoints"] = []
            state["events"] = []
            log_event("note", f"เริ่มภารกิจใหม่ {state['mission']['name']}")
        else:
            if "name" in data:
                state["mission"]["name"] = str(data["name"])[:60]
        save_state()
        socketio.emit("mission_update", state["mission"])
        socketio.emit("bootstrap", {
            "users": [],
            "waypoints": [],
            "mission": state["mission"],
            "events": state["events"],
            "server_time": now_iso(),
        })
    return jsonify(state["mission"])


@app.route("/api/events")
def get_events():
    return jsonify(state["events"][-200:])


@app.route("/api/events/clear", methods=["POST"])
def clear_events():
    state["events"] = []
    save_state()
    socketio.emit("events_cleared")
    return jsonify({"status": "cleared"})


# ------------------------------------------------------------------ ส่งออก ---

@app.route("/api/export/gpx")
def export_gpx():
    def esc(s):
        return (str(s).replace("&", "&amp;").replace("<", "&lt;")
                       .replace(">", "&gt;").replace('"', "&quot;"))

    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<gpx version="1.1" creator="Rescue Console" '
             'xmlns="http://www.topografix.com/GPX/1/1">',
             f'<metadata><name>{esc(state["mission"]["name"])}</name>'
             f'<time>{now_iso()}</time></metadata>']

    for wp in state["waypoints"]:
        parts.append(
            f'<wpt lat="{wp["lat"]}" lon="{wp["lon"]}">'
            f'<name>{esc(wp["label"])}</name>'
            f'<type>{esc(wp["type"])}</type>'
            f'<time>{wp["timestamp"]}</time></wpt>'
        )

    for u in state["users"].values():
        if not u.get("track"):
            continue
        parts.append(f'<trk><name>{esc(u["name"])}</name><trkseg>')
        for p in u["track"]:
            ele = f'<ele>{p["alt"]}</ele>' if p.get("alt") is not None else ""
            parts.append(f'<trkpt lat="{p["lat"]}" lon="{p["lon"]}">'
                         f'{ele}<time>{p["timestamp"]}</time></trkpt>')
        parts.append('</trkseg></trk>')

    parts.append('</gpx>')
    gpx = "\n".join(parts)
    fname = f"rescue-{datetime.now().strftime('%Y%m%d-%H%M')}.gpx"
    return Response(gpx, mimetype="application/gpx+xml",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


@app.route("/api/export/csv")
def export_csv():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["ประเภท", "ชื่อ", "ละติจูด", "ลองจิจูด", "ความสูง(ม.)",
                 "แบตเตอรี่(%)", "RSSI(dBm)", "SNR(dB)", "SOS", "เวลา"])
    for u in state["users"].values():
        w.writerow(["หน่วย", u["name"], u["lat"], u["lon"], u.get("alt") or "",
                     u.get("battery") or "", u.get("rssi") or "", u.get("snr") or "",
                     "ใช่" if u.get("sos") else "", u["last_update"]])
    for wp in state["waypoints"]:
        w.writerow(["หมุด", wp["label"], wp["lat"], wp["lon"], "", "", "", "", "",
                     wp["timestamp"]])
    w.writerow([])
    w.writerow(["บันทึกเหตุการณ์"])
    w.writerow(["เวลา", "ประเภท", "รายละเอียด"])
    for ev in state["events"]:
        w.writerow([ev["timestamp"], ev["kind"], ev["text"]])

    fname = f"rescue-{datetime.now().strftime('%Y%m%d-%H%M')}.csv"
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})


# ------------------------------------------------- tile แผนที่ (แคช/ออฟไลน์) ---

@app.route("/tiles/<int:z>/<int:x>/<int:y>.png")
def get_tile(z, x, y):
    path = os.path.join(TILE_CACHE_DIR, str(z), str(x), f"{y}.png")
    if os.path.exists(path):
        return send_file(path, mimetype="image/png")

    subdomain = SUBDOMAINS[(x + y) % len(SUBDOMAINS)]
    for template in TILE_SOURCES:
        url = template.format(s=subdomain, z=z, x=x, y=y)
        try:
            r = requests.get(url, timeout=TILE_FETCH_TIMEOUT,
                             headers={"User-Agent": "RescueConsole/2.0 (local deployment)"})
            if r.status_code == 200 and r.content:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as f:
                    f.write(r.content)
                return Response(r.content, mimetype="image/png")
        except requests.RequestException:
            pass

    if os.path.exists(BLANK_TILE):
        return send_file(BLANK_TILE, mimetype="image/png")
    return Response(status=204)


GEOCODE_CACHE_TTL = 600
GEOCODE_MIN_INTERVAL = 1.1
_geocode_cache = {}
_geocode_lock = threading.Lock()
_last_geocode_call = 0.0


@app.route("/api/geocode")
def geocode():
    global _last_geocode_call
    q = (request.args.get("q") or "").strip()
    if len(q) < 3:
        return jsonify([])

    key = q.lower()
    cached = _geocode_cache.get(key)
    if cached and time.time() - cached[0] < GEOCODE_CACHE_TTL:
        return jsonify(cached[1])

    with _geocode_lock:
        wait = GEOCODE_MIN_INTERVAL - (time.time() - _last_geocode_call)
        if wait > 0:
            time.sleep(wait)
        try:
            r = requests.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": q, "format": "jsonv2", "limit": 6, "accept-language": "th"},
                headers={"User-Agent": "RescueConsole/2.0 (contact: local-deployment)"},
                timeout=6,
            )
            _last_geocode_call = time.time()
            if r.status_code == 200:
                results = [
                    {"label": item.get("display_name"),
                     "lat": float(item["lat"]), "lon": float(item["lon"])}
                    for item in r.json()
                ]
                if len(_geocode_cache) > 500:
                    _geocode_cache.clear()
                _geocode_cache[key] = (time.time(), results)
                return jsonify(results)
        except requests.RequestException:
            pass

    return jsonify([])


@app.route("/api/tile-cache-status")
def tile_cache_status():
    count = size = 0
    for dirpath, _, files in os.walk(TILE_CACHE_DIR):
        for fname in files:
            count += 1
            size += os.path.getsize(os.path.join(dirpath, fname))
    return jsonify({"cached_tiles": count, "size_mb": round(size / 1024 / 1024, 2)})


# ---------------------------------------------------------------- socket.io ---

@socketio.on("connect")
def on_connect():
    socketio.emit("bootstrap", {
        "users": list(state["users"].values()),
        "waypoints": state["waypoints"],
        "mission": state["mission"],
        "events": state["events"][-100:],
        "server_time": now_iso(),
    }, to=request.sid)



# --- Quick Demo Process Controller ---
import subprocess, sys
_demo_proc = None

@app.route("/api/demo/toggle", methods=["POST"])
def toggle_demo_process():
    global _demo_proc
    if _demo_proc is not None and _demo_proc.poll() is None:
        _demo_proc.terminate()
        try:
            _demo_proc.wait(timeout=2)
        except Exception:
            _demo_proc.kill()
        _demo_proc = None
        return {"running": False}
    
    _demo_proc = subprocess.Popen([sys.executable, "lora_gateway.py", "--demo"])
    return {"running": True}


@app.route("/api/demo/clear", methods=["POST", "DELETE"])
def clear_demo_units():
    for g_name in ("users", "units", "state", "USERS", "UNITS", "STATE"):
        obj = globals().get(g_name)
        if isinstance(obj, dict):
            if g_name.lower() == "state":
                for k in ("users", "units", "events", "logs"):
                    if isinstance(obj.get(k), dict):
                        obj[k].clear()
                    elif isinstance(obj.get(k), list):
                        obj[k].clear()
            else:
                obj.clear()
    for path in ("/tmp/state.json", "state.json"):
        if os.path.exists(path):
            try:
                os.remove(path)
            except Exception:
                pass
    return {"ok": True}

if __name__ == "__main__":
    print("Rescue Command Console -> http://localhost:5000")
    socketio.run(app, host="0.0.0.0", port=5000, debug=False, allow_unsafe_werkzeug=True)