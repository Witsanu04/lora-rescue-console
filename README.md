# ศูนย์สั่งการกู้ภัย (Rescue Command Console)

ระบบติดตามหน่วยกู้ภัยแบบเรียลไทม์ ทำงานได้ในพื้นที่ไม่มีสัญญาณอินเทอร์เน็ต
สถานีแม่ทำงานบน Raspberry Pi 5 รับสัญญาณจากหน่วยลูกผ่านคลื่นวิทยุ LoRa

## ภาพรวมระบบ

```
   หน่วยลูก (ภาคสนาม)                      สถานีแม่ (Raspberry Pi 5)
 ┌──────────────────────┐                ┌────────────────────────────┐
 │ ESP32                │                │ ESP32 ตัวรับ LoRa           │
 │  + GPS NEO-6M        │   คลื่น LoRa    │        │ USB               │
 │  + เข็มทิศ HMC5883L   │ ~~~~~~~~~~~~>  │        v                   │
 │  + BMP180            │   433 MHz      │ lora_gateway.py            │
 │  + จอ OLED           │                │        │ HTTP               │
 │  + ปุ่มขอความช่วยเหลือ │                │        v                   │
 │  + LoRa SX1278       │                │ app.py  ─────> เว็บคอนโซล   │
 └──────────────────────┘                └────────────────────────────┘
                                          จอที่ศูนย์ + มือถือในวง WiFi
```

ระยะสื่อสาร LoRa ที่ตั้งค่าไว้ (SF10, 125kHz, 20dBm) อยู่ที่ประมาณ 2-5 กม.
ในพื้นที่โล่ง และ 500 ม. - 1.5 กม. ในป่าทึบหรือพื้นที่มีสิ่งกีดขวาง

## ติดตั้งบน Raspberry Pi 5

```bash
sudo apt update && sudo apt install -y python3-pip python3-venv
cd rescue
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

### โหลดแผนที่พื้นที่ปฏิบัติการล่วงหน้า (ทำตอนยังมีเน็ตที่ฐาน)

```bash
python tile_downloader.py --bbox 13.70 100.45 13.80 100.55 --zoom 10 16
```

`--bbox` คือ `ละติจูดต่ำสุด ลองจิจูดต่ำสุด ละติจูดสูงสุด ลองจิจูดสูงสุด`
เช็คจำนวนภาพก่อนโหลดจริงด้วย `--dry-run`

**ขั้นตอนนี้ข้ามไม่ได้** ถ้าไม่โหลดไว้ พอไปถึงภาคสนามที่ไม่มีเน็ตแผนที่จะเป็นสีเทาทั้งจอ

### เปิดระบบ

เปิดเทอร์มินัลสองหน้าต่าง

```bash
# หน้าต่างที่ 1 - คอนโซล
source venv/bin/activate && python app.py

# หน้าต่างที่ 2 - เกตเวย์รับสัญญาณวิทยุ
source venv/bin/activate && python lora_gateway.py --port /dev/ttyUSB0 --baud 115200
```

เปิดเบราว์เซอร์ที่ `http://localhost:5000`

### ทดสอบโดยไม่ต้องมีฮาร์ดแวร์

```bash
python lora_gateway.py --demo --demo-units 4
```

จะสร้างหน่วยลูกจำลองเดินไปมาในพื้นที่ พร้อมค่าแบตเตอรี่และความแรงสัญญาณสมจริง

## ให้ระบบเปิดเองทุกครั้งที่เปิดเครื่อง

สร้างไฟล์ `/etc/systemd/system/rescue.service`

```ini
[Unit]
Description=Rescue Command Console
After=network.target

[Service]
Type=simple
User=pi
WorkingDirectory=/home/pi/rescue
ExecStart=/home/pi/rescue/venv/bin/python app.py
Restart=always

[Install]
WantedBy=multi-user.target
```

และ `/etc/systemd/system/rescue-lora.service`

```ini
[Unit]
Description=Rescue LoRa Gateway
After=rescue.service

[Service]
Type=simple
User=pi
WorkingDirectory=/home/pi/rescue
ExecStart=/home/pi/rescue/venv/bin/python lora_gateway.py --port /dev/ttyUSB0
Restart=always

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now rescue rescue-lora
sudo systemctl status rescue
```

## เฟิร์มแวร์

| โฟลเดอร์ | ใช้กับ | หน้าที่ |
|---|---|---|
| `firmware_unit/` | ESP32 ของหน่วยลูก | อ่าน GPS เข็มทิศ ความสูง แสดงผลบนจอ OLED ส่งออกอากาศทุก 5 วินาที |
| `firmware_receiver/` | ESP32 เสียบ USB กับ Pi | รับแพ็กเก็ตทุกหน่วย ส่งต่อทาง USB พร้อมค่า RSSI/SNR |

ไลบรารีที่ต้องติดตั้งใน Arduino IDE: TinyGPSPlus, LoRa (Sandeep Mistry),
Adafruit SSD1306, Adafruit GFX, Adafruit HMC5883 Unified, Adafruit BMP085,
Adafruit Unified Sensor

**ค่าที่ต้องตรงกันทั้งสองฝั่ง** ไม่งั้นรับสัญญาณกันไม่ได้เลย:
ความถี่ 433MHz, SpreadingFactor 10, Bandwidth 125kHz, CodingRate 5, เปิด CRC

เปลี่ยน `UNIT_ID` ใน `firmware_unit.ino` ให้ไม่ซ้ำกันทุกเครื่อง (U1, U2, U3 ...)

## รูปแบบแพ็กเก็ต

```
$U,<id>,<lat>,<lon>,<alt>,<hdg>,<spd>,<bat>,<sat>,<sos>,<seq>*<checksum>
```

ตัวอย่าง `$U,U1,13.756331,100.501762,12.4,87,1.2,78,9,0,142*0A`

checksum คำนวณแบบเดียวกับ NMEA คือ XOR ทุกตัวอักษรระหว่าง `$` กับ `*`
แพ็กเก็ตที่ checksum ไม่ตรงจะถูกทิ้ง ป้องกันข้อมูลเพี้ยนจากสัญญาณรบกวน

## การใช้งานคอนโซล

| ปุ่มลัด | หน้าที่ |
|---|---|
| `M` | วัดระยะและทิศระหว่างสองจุด |
| `P` | ปักหมุด |
| `F` | ล็อกแผนที่ตามตำแหน่งตัวเอง |
| `Esc` | ปิดกล่องที่เปิดอยู่ |

คลิกขวาบนแผนที่เพื่อปักหมุดตรงจุดนั้น

### สิ่งที่คอนโซลแสดง

- **เรดาร์** หน่วยทุกหน่วยรอบตัวตามทิศและระยะจริง หน่วยนอกระยะกลายเป็นลูกศรที่ขอบจอ
  สลับได้ระหว่างเหนืออยู่บน กับ ทิศที่หันหน้าอยู่บน
- **ความแรงสัญญาณวิทยุ** แสดงเป็นขีด 4 ระดับ คำนวณจาก RSSI ที่ตัวรับวัดได้
- **แบตเตอรี่หน่วยลูก** เตือนเป็นสีเหลืองที่ 35% และสีแดงที่ 15%
- **สถานะการติดต่อ** ติดต่อได้ / สัญญาณล่าช้า / ขาดการติดต่อ (เกิน 45 วินาที)
- **สัญญาณขอความช่วยเหลือ** แถบแดงเต็มความกว้าง พร้อมเสียงเตือนจนกว่าจะกดรับทราบ
- **บันทึกเหตุการณ์** เก็บทุกเหตุการณ์สำคัญไว้ทำรายงานหลังภารกิจ

### ส่งออกข้อมูล

- **GPX** เปิดใน Google Earth หรือโหลดเข้าเครื่อง Garmin ได้
- **CSV** เปิดใน Excel ได้ทันที (ใส่ BOM ให้แล้ว ภาษาไทยไม่เพี้ยน)

## ข้อควรรู้ก่อนใช้งานจริง

- **ความถี่วิทยุ** ตรวจสอบกฎหมายความถี่ของ กสทช. ก่อนใช้งานจริง
  ย่าน 433MHz ในไทยมีข้อกำหนดเรื่องกำลังส่งและการใช้งาน
- **ระบบระบุตำแหน่งของเบราว์เซอร์** ถ้าเปิดคอนโซลผ่านหมายเลข IP บนมือถือ
  เบราว์เซอร์จะบล็อกเพราะไม่ใช่ HTTPS ให้เปิดที่ `localhost` บนตัว Pi เอง
  หรือตั้งใบรับรอง HTTPS เพิ่ม (ส่วนหน่วยลูกที่ส่งผ่าน LoRa ไม่ติดปัญหานี้)
- **ยังไม่มีระบบรหัสผ่าน** ถ้าจะใช้งานจริงควรเพิ่มการป้องกันการเข้าถึง
- **ข้อมูลเก็บในไฟล์ `state.json`** บนตัว Pi เท่านั้น สำรองไฟล์นี้หลังจบภารกิจ
