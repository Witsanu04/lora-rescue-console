/*
 * ตัวรับ LoRa สำหรับสถานีแม่ (เสียบ USB เข้า Raspberry Pi 5)
 * =============================================================
 * ทำหน้าที่เดียว: รับแพ็กเก็ตจากหน่วยลูกทุกหน่วย แล้วพิมพ์ออกทาง USB
 * พร้อมแนบความแรงสัญญาณ (RSSI) และอัตราส่วนสัญญาณต่อสัญญาณรบกวน (SNR) ต่อท้าย
 * จากนั้น lora_gateway.py บน Pi จะอ่านบรรทัดเหล่านี้ไปส่งเข้าคอนโซล
 *
 * บอร์ด: ESP32 + LoRa SX1278 (RA-02)
 *   SCK=18  MISO=19  MOSI=23  NSS=5  RST=14  DIO0=2
 *
 * สำคัญ: ค่า SpreadingFactor / Bandwidth / CodingRate / ความถี่
 *        ต้องตั้งให้ตรงกับหน่วยลูกทุกประการ ไม่งั้นจะรับกันไม่ได้เลย
 *
 * ตัวอย่างข้อความที่พิมพ์ออก:
 *   $U,U1,13.756331,100.501762,12.4,87,1.2,78,9,0,142*0A,RSSI=-98,SNR=7.2
 */

#include <SPI.h>
#include <LoRa.h>

#define LORA_FREQ 433E6
#define LORA_SS   5
#define LORA_RST  14
#define LORA_DIO0 2

#define LED_PIN 2   // ไฟกะพริบทุกครั้งที่รับได้ ใช้ดูว่าระบบยังทำงานอยู่

uint32_t received = 0;

void setup() {
  Serial.begin(115200);
  delay(300);

  LoRa.setPins(LORA_SS, LORA_RST, LORA_DIO0);
  if (!LoRa.begin(LORA_FREQ)) {
    Serial.println("# เริ่มวิทยุ LoRa ไม่สำเร็จ ตรวจสอบสายและขาที่ต่อ");
    while (true) delay(1000);
  }

  // ค่าเหล่านี้ต้องตรงกับฝั่งหน่วยลูก
  LoRa.setSpreadingFactor(10);
  LoRa.setSignalBandwidth(125E3);
  LoRa.setCodingRate4(5);
  LoRa.enableCrc();

  Serial.println("# ตัวรับ LoRa พร้อมทำงาน กำลังรอสัญญาณจากหน่วยลูก");
}

void loop() {
  int size = LoRa.parsePacket();
  if (size == 0) return;

  String data = "";
  while (LoRa.available()) data += (char)LoRa.read();

  int rssi = LoRa.packetRssi();
  float snr = LoRa.packetSnr();

  // แนบความแรงสัญญาณต่อท้าย ให้เกตเวย์ฝั่ง Pi อ่านไปใช้ได้
  Serial.print(data);
  Serial.print(",RSSI=");
  Serial.print(rssi);
  Serial.print(",SNR=");
  Serial.println(snr, 1);

  received++;
  digitalWrite(LED_PIN, HIGH);
  delay(12);
  digitalWrite(LED_PIN, LOW);
}
