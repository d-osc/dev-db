# การออกแบบ DevDB v0.1

เอกสารนี้อธิบายว่าแต่ละส่วนทำงานอย่างไร และทำไมจึงเลือกแบบนี้ เรียงตามเป้าหมาย 4 ข้อของโปรเจกต์

## ภาพรวม

```text
 client (TCP / HTTP / SSE / MCP)
        │
 server.dev ── accept thread ──► worker 1..N (WSAPoll, non-blocking)
        │                              │  แยกคำสั่ง → exec.run() → เขียนคำตอบ
        ▼                              ▼
 exec.dev  catalog ─ collection lock (SRW) ─ WAL lock
        │
 engine.dev  filter / sort / search      query.dev  DQL parser
        │
 store.dev   columnar storage + dictionary + posting lists + text index
```

ทั้งหมดเป็น process เดียว ข้อมูลอยู่ในหน่วยความจำ และเขียนทุกการเปลี่ยนแปลงต่อท้าย `devdb.wal`

## 1. ความเร็วของ find / filter / search

### เก็บแบบ columnar

แต่ละ collection มีคอลัมน์ต่อฟิลด์ (สร้างเองเมื่อเจอฟิลด์ใหม่ เพราะเป็น schemaless)
ทุกคอลัมน์มีสอง array ขนาดเท่าจำนวนแถว:

- `tag[row]` (1 byte): ชนิดค่า ได้แก่ missing, null, bool, int, float, string, json
- `val[row]` (8 byte): ค่า int, bit ของ float, bool หรือ dictionary id

แถวที่ถูกลบดูได้จาก bitmap `alive` ส่วน `id` ของเอกสารคือ `row + 1` จึงทำ `get` ได้ใน O(1)

### dictionary encoding

string ทุกค่าถูก intern ลง dictionary ของคอลัมน์นั้น (`strmap.dev`) แล้วเก็บแค่ id ผลคือ

- `city = "BKK"` หา id ของ "BKK" ครั้งเดียว แล้วเทียบเลข 8 byte ทั้งคอลัมน์
- dictionary id แต่ละตัวมี **posting list** (แถวที่มีค่านี้) ถ้าเงื่อนไขเลือกแถวได้น้อย
  จะไม่ scan เลย แต่ไล่ตาม posting list เช่น หา email ที่ไม่ซ้ำใน 1 ล้านแถวใช้ประมาณ 7 µs
- `contains`, `prefix` และการเทียบช่วงของ string ทดสอบกับ **ค่าที่ไม่ซ้ำใน dictionary ครั้งเดียว**
  ได้ bitmap ของ id แล้วค่อย scan คอลัมน์ ถ้ามีค่าที่ไม่ซ้ำน้อย (เช่น ชื่อเมือง) จะเร็วกว่าการเทียบ string ทุกแถวมาก
- `count ... by field` นับด้วย dictionary id โดยตรง

### แผนการรัน filter (`engine.select`)

1. หา conjunct ใน AND ที่เป็น `field = "string"` หรือ `id = n` ซึ่งมี posting list เล็กที่สุด
2. ถ้าทั้งเงื่อนไขมีแค่ข้อนั้นข้อเดียว: ตั้ง bitmap จาก posting list ทันที
3. ถ้าเล็กกว่า 1/32 ของจำนวนแถว: ใช้ posting list เป็นแถวผู้สมัคร แล้วตรวจเงื่อนไขเต็มทีละแถว
4. ถ้าไม่เข้าทั้งสองกรณี: ประเมินทุก leaf เป็น bitmap ด้วยการ scan แบบ columnar แล้วรวมด้วย
   AND / OR / NOT ทีละ 64 แถว (ระดับ word)

loop ที่ scan ตัวเลข (`scan_num`) เขียนแบบไม่มี branch: นำผลเทียบ `<`, `=`, `>` มา AND กับ mask ของ operator
ทำให้ loop เดียวใช้ได้กับทุก operator และ C compiler ปรับให้เร็วได้ง่าย
ส่วน `order by ... limit k` ที่ k เล็กใช้ top-k (insertion ลง buffer ขนาด k) แทนการเรียงทั้งหมด

### full-text search

- tokenizer (`text.dev`): คำ ASCII แปลงเป็นตัวพิมพ์เล็ก ส่วนอักขระ non-ASCII ใช้ **bigram ของ code point**
  ภาษาที่ไม่เว้นวรรคอย่างไทยจึงค้นได้โดยไม่ต้องมีพจนานุกรม เช่น ค้น "ฐานข้อมูล" เจอใน "ระบบฐานข้อมูลเร็ว"
- index: token → posting list ถ้า token ปรากฏหลายครั้งก็เก็บซ้ำ เพื่อใช้เป็น term frequency
- คำ ASCII ขยายเป็น prefix ด้วย ("data" ตรงกับ "database") โดยหาจาก bucket ของ 2–3 ไบต์แรก
  ไม่ต้องไล่ token ทั้งหมด
- คำ bigram ใช้แค่ bigram ที่หายากที่สุด 2 ตัวในการหาแถวผู้สมัคร แล้วตรวจ substring ซ้ำ
  **เฉพาะแถวที่จะส่งกลับ** (lazy verify) ถ้าแถวที่ผ่านการตรวจไม่พอ ค่อยตรวจทุกแถว
- คะแนน: ผลรวมของ idf ต่อการพบหนึ่งครั้ง โดยเก็บคะแนนใน array แบบ dense ที่มีขนาดเท่าจำนวนผลลัพธ์
  (index = popcount ของบิตก่อนหน้า) เพื่อเลี่ยง page fault ของ array ขนาดเท่าทั้ง collection

### การ build

DevLang คอมไพล์แต่ละโมดูลเป็น C แยกไฟล์ ถ้าไม่มี LTO การเรียกฟังก์ชันข้ามโมดูลใน hot loop
(เช่น `vec.get64`) จะไม่ถูก inline `build.ps1` จึงเปิด `-flto=thin` ซึ่งทำให้บาง query เร็วขึ้น 2 เท่า

## 2. Realtime

- **การเขียน**: ถือ write lock ของ collection แล้วแก้ข้อมูลในหน่วยความจำ แจ้ง watcher
  และต่อท้าย WAL เสร็จแล้วตอบกลับ insert หนึ่งเอกสารใช้ประมาณ 1 µs
- **watch**: subscription ผูกกับ collection และเก็บสำเนา plan ของเงื่อนไขไว้ ทุกครั้งที่แถวเปลี่ยน
  จะประเมินเงื่อนไขกับแถวนั้น **ก่อนและหลัง** การแก้ แล้วส่ง event ตามผล

  | ก่อน | หลัง | event |
  | --- | --- | --- |
  | – | ตรง (insert) | `insert` |
  | ตรง | ตรง | `update` |
  | ไม่ตรง | ตรง | `enter` |
  | ตรง | ไม่ตรง | `leave` |
  | ตรง | ลบ | `delete` |

  event ต่อท้าย output buffer ของ connection ปลายทาง (ถือ lock ของ connection) แล้วปลุก worker
  เจ้าของ connection ด้วย UDP loopback ทำให้ส่งออกภายในไม่กี่ไมโครวินาที โดยลำดับ event
  ตรงกับลำดับการเขียน เพราะส่งขณะยังถือ write lock อยู่
- client ที่รับ event ช้าจน buffer เกิน 64 MB จะถูกตัดการเชื่อมต่อ เพื่อไม่ให้หน่วยความจำบวม

### ความทนทาน (WAL)

- WAL เป็น **logical log**: เก็บคำสั่ง DQL ที่สำเร็จ บรรทัดละคำสั่ง ตามลำดับที่เกิดภายใต้ lock
  ของ collection การ replay จึงได้สถานะเดิมรวมถึง id เดิม เพราะ id ถูกกำหนดตามลำดับแถว
- `--sync interval` (ค่าเริ่มต้น): เขียนลง OS ทันที ข้อมูลไม่หายถ้า process ล่ม และ fsync ทุก 100ms
  ถ้าไฟดับอาจหายได้ไม่เกินประมาณ 100ms ส่วน `--sync always` จะ fsync ทุกคำสั่ง
- `compact`: เขียน snapshot เป็นคำสั่ง `_put <coll> <id> {...}` ลงไฟล์ `.tmp` แล้ว fsync และ
  สลับชื่อไฟล์ (`wal → .old`, `.tmp → wal`) จากนั้นสร้าง index ใหม่ ถ้าระบบล่มระหว่างทาง
  ตอนเริ่มระบบจะกู้จากไฟล์ที่สมบูรณ์

## 3. ใช้ง่ายสำหรับคนและ AI agent

- **DQL** อ่านเหมือนภาษาพูด และยอมรับรูปแบบที่ agent มักเขียน เช่น `==`, `<>`, `&&`, `'single quotes'`,
  `select`/`list` แทน `find`, `from users` หรือชื่อในเครื่องหมาย backtick
- **คำตอบเป็น JSON บรรทัดเดียวเสมอ** มี `ok`, `total`, `count`, `more`, `took_us`
  `find` คืนไม่เกิน 100 เอกสารถ้าไม่ระบุ `limit` เพื่อไม่ให้ context ของ agent ล้น
- **error ที่แก้ต่อได้ทันที**: มี `detail`, ตำแหน่ง `at`, ข้อความ `near` และ `hint` พร้อมตัวอย่าง
  ถ้าชื่อ collection หรือฟิลด์ผิดจะได้ `warning` แบบ "did you mean 'age'?" พร้อมรายชื่อฟิลด์ที่มี
- **`describe`** แสดงฟิลด์ ชนิดข้อมูลที่พบ (นับทีละชนิด) จำนวนค่าที่ไม่ซ้ำ และตัวอย่างค่า
  agent จึงรู้ schema ได้โดยไม่ต้องเดา
- **MCP server ในตัว** (`devdb mcp`): มี tool `devdb_schema`, `devdb_query` และ `devdb_help` คุยกับ server
  ผ่าน TCP เหมือน client ทั่วไป
- **HTTP** สำหรับ agent ที่ใช้ได้แค่ `curl`: `POST /query` (หลายคำสั่งได้), `GET /query?q=`, `GET /`
  แสดง help

## 4. ผู้ใช้พร้อมกันจำนวนมาก

- **accept thread** รับ connection แล้วกระจายให้ worker แบบ round-robin
- **worker N ตัว** (`--workers`) แต่ละตัวใช้ `WSAPoll` กับ socket แบบ non-blocking ดูแลได้หลายพัน
  connection และรันคำสั่งใน thread ของตัวเอง ไม่มีการสลับ thread ระหว่างรับคำสั่งกับตอบ
- **lock**: แต่ละ collection มี SRW lock ทำให้หลาย thread อ่านพร้อมกันได้ การเขียนสั้นมาก
  (ไมโครวินาที) จึงแทบไม่บล็อกฝั่งอ่าน ลำดับการถือ lock คงที่ (catalog → collection → WAL)
  จึงไม่เกิด deadlock
- **pipelining**: client ส่งหลายคำสั่งติดกันได้โดยไม่ต้องรอคำตอบ worker รันทีละคำสั่งแล้วส่งคำตอบรวดเดียว
- **ป้องกันทรัพยากร**: คำสั่งยาวได้ไม่เกิน 64 MB, HTTP header ไม่เกิน 64 KB และ client ที่รับ event ช้าเกินไปจะถูกตัด

## ทางเลือกที่ยังไม่ได้ทำ (roadmap)

| หัวข้อ | เหตุผล / แนวทาง |
| --- | --- |
| Linux / macOS | เขียน `sys.dev` ใหม่ด้วย POSIX (epoll, pthread_rwlock, fsync) โมดูลอื่นไม่ต้องแก้ |
| IOCP | WSAPoll เป็น O(จำนวน connection) ต่อรอบ เมื่อมีหลักหมื่น connection ต่อ worker ควรเปลี่ยนเป็น IOCP |
| sorted index | ตอนนี้ range query ใช้ scan (1M แถว ~0.8ms) ถ้าข้อมูลใหญ่มาก B+tree หรือ skiplist จะช่วย |
| nested field | flatten เป็น `address.city` ตอน insert ทำให้ filter และ index ได้ |
| group commit | รวบหลายคำสั่งต่อหนึ่งครั้งที่เขียน WAL เพื่อเพิ่ม throughput ของการเขียนแบบ durable |
| auth / TLS | ใส่ token ต่อ connection และ TLS ก่อนเปิดให้เครื่องอื่นเข้าถึง |
| replication | ส่ง WAL ต่อไปยัง replica เพราะเป็น logical log อยู่แล้ว |
