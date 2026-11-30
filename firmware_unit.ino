/*
 * หน่วยลูก (FIELD UNIT) สำหรับระบบคอนโซลกู้ภัย
 * ==============================================
 * บอร์ด: ESP32 (WeMos/NodeMCU-32S)
 * อุปกรณ์ที่ต่อ:
 *   - GPS (NEO-6M/NEO-8M)   UART2   RX=GPIO16  TX=GPIO17   9600 baud
 *   - LoRa SX1278 (RA-02)    SPI     SCK=18 MISO=19 MOSI=23 NSS=5 RST=14 DIO0=2
 *   - จอ OLED SSD1306        I2C     SDA=21 SCL=22   ที่อยู่ 0x3C
 *   - เข็มทิศ HMC5883L       I2C     (สายเดียวกับจอ)  ที่อยู่ 0x1E
 *   - บารอมิเตอร์ BMP180     I2C     (สายเดียวกับจอ)  ที่อยู่ 0x77
 *   - ปุ่มขอความช่วยเหลือ     GPIO4 ต่อลงกราวด์ (ใช้ pull-up ในตัว)
 *   - วัดแรงดันแบตเตอรี่      GPIO35 ผ่านตัวแบ่งแรงดัน 2:1
 *
 * ไลบรารีที่ต้องติดตั้งใน Arduino IDE:
 *   TinyGPSPlus, LoRa (Sandeep Mistry), Adafruit SSD1306, Adafruit GFX,
 *   Adafruit HMC5883 Unified, Adafruit BMP085 (ใช้กับ BMP180 ได้), Adafruit Unified Sensor
 *
 * สิ่งที่ทำ: อ่านพิกัดจาก GPS แล้วส่งออกอากาศทุก 5 วินาที
 *            พร้อมแสดงสถานะบนจอ OLED และกดปุ่มเพื่อขอความช่วยเหลือได้
 */

#include <TinyGPSPlus.h>
#include <SPI.h>
#include <LoRa.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <Adafruit_Sensor.h>
#include <Adafruit_HMC5883_U.h>
#include <Adafruit_BMP085.h>

// ---------------------------------------------------------------- ตั้งค่า ---
#define UNIT_ID        "U1"        // รหัสหน่วย เปลี่ยนให้ไม่ซ้ำกันทุกเครื่อง
#define UNIT_NAME      "ชุดค้นหา 1"
#define LORA_FREQ      433E6       // ความถี่ 433MHz (ตรวจสอบกฎหมายความถี่ในไทยก่อนใช้งานจริง)
#define SEND_INTERVAL  5000        // ส่งทุกกี่มิลลิวินาที
#define SOS_PIN        4
#define BATT_PIN       35
#define BATT_DIVIDER   2.0         // อัตราส่วนตัวแบ่งแรงดัน

// ขา LoRa
#define LORA_SS   5
#define LORA_RST  14
#define LORA_DIO0 2

// ขา GPS
#define GPS_RX 16
#define GPS_TX 17

// ------------------------------------------------------------- ตัวแปรระบบ ---
TinyGPSPlus gps;
HardwareSerial gpsSerial(2);
Adafruit_SSD1306 oled(128, 64, &Wire, -1);
Adafruit_HMC5883_Unified compass = Adafruit_HMC5883_Unified(12345);
Adafruit_BMP085 bmp;

bool hasCompass = false, hasBaro = false, hasOled = false, hasLora = false;
bool sosActive = false;
uint32_t seq = 0;
uint32_t lastSend = 0, lastBlink = 0;
bool blinkOn = false;

// สำหรับกันปุ่มเด้ง
uint32_t lastBtn = 0;
bool lastBtnState = HIGH;

// ---------------------------------------------------------------- ฟังก์ชัน ---

/** อ่านแรงดันแบตเตอรี่แล้วแปลงเป็นเปอร์เซ็นต์โดยประมาณ (ลิเธียม 1 เซลล์) */
int readBattery() {
  uint32_t sum = 0;
  for (int i = 0; i < 16; i++) { sum += analogRead(BATT_PIN); delay(2); }
  float raw = sum / 16.0;
  float v = (raw / 4095.0) * 3.3 * BATT_DIVIDER * 1.06;  // 1.06 ชดเชยความคลาดเคลื่อน ADC ของ ESP32

  // เทียบเส้นโค้งคร่าว ๆ ของแบตลิเธียม 3.3V(0%) ถึง 4.2V(100%)
  float pct = (v - 3.30) / (4.20 - 3.30) * 100.0;
  if (pct < 0) pct = 0;
  if (pct > 100) pct = 100;
  return (int)pct;
}

/** อ่านทิศจากเข็มทิศ คืน -1 ถ้าไม่มีเซนเซอร์ */
float readHeading() {
  if (!hasCompass) return -1;
  sensors_event_t e;
  compass.getEvent(&e);
  float h = atan2(e.magnetic.y, e.magnetic.x);

  // ชดเชยมุมบ่ายเบนของสนามแม่เหล็กโลก ประเทศไทยประมาณ +0.5 องศา
  h += 0.0087;
  if (h < 0) h += 2 * PI;
  if (h > 2 * PI) h -= 2 * PI;
  return h * 180 / PI;
}

/** คำนวณ checksum แบบ NMEA: XOR ทุกตัวอักษรในข้อความ */
uint8_t nmeaChecksum(const char *s) {
  uint8_t c = 0;
  while (*s) c ^= *s++;
  return c;
}

/** ประกอบและส่งแพ็กเก็ตออกอากาศ */
void sendPacket() {
  if (!gps.location.isValid()) return;

  float hdg = readHeading();
  float alt = gps.altitude.isValid() ? gps.altitude.meters() : 0;
  if (hasBaro) alt = bmp.readAltitude();   // บารอมิเตอร์ให้ความสูงนิ่งกว่า GPS

  char body[160];
  snprintf(body, sizeof(body),
           "U,%s,%.6f,%.6f,%.1f,%.0f,%.1f,%d,%d,%d,%lu",
           UNIT_ID,
           gps.location.lat(), gps.location.lng(),
           alt,
           hdg >= 0 ? hdg : 0,
           gps.speed.isValid() ? gps.speed.mps() : 0.0,
           readBattery(),
           gps.satellites.isValid() ? gps.satellites.value() : 0,
           sosActive ? 1 : 0,
           seq++);

  char packet[176];
  snprintf(packet, sizeof(packet), "$%s*%02X", body, nmeaChecksum(body));

  if (hasLora) {
    LoRa.beginPacket();
    LoRa.print(packet);
    LoRa.endPacket();
  }
  Serial.println(packet);   // พิมพ์ออก USB ด้วย เผื่อต่อ Pi ตรงเพื่อทดสอบ
}

/** วาดหน้าจอแสดงสถานะ */
void drawScreen() {
  if (!hasOled) return;
  oled.clearDisplay();
  oled.setTextColor(SSD1306_WHITE);

  // แถบหัว: รหัสหน่วย + แบตเตอรี่
  oled.setTextSize(1);
  oled.setCursor(0, 0);
  oled.print(UNIT_ID);
  oled.setCursor(92, 0);
  oled.printf("%3d%%", readBattery());
  oled.drawLine(0, 10, 127, 10, SSD1306_WHITE);

  if (sosActive) {
    // โหมดขอความช่วยเหลือ: กะพริบเต็มจอให้เห็นชัดที่สุด
    if (blinkOn) {
      oled.fillRect(0, 12, 128, 24, SSD1306_WHITE);
      oled.setTextColor(SSD1306_BLACK);
      oled.setTextSize(2);
      oled.setCursor(16, 17);
      oled.print("ขอความช่วย");
      oled.setTextColor(SSD1306_WHITE);
    }
    oled.setTextSize(1);
    oled.setCursor(0, 40);
    oled.print("SOS SENT");
    oled.setCursor(0, 52);
    oled.printf("seq %lu", seq);
    oled.display();
    return;
  }

  oled.setTextSize(1);
  if (gps.location.isValid()) {
    oled.setCursor(0, 15);
    oled.printf("%.5f", gps.location.lat());
    oled.setCursor(0, 26);
    oled.printf("%.5f", gps.location.lng());

    float h = readHeading();
    oled.setCursor(72, 15);
    if (h >= 0) oled.printf("%03d deg", (int)h);
    oled.setCursor(72, 26);
    oled.printf("SAT %d", gps.satellites.isValid() ? gps.satellites.value() : 0);

    oled.drawLine(0, 38, 127, 38, SSD1306_WHITE);
    oled.setCursor(0, 42);
    if (hasBaro) oled.printf("ALT %.0fm", bmp.readAltitude());
    else if (gps.altitude.isValid()) oled.printf("ALT %.0fm", gps.altitude.meters());
    oled.setCursor(72, 42);
    oled.printf("TX %lu", seq);
  } else {
    oled.setCursor(0, 20);
    oled.print("Searching GPS...");
    oled.setCursor(0, 32);
    oled.printf("SAT %d", gps.satellites.isValid() ? gps.satellites.value() : 0);
  }

  // แถบล่าง: สถานะวิทยุ
  oled.setCursor(0, 54);
  oled.print(hasLora ? "LoRa OK" : "LoRa FAIL");
  oled.setCursor(72, 54);
  oled.print(blinkOn ? "*" : " ");
  oled.display();
}

// ------------------------------------------------------------------ setup ---
void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("\nหน่วยลูกกู้ภัย กำลังเริ่มระบบ");

  pinMode(SOS_PIN, INPUT_PULLUP);
  analogReadResolution(12);

  // จอ OLED
  Wire.begin(21, 22);
  hasOled = oled.begin(SSD1306_SWITCHCAPVCC, 0x3C);
  if (hasOled) {
    oled.clearDisplay();
    oled.setTextColor(SSD1306_WHITE);
    oled.setTextSize(1);
    oled.setCursor(0, 20);
    oled.print("RESCUE UNIT");
    oled.setCursor(0, 34);
    oled.print("Starting...");
    oled.display();
  } else {
    Serial.println("ไม่พบจอ OLED");
  }

  // GPS
  gpsSerial.begin(9600, SERIAL_8N1, GPS_RX, GPS_TX);

  // เข็มทิศและบารอมิเตอร์
  hasCompass = compass.begin();
  Serial.println(hasCompass ? "เข็มทิศ HMC5883L พร้อม" : "ไม่พบเข็มทิศ");
  hasBaro = bmp.begin();
  Serial.println(hasBaro ? "บารอมิเตอร์ BMP180 พร้อม" : "ไม่พบบารอมิเตอร์");

  // วิทยุ LoRa
  LoRa.setPins(LORA_SS, LORA_RST, LORA_DIO0);
  hasLora = LoRa.begin(LORA_FREQ);
  if (hasLora) {
    // ตั้งค่าเน้นระยะไกลมากกว่าความเร็ว เหมาะกับงานกู้ภัยในภูมิประเทศปิด
    LoRa.setSpreadingFactor(10);
    LoRa.setSignalBandwidth(125E3);
    LoRa.setCodingRate4(5);
    LoRa.setTxPower(20);
    LoRa.enableCrc();
    Serial.println("วิทยุ LoRa พร้อมส่ง");
  } else {
    Serial.println("เริ่มวิทยุ LoRa ไม่สำเร็จ ตรวจสอบสายและขา");
  }
}

// ------------------------------------------------------------------- loop ---
void loop() {
  // ป้อนข้อมูลจาก GPS เข้าตัวแปลตลอดเวลา
  while (gpsSerial.available()) gps.encode(gpsSerial.read());

  // ปุ่มขอความช่วยเหลือ กดค้างสลับสถานะ พร้อมกันปุ่มเด้ง
  bool btn = digitalRead(SOS_PIN);
  if (lastBtnState == HIGH && btn == LOW && millis() - lastBtn > 400) {
    lastBtn = millis();
    sosActive = !sosActive;
    Serial.println(sosActive ? "เปิดสัญญาณขอความช่วยเหลือ" : "ยกเลิกสัญญาณขอความช่วยเหลือ");
    sendPacket();   // ส่งทันทีไม่ต้องรอรอบถัดไป
  }
  lastBtnState = btn;

  // กะพริบสถานะ
  if (millis() - lastBlink > (sosActive ? 300 : 1000)) {
    lastBlink = millis();
    blinkOn = !blinkOn;
    drawScreen();
  }

  // ส่งตามรอบ ถ้าอยู่ในโหมดขอความช่วยเหลือจะส่งถี่ขึ้นเป็น 2 เท่า
  uint32_t interval = sosActive ? SEND_INTERVAL / 2 : SEND_INTERVAL;
  if (millis() - lastSend > interval) {
    lastSend = millis();
    sendPacket();
  }
}
