"""
โหลด tile แผนที่ล่วงหน้าเก็บไว้ในเครื่อง สำหรับใช้งานออฟไลน์ในภาคสนาม
======================================================================
รันสคริปต์นี้ตอนที่ยังมีอินเทอร์เน็ต (เช่น ที่ฐาน ก่อนออกปฏิบัติการ)
เพื่อดาวน์โหลด tile ของพื้นที่ปฏิบัติการเก็บไว้ใน tile_cache/
พอไปถึงภาคสนามที่ไม่มีเน็ต เซิร์ฟเวอร์ (app.py) จะเสิร์ฟ tile จากแคชนี้แทน

วิธีใช้:
    python tile_downloader.py --bbox 13.70 100.45 13.80 100.55 --zoom 10 16

พารามิเตอร์ --bbox คือ  min_lat min_lon max_lat max_lon
(มุมซ้ายล่าง และ มุมขวาบนของพื้นที่ที่ต้องการ ดูพิกัดได้จาก Google Maps
คลิกขวาที่จุด -> จะเห็นตัวเลข lat, lon)

--zoom คือช่วงระดับซูมที่จะโหลด (ยิ่งซูมมากยิ่งละเอียดแต่ไฟล์เยอะและช้า)
  แนะนำ: 10-16 สำหรับพื้นที่ระดับตำบล/อำเภอ ก็เพียงพอสำหรับงานกู้ภัยส่วนใหญ่

คำเตือน: ยิ่ง zoom สูงและพื้นที่กว้าง จำนวน tile จะเพิ่มแบบทวีคูณ
  ลองคำนวณจำนวน tile ก่อนโหลดจริงด้วย --dry-run
"""

import argparse
import math
import os
import time
import sys

import requests

TILE_SOURCE = "https://a.tile.opentopomap.org/{z}/{x}/{y}.png"
TILE_CACHE_DIR = os.path.join(os.path.dirname(__file__), "tile_cache")
USER_AGENT = "RescueMapApp/1.0 (offline tile prefetch)"


def deg2num(lat_deg, lon_deg, zoom):
    """แปลงพิกัด lat/lon เป็นเลข tile x,y ตามมาตรฐาน slippy map"""
    lat_rad = math.radians(lat_deg)
    n = 2.0 ** zoom
    xtile = int((lon_deg + 180.0) / 360.0 * n)
    ytile = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)
    return xtile, ytile


def tiles_in_bbox(min_lat, min_lon, max_lat, max_lon, zoom):
    x1, y1 = deg2num(max_lat, min_lon, zoom)  # มุมซ้ายบน
    x2, y2 = deg2num(min_lat, max_lon, zoom)  # มุมขวาล่าง
    for x in range(min(x1, x2), max(x1, x2) + 1):
        for y in range(min(y1, y2), max(y1, y2) + 1):
            yield zoom, x, y


def download_tile(z, x, y, session):
    path = os.path.join(TILE_CACHE_DIR, str(z), str(x), f"{y}.png")
    if os.path.exists(path):
        return "skip"
    url = TILE_SOURCE.format(z=z, x=x, y=y)
    try:
        r = session.get(url, timeout=10, headers={"User-Agent": USER_AGENT})
        if r.status_code == 200:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(r.content)
            return "ok"
        return f"http {r.status_code}"
    except requests.RequestException as e:
        return f"error: {e}"


def main():
    parser = argparse.ArgumentParser(description="โหลด tile แผนที่ล่วงหน้าไว้ใช้ออฟไลน์")
    parser.add_argument("--bbox", nargs=4, type=float, required=True,
                         metavar=("MIN_LAT", "MIN_LON", "MAX_LAT", "MAX_LON"),
                         help="ขอบเขตพื้นที่ที่ต้องการโหลด")
    parser.add_argument("--zoom", nargs=2, type=int, default=[10, 16],
                         metavar=("MIN_ZOOM", "MAX_ZOOM"))
    parser.add_argument("--dry-run", action="store_true",
                         help="แสดงจำนวน tile ที่จะโหลดโดยไม่โหลดจริง")
    parser.add_argument("--delay", type=float, default=0.1,
                         help="หน่วงเวลาระหว่าง request (วินาที) กันโดนบล็อก")
    args = parser.parse_args()

    min_lat, min_lon, max_lat, max_lon = args.bbox
    zmin, zmax = args.zoom

    all_tiles = []
    for z in range(zmin, zmax + 1):
        all_tiles.extend(tiles_in_bbox(min_lat, min_lon, max_lat, max_lon, z))

    print(f"พื้นที่: ({min_lat}, {min_lon}) ถึง ({max_lat}, {max_lon})")
    print(f"ซูม: {zmin}-{zmax}")
    print(f"จำนวน tile ทั้งหมด: {len(all_tiles)} (ประมาณ {len(all_tiles) * 15 / 1024:.1f} MB)")

    if args.dry_run:
        print("(--dry-run: ไม่ได้โหลดจริง)")
        return

    if len(all_tiles) > 20000:
        confirm = input("จำนวน tile เยอะมาก อาจใช้เวลานาน ต้องการดำเนินการต่อหรือไม่? (y/n): ")
        if confirm.lower() != "y":
            sys.exit(0)

    session = requests.Session()
    ok, skip, fail = 0, 0, 0
    for i, (z, x, y) in enumerate(all_tiles, 1):
        result = download_tile(z, x, y, session)
        if result == "ok":
            ok += 1
        elif result == "skip":
            skip += 1
        else:
            fail += 1
            print(f"  โหลดไม่สำเร็จ z={z} x={x} y={y}: {result}")

        if i % 100 == 0 or i == len(all_tiles):
            print(f"[{i}/{len(all_tiles)}] โหลดแล้ว {ok} | มีอยู่แล้ว {skip} | ล้มเหลว {fail}")

        time.sleep(args.delay)

    print(f"\nเสร็จสิ้น: โหลดใหม่ {ok} tile, มีอยู่แล้ว {skip} tile, ล้มเหลว {fail} tile")
    print(f"เก็บไว้ที่: {TILE_CACHE_DIR}")


if __name__ == "__main__":
    main()
