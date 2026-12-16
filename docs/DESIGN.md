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

ในโหมด standalone ทั้งหมดเป็น process เดียว ข้อมูลอยู่ในหน่วยความจำ และเขียนทุกการเปลี่ยนแปลงต่อท้าย `devdb.wal`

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
(เช่น `vec.get64`) จะไม่ถูก inline `build.ps1` และ `build.sh` จึงเปิด `-flto=thin` ซึ่งทำให้บาง query เร็วขึ้น 2 เท่า
(บน Linux ถ้าไม่มี clang จะใช้ `-flto` ของ gcc)

โค้ดไม่อ่านค่าผ่าน pointer ต่างชนิดกัน (type punning) เลย: ค่า float ของคอลัมน์อยู่ใน `fval` (จองเมื่อมี
float ค่าแรก) แยกจาก `val`, float literal ของ query อยู่ใน array f64 ของ plan และคะแนน search ส่งเป็น `*f64`
compiler จึงใช้กฎ strict aliasing optimize ได้เต็มที่ เวอร์ชันแรกเก็บ f64 ไว้ใน `val` แล้วต้องปิด strict
aliasing เพราะ clang -O3 บน Linux เทียบค่า float ผิด

`scan_num` เลือก loop ตามชนิดค่าที่คอลัมน์มีจริง (นับไว้ใน `cnt`): int ล้วน อ่านแค่ `tag` + `val`,
float ล้วน อ่าน `tag` + `fval`, ส่วนคอลัมน์ที่มีทั้งสองแบบใช้ loop ที่รวมกัน คอลัมน์ int ล้วนที่พบบ่อย
จึงไม่ต้องเทียบแบบ float ด้วย ทำให้ scan 1 ล้านแถวลดจาก ~0.8–1.0 ms เหลือ ~0.45 ms

### หลาย platform

ส่วนที่ขึ้นกับ OS อยู่ใน `src/platform/<os>/sys.dev` ไฟล์เดียว โมดูลอื่น import ผ่าน namespace `use "os/sys"`
และ build script เลือกไฟล์ด้วย `--module-dir os=src/platform/windows` หรือ `os=src/platform/linux`
ทั้งสองไฟล์มี API ชุดเดียวกัน รวมถึงการจัดการ pollfd (`pfd_size` / `pfd_set` / `pfd_readable`)
เพราะ layout ต่างกัน (Windows 16 ไบต์, Linux 8 ไบต์)

ข้อจำกัดของ DevLang ที่ต้องอ้อม: extern ต้องตรงกับ declaration ใน header ที่ C ที่สร้างขึ้น include
บน Windows จึงใช้ `Rtl*SRWLock` ของ ntdll และ `-DWIN32_LEAN_AND_MEAN` ส่วนบน Linux ใช้
`-D_POSIX_C_SOURCE=199506L` เพื่อให้ `pthread.h` ไม่ประกาศ `pthread_rwlock_*` แล้วประกาศเองด้วย `*void`
และตั้ง lock เป็นแบบ prefer writer เพื่อไม่ให้การเขียนแบบ realtime ถูกการอ่านต่อเนื่องแซง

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
- WAL รุ่น 1 ขึ้นต้นด้วย `#wal 1` ตามด้วยบรรทัดที่มี checksum 32 บิตในรูป `~hhhhhhhh ข้อความ` รวมถึง marker
  ส่วน WAL เดิมที่ไม่มีบรรทัดเวอร์ชันยังรับคำสั่งที่ไม่มี checksum ได้ เมื่อทำ checkpoint จะเปลี่ยนเป็นรุ่น 1
- `--sync interval` (ค่าเริ่มต้น) ส่งข้อมูลให้ OS แล้วเรียก fsync ทุกประมาณ 100 ms ใน thread แยก
  โดย `synclk` กันไม่ให้เปลี่ยนไฟล์ระหว่าง fsync ส่วน `--sync always` รอ fsync ก่อนตอบรับการเขียน
  ถ้าเขียนหรือ sync WAL ล้มเหลว process จะหยุด เพื่อไม่ให้ตอบรับการเขียนต่อจากสถานะในหน่วยความจำที่ไม่ตรงกับดิสก์
- **checkpoint แบบ binary** `devdb-<id>.ckpt` (`.tmp` + fsync + rename) เก็บรูปแบบในหน่วยความจำโดยตรง: tag/val/fval
  ของทุกคอลัมน์, dictionary, alive bitmap และ full-text index รุ่น DEVDBCK4 มี checksum 64 บิตท้ายไฟล์ รุ่น 3 ยังอ่านได้
  จากนั้นเขียน WAL ใหม่ลงไฟล์ชั่วคราว sync แล้วสลับชื่อด้วย rename บน Linux หรือ MoveFileEx บน Windows
  ลบ checkpoint เก่าเมื่อเปิด WAL ใหม่สำเร็จ ตอนเริ่มระบบ บรรทัด `#ckpt` โหลด checkpoint (posting list ของค่าและ sorted index สร้างจากคอลัมน์)
  แล้ว replay ส่วนท้าย ส่วน backup และ snapshot ที่ส่งให้ replica ยังเป็นคำสั่ง DQL ที่อ่านได้
- `compact`: สร้าง posting list ของค่า, full-text และ sorted index ชุดใหม่ (ตัดแถวที่ถูกลบและ entry ที่ค้าง) แบบไม่หยุดการเขียน:
  เปิดการติดตามแถว แล้ว `store.rx_build` อ่านคอลัมน์ทีละช่วงภายใต้ read lock สั้น ๆ สร้างชุดใหม่แบบส่วนตัว (full-text สร้าง
  ผ่าน collection เงาที่ใช้คอลัมน์ร่วมกัน) จากนั้น `rx_swap` ภายใต้ write lock เติมแถวที่ถูกแตะระหว่างนั้นแล้วสลับเข้าแทน
  `rx_clear_dirty` ล้าง `tdirty` ของแถวที่ไม่ถูกแตะทีละช่วง (หลังสลับเท่านั้น ก่อนหน้านั้น index เก่ายังต้องพึ่ง tdirty)
  แล้วจบด้วย checkpoint แบบไม่หยุดการเขียน epoch และตำแหน่งใน log คงเดิม
- **checkpoint อัตโนมัติ** (และคำสั่ง `checkpoint`): thread ตรวจทุกวินาที เมื่อ WAL หลัง checkpoint ล่าสุดเกิน
  `--checkpoint-mb` (ค่าเริ่มต้น 256) จะเขียน `devdb-<id>.ckpt` แบบไม่หยุดการเขียน (ดูหัวข้อถัดไป) แล้วเริ่ม WAL ใหม่ด้วย
  `#wal 1`, `#ckpt <id>` และ `#epoch E L` (replica ใช้ `#repl E L`) ต่างจาก compact ตรงที่ไม่สร้าง index ใหม่ leader จำ `wbase` (ตำแหน่ง log ที่ต้นไฟล์ WAL) replica ที่ต่อด้วยตำแหน่ง ≥ `wbase` จึงได้เฉพาะส่วนที่ขาด
  ส่วนตำแหน่งที่เก่ากว่า (อยู่ใน checkpoint แล้ว) จะได้ snapshot ทั้งหมด
- **copy-on-write ระดับแถว**: ขั้นแรกเปิด bitmap `ckt` ของทุก collection (ภายใต้ write lock สั้น ๆ) ทุกฟังก์ชันใน store ที่แก้แถว
  (`new_row`, `set_value`, `clear_value`, `delete_row`, `restore_cell`, `set_alive`, `retext`, `truncate_rows`) เรียก `touch`
  และ `coll_reset` ตั้ง `ckreset` จากนั้นคัดลอก array (alive, tdirty, tag/val/fval, dictionary, posting ของ token) ทีละก้อน
  ไม่เกิน 4 MB ภายใต้ read lock ของ collection นั้น แล้วปล่อย lock ก่อนเขียนดิสก์และ fsync ภาพที่ได้ถูกต้องสำหรับทุกแถวที่ไม่ถูกแตะ
  (dictionary ต่อท้ายอย่างเดียว ส่วนต้นจึงคงที่) ขั้นสุดท้ายถือ read lock ทุก collection + WAL lock แล้วเขียน FIXUP: ภาพล่าสุดของแถวที่
  ถูกแตะหรือเพิ่มใหม่, dictionary ส่วนที่ต่อ, คอลัมน์ใหม่, index ปัจจุบัน และ IMAGE เต็มของ collection ที่สร้าง/ถูก reset ระหว่างนั้น
  (DROP ถ้าถูก drop) ตอนโหลด IMAGE + FIXUP = สถานะตอนจบพอดี แล้วคำนวณ live, cnt, posting list ของค่า, full-text ของแถวที่ถูกแตะ
  และ sorted index ใหม่ เวลาที่การเขียนรอจึงขึ้นกับจำนวนแถวที่ถูกแก้ระหว่าง checkpoint ไม่ใช่ขนาดข้อมูล (2 ล้านเอกสาร: ทั้งหมด 320 ms
  รอ 18 ms ซึ่งส่วนใหญ่คือ fsync สองครั้ง) posting ของ token ในภาพอาจมีแถวที่ถูกแก้ซ้ำอยู่ ซึ่งเป็นแบบเดียวกับการ update ปกติ
  (ตรวจซ้ำด้วย `tdirty` และล้างเมื่อ compact)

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
- **query ขนานภายใน shard** (`--query-threads`, ค่าเริ่มต้น 4): pool ของ thread ที่สร้างครั้งเดียว (`par.dev`) ปลุกด้วย semaphore
  (Windows `NtCreateSemaphore`, Linux `sem_t`) งานหนึ่งชิ้นแบ่งเป็นช่วงที่ไม่ทับกัน: kernel ของ scan (`scan_tag_val`,
  `scan_tag`, `scan_num`, `scan_dict`) รับช่วง word ของ bitmap, การเทียบ dictionary แบ่งตามช่วง id และการเรียง top-k
  ให้แต่ละช่วงหา top-k ของตัวเองแล้วผู้เรียกรวม แต่ละช่วงเขียนเฉพาะ word/ช่องของตัวเองจึงไม่ต้อง lock ผู้เรียกหยิบช่วงมาทำเองด้วย
  และรอเฉพาะช่วงที่ thread อื่นกำลังทำ ถ้าคิวของ pool ยังมีงานค้าง (ผู้ใช้พร้อมกันมาก) query ใหม่ทำเองทั้งหมด ไม่แย่ง thread
  plan ถือ pool (`Plan.pool`) ที่ exec.run ใส่ให้ plan อื่น (having, collection ชั่วคราว) จึงทำทีละ thread เสมอ
  **aggregate**: แต่ละช่วง word ของ bitmap จัดกลุ่มด้วยตาราง (หรือแผนที่ dictionary id) ของตัวเอง แล้วรวมตามลำดับช่วง
  ลำดับของกลุ่มจึงเท่ากับทำทีละ thread จากนั้นแต่ละช่วงสะสม count/sum/min/max ของตัวเองแล้วรวม (count_distinct ทำทีละ thread
  และถ้ากลุ่ม × ฟังก์ชัน × ช่วง เกิน 4 ล้านช่องจะสะสมทีละ thread) thread ของ pool อยู่ใน exec เพราะต้องรันได้ทั้งงานของ engine
  และของ exec **search**: สร้าง bitmap ผลลัพธ์ ตรวจข้อความ และให้คะแนนทีละช่วงแถว ทุกช่วงอ่าน posting ทั้งหมดแต่เขียน
  เฉพาะแถวของตัวเอง แต่ละแถวจึงได้คะแนนจากการบวกลำดับเดิม เพราะงานรวมเพิ่มตามจำนวนช่วง search จะแบ่งเฉพาะตอนเป็น query
  เดียวที่รันอยู่ (`par.active`) **stats** สะสม count/sum/min/max ต่อช่วงแล้วรวม **count by** นับค่า string ด้วยตัวนับ
  dictionary id ต่อช่วง (รวมกันไม่เกิน 4 ล้านช่อง) และค่าอื่นด้วยตารางต่อช่วง แล้วรวมตามลำดับช่วง ลำดับกลุ่มจึงเท่ากับทำทีละ thread
  การเรียงกลุ่มตามจำนวนใช้ merge sort แบบ stable (เดิมเป็น insertion sort ที่ในกรณีแย่สุดช้าแบบ O(n²) เมื่อมีกลุ่มจำนวนมาก)

## ความสามารถด้านข้อมูล

- **nested field**: เมื่อค่าเป็น object จะเก็บ JSON เดิมไว้ และแตกค่าข้างในเป็นคอลัมน์ซ่อนชื่อ `address.city`
  (ลึกสุด 8 ชั้น) จึงใช้ dictionary, posting list, scan และ full-text ได้เหมือนฟิลด์ปกติ ส่วน render ข้ามคอลัมน์ซ่อน
  ทำให้เอกสารที่คืนยังเป็น object เดิม ถ้าเขียนฟิลด์แม่ใหม่จะล้างคอลัมน์ลูกของแถวนั้นก่อน
- **array**: `tags = "x"` ทดสอบค่า array ที่ไม่ซ้ำใน dictionary ครั้งเดียว แล้ว scan ด้วย bitmap ของ dictionary id
- **transaction**: `begin` ทำให้คำสั่งเขียนถูกตรวจ (`cmd.mode = 1`) แล้วเข้าคิวของ connection ส่วน `commit` ถือ
  write lock ของทุก collection ที่เกี่ยวข้องตามลำดับใน catalog แล้วรันคำสั่งเดิมด้วย `cmd.mode = 2`
  (lock และ collection ถูกเตรียมไว้แล้ว) และเขียน WAL เป็นก้อน `begin … commit` ครั้งเดียว ตอน replay
  ก้อนที่ไม่มี `commit` (เครื่องล่มกลางการเขียน) จะถูกตัดทิ้ง
- **join**: `find ... join users on user_id` ถือ read lock ของทั้งสอง collection ตามลำดับใน catalog แล้วหา
  เอกสารปลายทางผ่าน id (O(1)), posting list (string) หรือ scan คอลัมน์ (ตัวเลข)

ลำดับ lock ทั้งระบบคือ catalog → collection (เรียงตามลำดับใน catalog) → WAL ทั้ง compact, backup,
transaction, join และ replication ใช้ลำดับเดียวกัน จึงไม่เกิด deadlock

## Replication

leader ส่ง snapshot ที่สอดคล้องกัน (ถือ read lock ของทุก collection) แล้วลงทะเบียน follower ภายใต้ WAL lock
หลังจากนั้นทุก entry ที่เขียน WAL จะถูกส่งให้ follower ในลำดับเดียวกันและภายใต้ lock เดียวกัน follower ใช้
entry ผ่าน `exec.run` และใช้ก้อน transaction ผ่าน `cmd_commit` เหมือน leader ผู้อ่านบน follower จึงเห็น
transaction ทั้งก้อนพร้อมกัน เมื่อการเชื่อมต่อหลุด follower ที่มี snapshot ครบยังให้บริการอ่านต่อได้

replica จำ `epoch` และ `lsn` ของ entry สุดท้ายที่ใช้ ตอนต่อใหม่ส่ง `_replicate <epoch> <lsn>`
ถ้า epoch ตรงและยังมี WAL ในช่วงที่ต้องการ leader ส่งเฉพาะส่วนที่ขาด มิฉะนั้นส่ง snapshot
replica บันทึก `#snapshot` ก่อนรับข้อมูล แล้วใช้ `#repl E L` ตอนรับครบ ถ้าถูกขัดจังหวะจะขอ snapshot ใหม่
ระหว่างรับจะระงับการอ่านข้อมูลและการทำ checkpoint เพื่อไม่ให้ใช้ข้อมูลบางส่วนเป็นจุดเริ่มต้น

`devdb promote` ตรวจ WAL ของ replica ที่หยุดแล้วภายใต้ lock ของ directory เทียบ epoch และ LSN ตามที่ผู้ดูแลระบุ
จากนั้นเขียน checkpoint กับ WAL ของ leader ใน epoch ที่สูงขึ้น และตั้ง `wbase` เป็น LSN ที่รับไว้
replica จะปฏิเสธ upstream ที่มี epoch ต่ำกว่า หรือ epoch เท่ากันแต่ LSN ถอยหลัง
โหมด `--replica-of` ไม่มี quorum ผู้ดูแลต้องแยก leader เก่าก่อนเสมอ ดู [คู่มือปฏิบัติการ](OPERATIONS.md)

## Raft แบบสมาชิกคงที่

`raft.dev` ใช้กลุ่ม 3 หรือ 5 โหนด ส่ง RequestVote และ AppendEntries บนพอร์ตภายใน
`raftlog.dev` บันทึก term, vote, log และ commit index ลง `devdb.raft` โดย fsync ก่อนยืนยัน
leader เขียนรายการว่างเมื่อเริ่ม term ใหม่ เลื่อนตำแหน่ง commit ผ่านรายการใน term ปัจจุบันเมื่อได้เสียงข้างมาก
และนำรายการที่ commit มาใช้ตามลำดับเท่านั้น การอ่านรอเสียงข้างมากในรอบที่เริ่มหลังรับคำขอ
RPC ใช้ TLS และตรวจ SHA-256 ของใบรับรองตาม id ก่อนส่ง token ร่วม เมื่อทุกโหนดมี prefix ที่ commit ครบแล้วจึงย่อ journal
โดยเขียน binary checkpoint ลงดิสก์ก่อนเปลี่ยน journal เก็บดัชนีแบบ absolute ในโปรโตคอลและใช้ offset จาก snapshot base ภายใน vector
ดู [ขั้นตอนทดสอบและข้อจำกัด](RAFT.md)

## TLS

TLS อยู่ใน namespace `tls` ที่ build script เลือก: `src/platform/windows/tls` (SChannel ผ่าน SSPI, certificate จาก
ไฟล์ PFX), `src/platform/linux/tls` (OpenSSL กับ memory BIO) หรือ `src/platform/none/tls` เมื่อไม่มี libssl ทั้งหมด
มี API แบบ buffer เดียวกัน: `feed` รับ ciphertext คืน plaintext (และข้อความ handshake ที่ต้องส่งกลับ), `write`
เข้ารหัส plaintext server ที่เป็น non-blocking จึงเพิ่มแค่ buffer ciphertext ขาออกต่อ connection ฝั่ง client
(shell, mcp, load, replica, router) ใช้ `stream.dev` ซึ่งเป็น socket แบบ blocking ที่มี TLS หรือไม่ก็ได้

SChannel ทำงานใน LSASS จึงใช้ได้เฉพาะ private key ที่อยู่ใน key store ของ Windows: key จากไฟล์ PFX จึงถูก import
เข้า store ของผู้ใช้ชั่วคราว แล้วลบออกทันทีหลัง `AcquireCredentialsHandle` โหลด key แล้ว (credential ยังใช้ได้ต่อ)

## ข้อมูลใหญ่กว่า RAM (`--paged`)

array ใหญ่ทุกตัวของ collection (คอลัมน์ tag/val/fval, alive bitmap, posting list, dictionary, full-text และ
prefix index, sorted index) จองผ่าน `page.dev`: ถ้ามี pager บล็อกตั้งแต่ 1 MB ได้ไฟล์ที่ map ของตัวเอง ส่วนบล็อกเล็ก
(posting list ส่วนใหญ่และ struct ของ vector) ถูกตัดจาก chunk 64 MB ที่ map ไว้ ตามชั้นขนาดละสองเท่า (16 B – 512 KB)
พร้อม free list ต่อชั้น ไม่มี pager จึงใช้ malloc ผู้เรียกส่งขนาดเดิมให้ `alloc` / `grow` / `free` เสมอ เพราะชนิดของบล็อก
ตัดสินจาก (pager, ขนาด) (vector, buffer, dictionary และ index ถือ pager ของตัวเอง) Windows ใช้ `NtCreateSection` บนไฟล์ `_O_TEMPORARY` (ลบเมื่อปิด), Linux ใช้
`MAP_SHARED` บนไฟล์ที่ unlink แล้ว และ `posix_fallocate` ให้ดิสก์เต็มล้มเหลวตอนจอง ไม่ใช่ SIGBUS ตอนเขียน

หน้าที่ถูกเขียนเป็นหน้า file-backed ซึ่ง OS เขียนกลับลงไฟล์และคืน RAM ได้โดยไม่ต้องมี swap/pagefile (และไม่นับใน
commit limit ของ Windows) หน้าที่ใช้บ่อยยังอยู่ใน RAM ตามปกติ ข้อเสียคือ OS อาจเขียนหน้าที่แก้ไขลงดิสก์เป็นระยะ
จึงเป็นตัวเลือก ไม่ใช่ค่าเริ่มต้น ไฟล์เป็นแค่ที่พัก ข้อมูลถาวรยังเป็น WAL

## Sharding (`devdb router`)

router ไม่มีข้อมูลของตัวเอง และไม่มีสถานะที่ต้องเก็บ: id สากล = id ใน shard × 1024 + ลำดับ shard ถอดกลับได้ทันที
router หลายตัวจึงใช้ shard ชุดเดียวกันได้ ตัวคูณคงที่ (ไม่ใช่จำนวน shard) ทำให้เพิ่ม shard ต่อท้ายได้โดย id เดิมไม่เปลี่ยน
thread ของ router ถาม `ping` ทุก shard ทุก 2 วินาทีเพื่อรู้จำนวนเอกสาร (`docs`) แล้วส่ง insert ไปเฉพาะ shard ที่มีเอกสาร
ไม่เกินตัวที่น้อยที่สุดเกิน 2% (อย่างน้อย 1,000) shard ที่เพิ่มใหม่จึงรับเอกสารใหม่ทั้งหมดจนตามทัน

| คำสั่ง | วิธีทำ |
| --- | --- |
| insert | วนรอบ shard ที่ยังไม่นำ, bulk แบ่งเป็นก้อนต่อเนื่องละ shard (id ใน shard ต่อเนื่องกัน) |
| get / update / delete ด้วย id | ส่งเฉพาะ shard เจ้าของ แล้วเรียงผลตามลำดับ id ที่ขอ |
| find / search | ทุก shard คืน `offset + limit` ตัวแรกของตัวเอง router เรียงรวมแล้วตัดช่วง: `order by` ใช้ engine บน collection ชั่วคราวที่ใส่เรียงตาม id สากล (ลำดับเดียวกับเครื่องเดียว ค่าเท่ากันเรียงตาม id), ไม่มี order เรียงตาม id สากล, search เรียงตาม `_score` |
| count / count by / stats | รวมผลรวม, รวมกลุ่มตามข้อความ JSON ของค่า, รวม count/sum/min/max แล้วคิด avg ใหม่ |
| aggregate | shard คำนวณผลบางส่วน (count, sum, min, max และ `sum` + `_nums` สำหรับ avg) แบบไม่มี having/order/limit router รวมตามค่ากลุ่ม แล้วทำ having / order by / limit บน collection ชั่วคราวด้วยโค้ดเดียวกับเครื่องเดียว |
| upsert | หา key บนทุก shard ก่อน ไม่พบ → shard ตาม hash ของค่า key (upsert key ใหม่เดียวกันพร้อมกันจึงไม่ซ้ำ) |
| watch | หนึ่ง subscription ต่อ shard บน connection เฉพาะ thread อ่าน event แปลง id แล้วส่งต่อ ถ้า shard หลุดส่ง event `shard_down` |
| rebalance | ต่อ collection: ย้ายจาก shard ที่มากที่สุดไปน้อยที่สุดทีละ ≤ 1,000 เอกสาร (อ่าน → insert ปลายทางพร้อม `_gid` = id สากลเดิม → delete ต้นทาง) ระหว่างก้อน router ถือ `mv` ฝั่งเขียน การเขียนทุกแบบถือฝั่งอ่าน จึงไม่มีการเขียนที่หายหรือแก้สำเนาเก่า router แสดง `_gid` เป็น id ซ่อนฟิลด์นี้ในเอกสาร/projection/describe router มีตาราง id → (shard, id ใน shard) ต่อ collection ของเอกสารที่ถูกย้าย (hash table แบบ open addressing) ที่ rebalance บันทึกทุกก้อน และ thread ของ router โหลดใหม่ตอนเริ่มจาก `find <coll> where _gid exists fields id, _gid` ของทุก shard get/update/delete ใช้ตารางก่อน ถ้าไม่รู้หรือไม่เจอจึงค้นด้วย `_gid in [...]` ในทุก shard แล้วจำตำแหน่งที่เจอ (router หลายตัวจึงถูกต้องเสมอ แม้ตารางของแต่ละตัวต่างกันชั่วคราว) ตารางลบ entry แบบ backward shift (ไม่มี tombstone): `delete` ด้วย id ลบทันที, `drop` ล้างทั้ง collection, get ที่ไม่เจอแม้ถามทุก shard ลบ id นั้น และหลัง `delete ... where` thread ของ router ตรวจทุก entry ของ collection กับ shard ที่ชี้ (`get [...] fields id, _gid` ทีละ 1,000) แล้วลบเฉพาะ entry ที่ยังชี้ที่เดิม (กันชนกับ rebalance ที่เพิ่งย้าย) |
| drop / index / compact / backup | ส่งทุก shard |

การแยก clause (`where`, `order by`, `limit`, `fields`, `group by`, ...) ทำจากข้อความคำสั่งที่ระดับนอกสุด (ข้าม string
และวงเล็บ) router จึงสร้างคำสั่งของ shard จากส่วนของคำสั่งเดิมได้โดยไม่ต้องแปลงกลับจาก plan connection ไปยัง shard
อยู่ใน pool ต่อ shard ทุกคำสั่งส่งให้ทุก shard ก่อนแล้วค่อยอ่านคำตอบ shard จึงทำงานพร้อมกัน

ไม่รองรับผ่าน router: join (เอกสารปลายทางอยู่คนละ shard), transaction ข้าม shard, เงื่อนไขบน `id`
และ `count_distinct` (รวมจากหลาย shard ไม่ได้ถ้าไม่ส่งค่าทั้งหมด)

## ทางเลือกที่ยังไม่ได้ทำ (roadmap)

| หัวข้อ | เหตุผล / แนวทาง |
| --- | --- |
| macOS / musl | เพิ่ม `src/platform/<os>/sys.dev` (kqueue หรือ poll, layout ของ rwlock ต่างจาก glibc) |
| epoll | Linux ใช้ `poll` ตอนนี้ ซึ่งเป็น O(จำนวน connection) ต่อรอบ เปลี่ยนเป็น epoll เมื่อมีหลักหมื่น connection |
| IOCP | WSAPoll เป็น O(จำนวน connection) ต่อรอบ เมื่อมีหลักหมื่น connection ต่อ worker ควรเปลี่ยนเป็น IOCP |
| group commit | รวบหลาย entry ต่อหนึ่งครั้งที่เขียน WAL เพื่อเพิ่ม throughput ของการเขียนแบบ durable |
