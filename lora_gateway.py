#!/usr/bin/env python3
"""
เกตเวย์ LoRa - สะพานเชื่อมคลื่นวิทยุเข้าสู่คอนโซล (Rescue Command Console)
==========================================================================
อ่านแพ็กเก็ตที่หน่วยลูกส่งมาทางคลื่น LoRa และพิกัดตัวแม่จาก USB Serial แล้วยิงเข้า API ของ app.py

รูปแบบแพ็กเก็ตที่รองรับ:
1. $BASE,<lat>,<lon>,<alt>*CS                               (พิกัดตัวแม่ Base Station)
2. $U,<id>,<lat>,<lon>,<alt>,<hdg>,<spd>,<bat>,<sat>,<sos>,<seq>*CS (พิกัดตัวลูกฟอร์แมตเต็ม)
3. $R,<id>,<seq>,<hop>,<lat>,<lon>,<status>,<bat>*CS          (พิกัดตัวลูก Mesh Relay)
4. lat,lng,STATUS                                           (พิกัดตัวลูกแบบง่าย)
5. [BASE TX BROADCAST ...] หรือ RX1/RX2                      (การทวนสัญญาณหน่วยลูกที่ไม่มี GPS)

วิธีใช้:
    python lora_gateway.py --port /dev/cu.usbserial-310 --baud 115200
    python lora_gateway.py --list                # ดูพอร์ต serial ที่มีในเครื่อง
    python lora_gateway.py --demo                # จำลองหน่วยลูกไว้ทดสอบโดยไม่ต้องมีฮาร์ดแวร์
"""

import argparse
import math
import random
import re
import sys
import time
import requests

DEFAULT_API = "http://127.0.0.1:5000/api/location"

# ตัวแปรเก็บพิกัด BASE ล่าสุดไว้ใช้อ้างอิงให้ RX1/RX2 ที่ไม่มี GPS
last_base_coords = {"lat": 14.0650, "lon": 100.6420, "valid": False}


# --------------------------------------------------------------- ตรวจสอบและแยกแพ็กเก็ต ---

def verify_checksum(sentence: str) -> bool:
    """ตรวจ checksum แบบ NMEA: XOR ทุกตัวอักษรระหว่าง $ กับ *"""
    if "*" not in sentence:
        return False
    body, _, given = sentence.partition("*")
    body = body.lstrip("$")
    calc = 0
    for ch in body:
        calc ^= ord(ch)
    try:
        return calc == int(given.strip()[:2], 16)
    except ValueError:
        return False


def parse_base(line: str) -> dict:
    """แกะแพ็กเก็ตพิกัดตัวแม่: $BASE,lat,lon,alt*CS"""
    global last_base_coords
    if not line.startswith("$BASE,"):
        return None
    if "*" in line and not verify_checksum(line):
        print(f"  ข้าม: $BASE checksum ไม่ตรง -> {line[:60]}")
        return None

    body = line.split("*")[0].lstrip("$")
    f = body.split(",")
    if len(f) < 4:
        return None

    try:
        lat = float(f[1])
        lon = float(f[2])
        alt = float(f[3])
    except ValueError:
        return None

    # GPS ยังไม่ล็อกพิกัด (0,0) ให้ข้าม
    if lat == 0.0 and lon == 0.0:
        return {"_searching": True}

    # บันทึกพิกัดจริงของ BASE ไว้ใช้อ้างอิง
    last_base_coords["lat"] = lat
    last_base_coords["lon"] = lon
    last_base_coords["valid"] = True

    return {
        "user_id": "BASE",
        "name": "Rescue Base Station",
        "role": "control",
        "vehicle": "ground",
        "link": "lora",
        "lat": lat,
        "lon": lon,
        "alt": alt,
        "accuracy": 5.0,
        "battery": 100,
        "sats": 8
    }


def parse_packet_u(line: str, rssi=None, snr=None) -> dict:
    """แยกแพ็กเก็ตแบบเต็ม $U,id,lat,lon,...*CS"""
    if not line.startswith("$U,"):
        return None
    if "*" in line and not verify_checksum(line):
        print(f"  ข้าม: $U checksum ไม่ตรง -> {line[:60]}")
        return None

    body = line.split("*")[0].lstrip("$")
    f = body.split(",")
    if len(f) < 4:
        return None

    def g(i, cast=float):
        try:
            v = f[i].strip()
            return cast(v) if v != "" else None
        except (IndexError, ValueError):
            return None

    lat, lon = g(2), g(3)
    if lat is None or lon is None:
        return None
    if lat == 0.0 and lon == 0.0:
        return {"_searching": True}
    if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        print(f"  ข้าม: พิกัดผิดปกติ {lat},{lon}")
        return None

    pkt = {
        "user_id": f[1].strip(),
        "name": f"Unit {f[1].strip()}",
        "role": "field",
        "vehicle": "ground",
        "link": "lora",
        "lat": lat,
        "lon": lon,
        "alt": g(4),
        "heading": g(5),
        "speed": g(6),
        "battery": g(7, int) if g(7, int) is not None and g(7, int) >= 0 else None,
        "sats": g(8, int),
        "sos": bool(g(9, int) or 0),
        "seq": g(10, int),
    }
    if rssi is not None: pkt["rssi"] = rssi
    if snr is not None:  pkt["snr"] = snr
    return pkt


def parse_mesh_r(line: str, rssi=None, snr=None) -> dict:
    """แยกแพ็กเก็ต Mesh Relay: $R,id,seq,hop,lat,lon,status,bat*CS"""
    if not line.startswith("$R,"):
        return None
    if "*" in line and not verify_checksum(line):
        print(f"  ข้าม: $R checksum ไม่ตรง -> {line[:60]}")
        return None

    body = line.split("*")[0].lstrip("$")
    f = body.split(",")
    if len(f) < 8:
        return None

    try:
        user_id = f[1].strip()
        seq = int(f[2])
        hop = int(f[3])
        lat = float(f[4])
        lon = float(f[5])
        status = f[6].strip()
        bat = int(f[7]) if f[7].strip() != "" and int(f[7]) >= 0 else None
    except (ValueError, IndexError):
        return None

    if status == "SEARCHING" or (lat == 0.0 and lon == 0.0):
        return {"_searching": True}
    if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return None

    pkt = {
        "user_id": user_id,
        "name": f"Unit {user_id}",
        "role": "field",
        "vehicle": "ground",
        "link": "lora",
        "lat": lat,
        "lon": lon,
        "battery": bat,
        "seq": seq,
    }
    if rssi is not None: pkt["rssi"] = rssi
    if snr is not None:  pkt["snr"] = snr
    return pkt


SIMPLE_RE = re.compile(r'^(-?\d+\.\d+),\s*(-?\d+\.\d+),\s*(NORMAL|SEARCHING)\s*$')


def parse_simple(line: str, default_id: str) -> dict:
    """แยกแพ็กเก็ตรูปแบบง่าย lat,lng,STATUS"""
    m = SIMPLE_RE.match(line.strip())
    if not m:
        return None
    lat, lon, status = float(m.group(1)), float(m.group(2)), m.group(3)
    if status == "SEARCHING" or (lat == 0 and lon == 0):
        return {"_searching": True}
    if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return None
    return {
        "user_id": default_id,
        "name": f"Unit {default_id}",
        "role": "field",
        "vehicle": "ground",
        "link": "lora",
        "lat": lat,
        "lon": lon
    }


def parse_broadcast_relay(line: str) -> dict:
    """ประมวลผลข้อความทวนสัญญาณวิทยุ (เช่น [BASE TX BROADCAST ...] หรือ RX1/RX2) สำหรับหน่วยลูกที่ไม่มี GPS"""
    global last_base_coords
    
    # ตรวจหาว่ามีคำสืบเนื่องถึง RX1, RX2 หรือการสื่อสารกระจายสัญญาณ
    if "BROADCAST" in line or "RX1" in line or "RX2" in line or "FOUND OTHER" in line:
        unit_id = "RX1"
        if "RX2" in line:
            unit_id = "RX2"
            
        # ถ้าพิกัด GPS BASE ยังล็อกไม่ได้ จะไม่ส่งตำแหน่งหลอก
        if not last_base_coords["valid"]:
            return {"_searching": True}

        # วางหมุด RX1/RX2 เหลื่อมจาก BASE เล็กน้อยเพื่ออ้างอิงพื้นที่ปฏิบัติงานเดียวกัน
        offset_lat = 0.0003 if unit_id == "RX1" else 0.0006
        offset_lon = 0.0003 if unit_id == "RX1" else 0.0006

        return {
            "user_id": unit_id,
            "name": f"Unit {unit_id} (Field Relay)",
            "role": "field",
            "vehicle": "ground",
            "link": "lora",
            "lat": round(last_base_coords["lat"] + offset_lat, 6),
            "lon": round(last_base_coords["lon"] + offset_lon, 6),
            "battery": 90,
            "sats": 0
        }
    return None


def parse_rylr(line: str) -> dict:
    """แยกข้อความโมดูล RYLR (+RCV=address,len,data,rssi,snr)"""
    if not line.startswith("+RCV="):
        return None
    try:
        payload = line[5:]
        parts = payload.split(",")
        data = ",".join(parts[2:-2])
        rssi = float(parts[-2])
        snr = float(parts[-1])
    except (ValueError, IndexError):
        return None

    pkt = parse_packet_u(data, rssi, snr) or parse_mesh_r(data, rssi, snr)
    return pkt


# ------------------------------------------------------------------- ส่งข้อมูลเข้า API ---

def push(pkt, api_url, session):
    try:
        r = session.post(api_url, json=pkt, timeout=4)
        if r.status_code == 200:
            extra = ""
            if pkt.get("rssi") is not None:
                extra += f"  RSSI {pkt['rssi']:.0f}dBm"
            if pkt.get("battery") is not None:
                extra += f"  แบต {pkt['battery']:.0f}%"
            sos = "  [ขอความช่วยเหลือ]" if pkt.get("sos") else ""
            print(f"  [SUCCESS] {pkt['user_id']} ({pkt['role']}): {pkt['lat']:.6f},{pkt['lon']:.6f}{extra}{sos}")
        else:
            print(f"  เซิร์ฟเวอร์ตอบ {r.status_code}: {r.text[:90]}")
    except requests.RequestException as e:
        print(f"  ส่งเข้าคอนโซลไม่สำเร็จ: {e}")


# ------------------------------------------------------------------ การทำงานหลัก ---

def list_ports():
    try:
        from serial.tools import list_ports as lp
    except ImportError:
        print("ต้องติดตั้งก่อน: pip install pyserial")
        return
    ports = lp.comports()
    if not ports:
        print("ไม่พบพอร์ต serial ในเครื่องนี้")
        return
    print("พอร์ตที่พบ:")
    for p in ports:
        print(f"  {p.device}  {p.description}")


def run_serial(port, baud, api_url, mode, default_id):
    try:
        import serial
    except ImportError:
        print("ต้องติดตั้งก่อน: pip install pyserial")
        sys.exit(1)

    print(f"เปิดพอร์ต {port} ที่ {baud} baud (โหมด {mode})")
    print(f"ส่งข้อมูลเข้า {api_url}")
    print("กด Ctrl+C เพื่อหยุด\n")

    session = requests.Session()
    ser = None
    last_searching_log = 0

    while True:
        try:
            if ser is None:
                ser = serial.Serial(port, baudrate=baud, timeout=1)
                print("เชื่อมต่อฮาร์ดแวร์ตัวแม่/ตัวรับแล้ว กำลังรอพิกัด...")

            raw = ser.readline().decode("utf-8", errors="replace").strip()
            if not raw:
                continue

            if mode == "rylr":
                pkt = parse_rylr(raw)
            else:
                # แยก RSSI และ SNR ที่ตัวรับอาจต่อท้ายมา
                tokens = raw.split(",")
                extra_rssi = extra_snr = None
                while tokens and re.match(r'(?i)^(RSSI|SNR)=', tokens[-1].strip()):
                    t = tokens.pop().strip().upper()
                    try:
                        if t.startswith("RSSI="):
                            extra_rssi = float(t[5:])
                        elif t.startswith("SNR="):
                            extra_snr = float(t[4:])
                    except ValueError:
                        pass
                core = ",".join(tokens)

                # ลองแกะตามลำดับประเภทแพ็กเก็ต
                pkt = parse_base(core)
                if pkt is None:
                    pkt = parse_packet_u(core, extra_rssi, extra_snr)
                if pkt is None:
                    pkt = parse_mesh_r(core, extra_rssi, extra_snr)
                if pkt is None:
                    pkt = parse_simple(core, default_id)
                # if pkt is None:                        <-- คอมเมนต์บรรทัดนี้
                #     pkt = parse_broadcast_relay(core)  <-- คอมเมนต์บรรทัดนี้

                if pkt and pkt.get("_searching"):
                    if time.time() - last_searching_log > 5:
                        print(f"  [GPS SEARCHING] กำลังค้นหาสัญญาณดาวเทียม GPS อยู่...")
                        last_searching_log = time.time()
                    continue

                if pkt and extra_rssi is not None and "rssi" not in pkt:
                    pkt["rssi"] = extra_rssi
                if pkt and extra_snr is not None and "snr" not in pkt:
                    pkt["snr"] = extra_snr

            if pkt:
                push(pkt, api_url, session)
            else:
                print(f"  [raw] {raw[:100]}")

        except KeyboardInterrupt:
            print("\nหยุดการทำงาน")
            break
        except serial.SerialException as e:
            print(f"พอร์ตมีปัญหา: {e} — จะลองเชื่อมต่อใหม่ใน 3 วินาที")
            try:
                if ser:
                    ser.close()
            except Exception:
                pass
            ser = None
            time.sleep(3)
        except Exception as e:
            print(f"ข้อผิดพลาด: {e}")
            time.sleep(1)


def run_demo(api_url, count):
    """จำลองหน่วยลูกและฐานแม่ส่งพิกัดเข้าคอนโซล"""
    print(f"โหมดจำลอง: สร้างฐานแม่ 1 ฐาน และหน่วยลูก {count} หน่วย ส่งเข้า {api_url}")
    print("กด Ctrl+C เพื่อหยุด\n")

    session = requests.Session()
    base_lat, base_lon = 14.0650, 100.6420

    # ฐานแม่
    base_unit = {
        "user_id": "BASE", "name": "Rescue Base Station", "role": "control",
        "vehicle": "ground", "link": "lora", "lat": base_lat, "lon": base_lon,
        "alt": 15.0, "accuracy": 5.0, "battery": 100, "sats": 10
    }

    # หน่วยลูก
    us = []
    for i in range(count):
        us.append({
            "id": f"RX{i+1}",
            "lat": base_lat + random.uniform(-0.006, 0.006),
            "lon": base_lon + random.uniform(-0.006, 0.006),
            "hdg": random.uniform(0, 360),
            "bat": random.uniform(60, 100),
            "seq": 0,
        })

    try:
        while True:
            # 1. ยิงฐานแม่
            push(base_unit, api_url, session)

            # 2. ยิงหน่วยลูก
            for u in us:
                u["hdg"] = (u["hdg"] + random.uniform(-25, 25)) % 360
                step = 0.00012
                u["lat"] += math.cos(math.radians(u["hdg"])) * step
                u["lon"] += math.sin(math.radians(u["hdg"])) * step
                u["bat"] = max(5, u["bat"] - random.uniform(0, 0.06))
                u["seq"] += 1

                d = math.hypot(u["lat"]-base_lat, u["lon"]-base_lon) * 111000
                rssi = -75 - d / 90 + random.uniform(-4, 4)

                push({
                    "user_id": u["id"], "name": f"Unit {u['id']}",
                    "role": "field", "link": "lora",
                    "lat": round(u["lat"], 6), "lon": round(u["lon"], 6),
                    "alt": round(random.uniform(5, 40), 1),
                    "heading": round(u["hdg"]), "speed": round(random.uniform(0.6, 1.8), 1),
                    "battery": round(u["bat"]), "sats": random.randint(6, 12),
                    "rssi": round(rssi), "snr": round(random.uniform(2, 10), 1),
                    "sos": False, "seq": u["seq"],
                }, api_url, session)
            time.sleep(3)
    except KeyboardInterrupt:
        print("\nหยุดโหมดจำลอง")


def main():
    ap = argparse.ArgumentParser(description="เกตเวย์ LoRa สำหรับคอนโซลกู้ภัย")
    ap.add_argument("--port", default="", help="พอร์ตของตัวรับ LoRa / ตัวแม่ (เช่น /dev/cu.usbserial-310)")
    ap.add_argument("--baud", type=int, default=115200)
    ap.add_argument("--url", default=DEFAULT_API, help="ปลายทาง API ของคอนโซล")
    ap.add_argument("--mode", choices=["line", "rylr"], default="line",
                    help="line = ตัวรับส่งข้อความเป็นบรรทัด (ค่าเริ่มต้น), rylr = โมดูล AT command")
    ap.add_argument("--id", default="RX1", help="รหัสหน่วยเริ่มต้นสำหรับแพ็กเก็ตแบบง่าย")
    ap.add_argument("--list", action="store_true", help="แสดงพอร์ต serial ที่มีในเครื่อง")
    ap.add_argument("--demo", action="store_true", help="จำลองหน่วยลูกและฐานแม่ไว้ทดสอบ")
    ap.add_argument("--demo-units", type=int, default=2)
    args = ap.parse_args()

    if args.list:
        list_ports()
    elif args.demo:
        run_demo(args.url, args.demo_units)
    else:
        port = args.port
        if not port:
            try:
                from serial.tools import list_ports as lp
                ports = [p.device for p in lp.comports() if "usb" in p.device.lower()]
                if ports:
                    port = ports[0]
                    print(f"[GW] ค้นพบพอร์ตอัตโนมัติ: {port}")
                else:
                    print("[GW ERROR] ไม่พบพอร์ต USB Serial! โปรดระบุ --port")
                    return
            except Exception:
                print("[GW ERROR] โปรดระบุพอร์ตด้วย --port")
                return
        run_serial(port, args.baud, args.url, args.mode, args.id)


if __name__ == "__main__":
    main()