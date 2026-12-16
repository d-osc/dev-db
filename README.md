# DevDB

DevDB เป็น document database แบบ realtime แกนหลักเขียนด้วย [DevLang](https://github.com/d-osc/DevLang)
ใช้ C ช่วยตรวจใบรับรอง จัดการงบหน่วยความจำ และอ่านนาฬิกา monotonic บน Linux
คอมไพล์เป็น native executable ไฟล์เดียว (`bin/devdb.exe` บน Windows, `bin/devdb` บน Linux) ไม่ต้องติดตั้ง runtime หรือ dependency เพิ่ม

| เป้าหมาย | DevDB ทำอย่างไร |
| --- | --- |
| 1. find / filter / search เร็วที่สุด | เก็บข้อมูลในหน่วยความจำแบบ **columnar** ใช้ dictionary encoding กับ string ทุกค่า (`city = "BKK"` เหลือแค่เทียบเลข) มี posting list ต่อค่า, bitmap filter ที่ C compiler vectorize ได้ และ full-text index ที่รองรับภาษาไทยด้วย bigram |
| 2. อ่าน/เขียนแบบ realtime | เขียนลงหน่วยความจำทันที (~1 µs ต่อเอกสาร) แล้วต่อท้าย WAL **`watch`** ส่ง event (insert/update/enter/leave/delete) ไปยัง client ทันทีที่ข้อมูลเปลี่ยน ทั้งผ่าน TCP และ Server-Sent Events |
| 3. ใช้ง่าย รองรับ AI agent | ภาษา query บรรทัดเดียว (DQL) ตอบเป็น JSON บรรทัดเดียว error มี `hint` และ "did you mean" ใช้ผ่าน TCP, HTTP (`curl`) หรือ **MCP server ในตัว** (`devdb mcp`) |
| 4. ผู้ใช้พร้อมกันจำนวนมาก | worker หลาย thread แต่ละตัวดูแลหลายพัน connection ด้วย non-blocking I/O, การอ่านขนานกันได้ทุก thread (read-write lock), ทดสอบแล้วที่ 1,000 connection พร้อมกัน |

## เริ่มใช้งาน

binary สำเร็จรูปของ Windows x64/ARM64 และ Linux x86-64/ARM64 อยู่ใน [Releases](https://github.com/d-osc/dev-db/releases)
และใช้ผ่าน Docker ได้โดยไม่ต้อง build (ดู [Docker](#docker)) การ build เองต้องมี DevLang (`d`) และ Clang ใน PATH ตามที่ DevLang ต้องการสำหรับ native build

Windows (x64 / ARM64):

```powershell
.\build.ps1
.\bin\devdb.exe serve
```

Linux (glibc, x86-64 / ARM64) ต้องมี clang และ lld (หรือ gcc):

```sh
./build.sh
./bin/devdb serve
```

server ฟังที่ `127.0.0.1:7070` ใช้พอร์ตเดียวสำหรับ TCP line protocol และ HTTP และเก็บข้อมูลไว้ที่ `data\devdb.wal`

```powershell
.\bin\devdb.exe shell
```

```text
insert users {"name":"Ann","age":31,"city":"BKK","bio":"ชอบฐานข้อมูลที่เร็ว"}
insert users [{"name":"Bo","age":17,"city":"CNX"},{"name":"Cy","age":45,"city":"BKK"}]
find users where age >= 18 and city = "BKK" order by age desc limit 10
count users by city
search users "ฐานข้อมูล"
update users 2 {"age":18}
watch users where city = "BKK"
```

ผ่าน HTTP:

```powershell
curl.exe -d "find users where age > 30 fields name,age" http://127.0.0.1:7070/query
```

`GET /` แสดงคู่มือภาษา query ทั้งหมด ส่วน `GET /watch?q=users%20where%20age%20%3E%2030` เปิดสตรีม Server-Sent Events

**Web dashboard** อยู่ที่ http://127.0.0.1:7070/ui มีรายชื่อ collection, ช่องรัน query (ดูผลเป็นตารางหรือ JSON)
และแผง Live ที่แสดง event ของ `watch` แบบ realtime

<a id="docker"></a>

### Docker

ไม่ต้องติดตั้ง compiler: image ของ Linux รองรับ x86-64 และ ARM64 ค่าเริ่มต้นจำกัด **1 CPU core กับ RAM 1 GiB**
เก็บข้อมูลใน volume `devdb-data` และเปิดพอร์ตเฉพาะ `127.0.0.1:7070` ของเครื่องนั้น

```sh
git clone https://github.com/d-osc/dev-db.git
cd dev-db
docker compose up -d
curl http://127.0.0.1:7070/health      # {"ok":true,"status":"up"}
```

- ใช้ image อย่างเดียวโดยไม่ต้องมี source:
  `docker run -d --cpus 1 --memory 1g --memory-swap 1g -p 127.0.0.1:7070:7070 -v devdb-data:/data ghcr.io/d-osc/dev-db:0.1.0`
- สร้างจาก source เองด้วย `docker compose up -d --build` และตั้งชื่อ image เองด้วย `DEVDB_IMAGE=devdb:local docker compose up -d --build`
- `docker compose down` หยุดโดยไม่ลบข้อมูล ส่วน `docker compose down -v` ลบข้อมูลด้วย
- ใช้พอร์ตอื่นด้วย `DEVDB_PORT=7080 docker compose up -d` ก่อนเปิดให้เครื่องอื่นเชื่อม ให้เพิ่ม `--token` กับ TLS ใน `command` ผ่าน `compose.override.yaml`
- container รันเป็น user ที่ไม่มีสิทธิ์ บน root filesystem แบบอ่านอย่างเดียว ไม่มี capability และเขียนได้เฉพาะ `/data`

image สั่ง `serve` ด้วย `--sync always` และเพดาน `--query-memory-mb 64 --max-memory-mb 704 --max-rss-mb 832`
เมื่อ heap ใกล้เพดาน server ตอบ `memory limit exceeded` แก่งานเขียนก่อนที่ container จะถูก OOM kill และยังอ่านได้ตามปกติ
ในการทดสอบบนเครื่อง ARM64 หนึ่งเครื่อง ค่านี้รับได้ประมาณ 460,000 เอกสาร จำนวนจริงขึ้นกับช่อง ความยาวข้อความ และ index
เมื่อถึงเพดาน `delete`, `drop` และ `compact` ถูกปฏิเสธด้วย ให้ `docker compose restart` เพื่อคืนพื้นที่สำรองก่อน
หรือเพิ่ม `mem_limit` พร้อมค่าเพดานใน `command` แล้วค่อยลบข้อมูล ดู [จัดงบหน่วยความจำ](docs/OPERATIONS.md#memory)

### Client library

- Python: [clients/python/devdb.py](clients/python/devdb.py) (ใช้แค่ standard library)
- Node.js: [clients/js/devdb.mjs](clients/js/devdb.mjs) (ไม่มี dependency)

```python
from devdb import DevDB
db = DevDB("127.0.0.1", 7070)
db.insert("users", {"name": "Ann", "age": 31, "address": {"city": "BKK"}})
db.find("users", where='address.city = "BKK"', order_by="age desc", limit=10)
db.transaction(['update accounts 1 {"balance":70}', 'update accounts 2 {"balance":80}'])
for event in db.watch("users", where="age > 30"):
    print(event)
```

### ความปลอดภัย

```powershell
.\bin\devdb.exe serve --token "full-secret" --read-token "read-secret"
```

- client ทาง TCP ส่ง `auth <token>` ก่อน ส่วน HTTP ใช้ header `Authorization: Bearer <token>` หรือ `?token=`
- read token อ่านและ `watch` ได้อย่างเดียว เหมาะจะให้ AI agent ใช้
- `shell`, `mcp` และ `load` รับ `--token`

**TLS ในตัว** ไม่ต้องมี reverse proxy (Windows ใช้ SChannel, Linux ใช้ OpenSSL ถ้ามี `libssl-dev` ตอน build):

```powershell
.\bin\devdb.exe serve --tls-pfx server.pfx --tls-pass "pfx-password" --token "full-secret"   # Windows
./bin/devdb serve --tls-cert cert.pem --tls-key key.pem --token "full-secret"                 # Linux
.\bin\devdb.exe shell --tls                 # --tls-insecure ข้ามการตรวจ certificate (ใช้กับ cert ทดสอบ)
```

เมื่อเปิด TLS พอร์ตนั้นรับเฉพาะ TLS ทั้ง line protocol, HTTPS และ SSE ส่วน client library ใช้
`DevDB(..., tls=True)` (Python) หรือ `{ tls: true }` (Node.js) และ replica ใช้ `--leader-tls`

### เลือก leader อัตโนมัติและรอเสียงข้างมาก

โหมด **Raft สำหรับ staging** ใช้สมาชิกคงที่ 3 หรือ 5 โหนด รอให้ journal ลงดิสก์ครบอย่างน้อย 2 หรือ 3 โหนดตามลำดับ
ก่อนตอบว่าเขียนสำเร็จ ใช้ `GET /ready` เลือก leader สำหรับ connection ใหม่ เมื่อขาดเสียงข้างมากจะไม่ให้บริการอ่านเขียนข้อมูล
ดู [วิธีเริ่มคลัสเตอร์ ทดสอบ failover และข้อจำกัด](docs/RAFT.md) ต้องใช้โฟลเดอร์แยกจาก WAL เดิม
พอร์ตระหว่างโหนดบังคับ TLS พร้อมตรวจ SHA-256 ของใบรับรอง ย่อ journal ด้วย snapshot เมื่อสมาชิกทุกตัวตามทัน
ดู [ชุดทดสอบ 72 ชั่วโมง](docs/SOAK.md) ก่อนนำขึ้นระบบจริง

### Backup และ replication แบบเดิม

```text
backup nightly.wal                                         # snapshot ลง data\backups\nightly.wal ขณะ server ทำงาน
devdb restore data\backups\nightly.wal --data data2         # ตอน server หยุด
devdb serve --port 7071 --replica-of 127.0.0.1:7070        # replica อ่านอย่างเดียว ตามข้อมูล leader แบบ realtime
devdb serve --port 7071 --replica-of 127.0.0.1:7070 --data replica   # replica เก็บข้อมูลลงดิสก์ของตัวเองด้วย
```

replica จำตำแหน่งสุดท้ายใน log ที่ใช้แล้ว ต่อใหม่ (หรือ restart ด้วย `--data`) จึงรับเฉพาะส่วนที่ขาด
ถ้า epoch เปลี่ยนหรือ WAL ส่วนที่ต้องการอยู่ใน checkpoint ไปแล้ว จะรับ snapshot ใหม่
การทำ replication ด้วย `--replica-of` เป็นแบบ asynchronous ข้อมูลล่าสุดที่ leader ยืนยันแล้วอาจยังมาไม่ถึง replica
การสลับ leader ต้องแยกเครื่องเก่าออกจากระบบก่อน ดู [ขั้นตอนสลับ leader และตรวจข้อมูล](docs/OPERATIONS.md)

### เพดานหน่วยความจำ

```powershell
.\bin\devdb.exe serve --data data --query-memory-mb 64 --max-memory-mb 2048 --max-rss-mb 3072
```

ตัวอย่างจำกัดพื้นที่ทำงานของคำสั่งอ่านที่ 64 MiB และตรวจ heap 2 GiB กับ RAM ของ process 3 GiB ก่อนรับงาน
ค่าเริ่มต้นทั้งสามเป็น 0 (ปิด) เมื่อพื้นที่ไม่พอจะได้ `memory limit exceeded` เกณฑ์รวมเป็น soft limit
งานที่เริ่มแก้ข้อมูลแล้วอาจใช้เกินได้ระหว่างทำงาน
ดู [ขอบเขตการนับ การเผื่อพื้นที่ และ metrics](docs/OPERATIONS.md#memory)

### การดูแลระบบ

```powershell
.\bin\devdb.exe serve --data data --sync always --log-json --slow-query-ms 500
curl.exe http://127.0.0.1:7070/metrics
```

- `GET /metrics` ส่งสถิติแบบ Prometheus ถ้าเปิด token ให้ใช้ `Authorization: Bearer <token>` สิทธิ์อ่านก็เพียงพอ
- `--log-json` เขียน JSON ลง stderr หนึ่งบรรทัดต่อคำสั่งที่ผิดพลาดหรือใช้เวลานาน ระบุชื่อคำสั่งโดยละข้อความ query และค่าข้อมูล
- `--query-timeout-ms 30000` จำกัดเวลาอ่าน ส่วน `--max-rows 100000` จำกัดจำนวนที่ขอผ่าน find/search/get
  และ `--max-result-mb 256` ตรวจขนาดผลลัพธ์ต่อคำสั่ง ตั้งแต่ละค่าเป็น 0 เพื่อปิดข้อจำกัดนั้น
- หยุด server แล้วใช้ `devdb check --data data` เพื่อตรวจ WAL กับ checkpoint แบบอ่านอย่างเดียว
  ก่อนซ่อม อัปเกรด หรือนำไปใช้กับข้อมูลจริง ให้ดู [คู่มือปฏิบัติการ](docs/OPERATIONS.md)

### ข้อมูลใหญ่กว่า RAM

```powershell
.\bin\devdb.exe serve --data data --paged D:\devdb-pages
```

`--paged` วาง array ใหญ่ของทุก collection (คอลัมน์, posting list, dictionary, full-text และ sorted index)
ไว้บนไฟล์ที่ map เข้าหน่วยความจำ เมื่อ RAM ไม่พอ OS จะย้ายส่วนที่ไม่ค่อยใช้ลงไฟล์เหล่านี้เอง โดยไม่ต้องมี swap
ส่วนที่ใช้บ่อยยังอยู่ใน RAM จึงเร็วเท่าเดิม (`devdb bench --paged` ได้ตัวเลขใกล้เคียงแบบไม่ paged) ไฟล์เป็นที่พักชั่วคราว
ถูกลบเองเมื่อ process จบ (แม้ crash) ข้อมูลถาวรยังอยู่ใน WAL ตามปกติ `ping` แสดงขนาดที่ map อยู่ (`paged_mb`)

ทดสอบใน container Linux ที่จำกัดหน่วยความจำ 512 MB และไม่มี swap ด้วย `bench --rows 3000000` (ข้อมูลราว 1.4 GB):
แบบปกติถูก OOM kill ภายใน 4 วินาที ส่วนแบบ `--paged` ทำงานจนจบ query ส่วนใหญ่ยังอยู่ในระดับ 1–35 ms
และหน่วยความจำที่ OS ย้ายลงดิสก์ไม่ได้เหลือราว 1 MB (จึงไม่ถูก OOM kill ไม่ว่าข้อมูลจะใหญ่แค่ไหน)
แต่ bulk insert ช้าลงมาก (~2,100 docs/s) เพราะ OS ต้องเขียนและอ่านหน้าจากดิสก์ตลอดเวลา

### Sharding (หลายเครื่อง)

```powershell
devdb serve --port 7071 --data s1          # shard แต่ละตัวคือ DevDB server ปกติ
devdb serve --port 7072 --data s2
devdb router --port 7070 --shards 127.0.0.1:7071,127.0.0.1:7072
```

client ต่อ router เหมือนต่อ server ปกติ (TCP, HTTP, SSE, shell, MCP, client library)

- `insert` ลง shard ที่มีเอกสารน้อยที่สุด (router ถาม `ping` ทุก 2 วินาที) ส่วน bulk insert แบ่งเป็นก้อนละ shard
- id ที่ client เห็นเป็น id สากล = id ใน shard × 1024 + ลำดับของ shard ใน `--shards` (รองรับได้ถึง 1024 shard)
- **เพิ่ม shard ได้ภายหลัง**: เติม shard ใหม่ต่อท้าย `--shards` แล้วเริ่ม router ใหม่ id เดิมไม่เปลี่ยน
  และ shard ใหม่ (ว่าง) จะรับเอกสารใหม่ก่อนจนจำนวนใกล้เคียงตัวอื่น
- **`rebalance`** (ส่งให้ router): ย้ายเอกสารเก่าจาก shard ที่มีมากไป shard ที่มีน้อยทีละก้อน 1,000 เอกสารจนแต่ละ collection
  ต่างกันไม่เกินราว 0.1% **id ของเอกสารไม่เปลี่ยน** (เอกสารที่ย้ายจำ id เดิมไว้ในฟิลด์ภายใน `_gid` ซึ่ง router ไม่แสดง)
  ระหว่างย้ายแต่ละก้อน การเขียนผ่าน router รอสั้น ๆ จึงไม่มีการเขียนที่หาย การอ่านทำงานต่อได้ตลอด
  (วัดได้: ย้าย 66,875 เอกสารจาก 2 shard ไป shard ที่ 3 ใน 0.19 วินาทีบนเครื่องเดียว)
- `get` / `update` / `delete` ด้วย id ไปเฉพาะ shard เจ้าของ
- `find`, `count`, `search`, `stats`, `aggregate`, `update/delete where` และ `watch` ส่งทุก shard พร้อมกันแล้วรวมผล
  (ลำดับ `order by` และผล `aggregate` ตรงกับเครื่องเดียว)
- `--token` / `--read-token` ใช้กับ client ของ router ส่วน `--shard-token` และ `--shard-tls` ใช้ต่อ shard
- shard แต่ละตัวมี replica ของตัวเองได้ (`--replica-of`)

ผ่าน router ใช้ไม่ได้: `join`, transaction, เงื่อนไขบน `id` (เช่น `id > 5`) และ `count_distinct` (ตอบ error พร้อม hint)
ส่วน `search` คำนวณคะแนนต่อ shard ลำดับรวมจึงใกล้เคียงแต่ไม่เท่ากับเครื่องเดียวทุกครั้ง

### ข้อมูลหลายเทราไบต์

ค้นหาข้อมูลหลายเทราไบต์ให้เร็วเท่าเดิมได้เมื่อข้อมูลที่ถูกค้นอยู่ใน RAM ดังนั้นให้ **กระจายด้วย router ให้แต่ละ shard
มีข้อมูลพอดี RAM ของเครื่องนั้น** แล้วทุก query จะทำงานพร้อมกันทุก shard เวลาตอบจึงเท่ากับ shard ที่ช้าที่สุด
บวกเวลารวมผล ไม่โตตามขนาดข้อมูลรวม (`--paged` ใช้เป็นตัวกันพลาดเมื่อ shard ใดเกิน RAM ไม่ใช่วิธีหลัก เพราะ
query ที่ต้อง scan ข้อมูลบนดิสก์จะช้าตามความเร็วดิสก์)

- **ขนาดต่อ shard**: เอกสารแบบใน `devdb bench` ใช้ RAM ราว 460 B ต่อเอกสาร (1 ล้านเอกสาร ≈ 460 MB) เครื่อง RAM 256 GB
  จึงรับได้ราว 400 ล้านเอกสาร ลองวัดกับข้อมูลจริงด้วย `ping` (`docs`) และหน่วยความจำของ process
- **query ขนานภายใน shard**: `--query-threads N` (ค่าเริ่มต้น 4, `0` = ปิด) แบ่ง scan ขนาดใหญ่ (ตั้งแต่ราว 260,000 แถว),
  การเทียบ `contains` / `prefix` / ช่วงของสตริงกับ dictionary และการเรียง `order by ... limit` ให้หลาย thread ช่วยกัน
  `aggregate` (จัดกลุ่มและรวมค่าทีละช่วงแถวแล้วรวมผล), `stats`, `count ... by` และ `search` (สร้างผลลัพธ์ ตรวจข้อความ
  และให้คะแนนทีละช่วงแถว)
  ถ้า thread ทุกตัวกำลังช่วย query อื่นอยู่ query ใหม่จะทำเองทั้งหมด และ search จะแบ่งเฉพาะตอนเป็น query เดียวที่รันอยู่
  (แต่ละช่วงต้องอ่าน posting ซ้ำ) จึงไม่เสีย throughput ตอนมีผู้ใช้พร้อมกันมาก ผลของ search เท่ากับทำทีละ thread ทุกบิต
  ส่วนค่าเฉลี่ย/ผลรวมของทศนิยมใน aggregate และ stats อาจต่างกันในหลักท้าย ๆ (~1e-12) เพราะบวกต่างลำดับ

  | query (1 ล้านเอกสาร, Windows) | thread เดียว | `--query-threads 8` |
  | --- | ---: | ---: |
  | `count users where age > 30` | 0.44 ms | 0.26 ms |
  | `find users where age > 70 order by score desc limit 10` | 2.3 ms | 1.1 ms |
  | `count users where name contains "chai"` | 3.9 ms | 2.2 ms |
  | `count users where email prefix "user99"` | 4.1 ms | 2.4 ms |
  | `aggregate users group by city compute count(), avg(age), max(score)` | 8.7 ms | 4.6 ms |
  | `aggregate users where active = true group by city, age ... having` | 10.7 ms | 3.5 ms |
  | `search users "ฐานข้อมูล ทะเล" limit 10` | 1.9 ms | 1.3 ms |
  | `stats users score where active = true` | 2.4 ms | 0.8 ms |
  | `count users by city` | 0.78 ms | 0.51 ms |
  | query ผสม 8 client พร้อมกัน | 17,200 q/s | 18,600 q/s |
- **เริ่มระบบเร็ว**: server เขียน checkpoint แบบ binary (`devdb-<id>.ckpt`) เองทุกครั้งที่ WAL โตเกิน `--checkpoint-mb`
  (ค่าเริ่มต้น 256 MB, `0` = ปิด) ตอนเริ่ม server จะโหลด checkpoint ด้วยความเร็วอ่านดิสก์ แล้ว replay เฉพาะคำสั่งหลังจากนั้น
  **checkpoint ไม่หยุดการเขียน**: ข้อมูลถูกคัดลอกทีละก้อนเล็ก ๆ และแถวที่ถูกแก้ระหว่างนั้นถูกบันทึกแยก (copy-on-write ระดับแถว)
  การเขียนรอแค่ช่วงปิดท้ายสั้น ๆ (วัดได้ 18 ms กับ 2 ล้านเอกสารขณะมี 4 client เขียนต่อเนื่อง ทั้ง checkpoint ใช้ 320 ms)
  สั่งเองได้ด้วยคำสั่ง `checkpoint` replica ต่อได้ตามปกติ (epoch ไม่เปลี่ยน) และทำ checkpoint ของตัวเองด้วย
  `compact` สร้าง index ใหม่ (ล้างแถวที่ถูกลบและ entry ที่ค้าง) แล้วเขียน checkpoint โดยไม่หยุดการเขียนเช่นกัน
  (2 ล้านเอกสารขณะมี 4 client เขียน: compact 1.45 วินาที การเขียนรอสูงสุด 21 ms) และ epoch ไม่เปลี่ยน replica จึงไม่ต้อง resync
- **ทนเครื่องเสีย**: ให้แต่ละ shard มี replica (`--replica-of`) ของตัวเอง

ผลวัดบนเครื่องเดียว (Windows, 18 cores) ทุก shard รันบนเครื่องเดียวกันจึงแย่งกันใช้ CPU บนเครื่องแยกจะดีกว่านี้:

| shard | เอกสารรวม | email ไม่ซ้ำ | filter + order by + limit | count ช่วง | full-text | aggregate |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 500,000 | 0.10 ms | 2.6 ms | 1.3 ms | 3.1 ms | 5.3 ms |
| 2 | 1,000,000 | 0.12 ms | 3.1 ms | 1.2 ms | 3.0 ms | 5.2 ms |
| 4 | 2,000,000 | 0.16 ms | 3.6 ms | 1.4 ms | 3.1 ms | 6.0 ms |
| 8 | 4,000,000 | 0.25 ms | 4.6 ms | 1.4 ms | 3.4 ms | 7.1 ms |

ข้อมูลเพิ่ม 8 เท่า แต่เวลาตอบเพิ่มเพียง 1.0–1.8 เท่า (500,000 เอกสารต่อ shard, client ส่งทีละคำสั่ง)

การเริ่ม server ที่มี 2 ล้านเอกสาร (WAL 314 MB): replay WAL 11.3 วินาที, จาก checkpoint (598 MB) 1.0 วินาที

### ใช้กับ AI agent (MCP)

เปิด server ไว้ก่อน แล้วลงทะเบียน MCP server กับ Claude Code:

```powershell
claude mcp add devdb -- C:\path\to\dev-db\bin\devdb.exe mcp --port 7070
```

agent จะเห็น tool 3 ตัว:

- `devdb_schema`: แสดง collection และฟิลด์ทั้งหมด พร้อมชนิดข้อมูลและตัวอย่างค่า
- `devdb_query`: รันคำสั่ง DQL ได้หลายบรรทัดในครั้งเดียว
- `devdb_help`: แสดงคู่มือภาษาเต็ม

agent ที่ไม่รองรับ MCP ใช้ HTTP แทนได้ (`POST /query`)

## ภาษา query (DQL)

คู่มือเต็มอยู่ที่ [docs/help.txt](docs/help.txt) (เป็นข้อความเดียวกับที่คำสั่ง `help` ส่งกลับ) สรุปสั้น ๆ:

```text
insert <coll> {json} | [{json},...]          upsert <coll> on <field> {json}
get <coll> <id>|[ids] [fields a,b]           update <coll> <id> {json} | update <coll> where <cond> set {json}
find <coll> [where <cond>] [order by f [desc]] [limit n] [offset n] [fields a,b]
count <coll> [where <cond>] [by <field>]     stats <coll> <field> [where <cond>]
search <coll> "text" [where <cond>] [limit n]
delete <coll> <id>|[ids]|where <cond>        drop <coll>
watch <coll> [where <cond>]                  unwatch <id>
find <coll> ... join <other> on <field> [= <other_field>] [as <name>]   (หลาย join ต่อกันได้)
aggregate <coll> [where <cond>] group by a,b compute count(), avg(f), sum(f), min(f), max(f),
          count_distinct(f) [having <cond>] [order by x desc] [limit n]
index <coll> <field>                         drop index <coll> <field>       (sorted index ของตัวเลข)
begin | commit | rollback                    auth <token>
collections | describe <coll> | backup [name] | compact | ping | help
```

**SQL** ใช้ได้ด้วย (แปลเป็น DQL และคำตอบมี `"dql"` ให้ดูว่าแปลเป็นอะไร):

```sql
SELECT city, COUNT(*) AS n, AVG(age) FROM users WHERE age >= 18 GROUP BY city HAVING n > 10 ORDER BY n DESC LIMIT 5
SELECT o.total, u.name FROM orders o JOIN users u ON o.user_id = u.id WHERE o.total > 30
INSERT INTO users (name, age) VALUES ('Ann', 31)      UPDATE users SET vip = true WHERE age > 60
```

ภายใน transaction การอ่านเห็นคำสั่งที่อยู่ในคิวของตัวเองแล้ว (`"includes_uncommitted":N`) client อื่นเห็นหลัง `commit`

เงื่อนไขใช้ได้: `= != > >= < <=`, `in [..]`, `not in [..]`, `contains "x"`, `prefix "x"`, `exists`,
`missing`, `is null`, `and` / `or` / `not` / วงเล็บ ส่วน `id` ใช้เป็นฟิลด์ได้ด้วย
ฟิลด์ใน object ซ้อนใช้จุด (`address.city = "BKK"`) และ `tags = "sale"` ตรงกับ array ที่มีค่านั้นด้วย

ทุกคำตอบเป็น JSON บรรทัดเดียว:

```json
{"ok":true,"total":2,"count":2,"docs":[{"id":3,"name":"Cy","age":45},{"id":1,"name":"Ann","age":31}],"took_us":4}
{"ok":false,"error":"syntax error","detail":"...","near":"wher age > 3","hint":"send 'help' for the full syntax; ..."}
```

## ความเร็ว

วัดบน Snapdragon X2 Elite (18 cores), RAM 32 GB, Windows 11 ARM64 ด้วย build ปกติ (`.\build.ps1`)
ส่วน Linux วัดใน Docker container Ubuntu 24.04 ARM64 บนเครื่องเดียวกัน (`./build.sh`, clang 18 + ThinLTO;
build ด้วย gcc 13 + LTO ก็ผ่านทุกชุดทดสอบและได้ความเร็วใกล้เคียงกัน)

**Engine** (`devdb bench --rows 1000000`): 1 ล้านเอกสาร ไม่ผ่าน network

| คำสั่ง | Windows | Linux |
| --- | ---: | ---: |
| insert แบบ bulk (1,000 เอกสารต่อคำสั่ง รวม parse JSON และ text index) | 230,000–280,000 docs/s | ~285,000 docs/s |
| `get users 4242` | 0.8 µs | 0.8 µs |
| `find users where email = "user777@example.com"` (ค่าไม่ซ้ำ) | 7 µs | 8 µs |
| `find users where city = "Phuket" limit 10` (ตรง 62k แถว) | 0.15 ms | 0.2 ms |
| `count users where city = "Bangkok"` (ตรง 312k แถว) | 0.3 ms | 0.37 ms |
| `count users where age > 30` (scan 1M แถว) | 0.45 ms | 0.45 ms |
| `count users where age >= 25 and age < 35 and active = true` | 1.2 ms | 1.25 ms |
| `find users where city = "Phuket" and age > 40 limit 10` | 0.65 ms | 0.64 ms |
| `count users by city` | 0.8 ms | 0.9 ms |
| `search users "coffee travel" limit 10` | 0.9 ms | 0.9 ms |
| `search users "ฐานข้อมูล ทะเล" limit 10` | 1.9 ms | 1.8 ms |
| `find users order by score desc limit 10` (sorted index) | ~15 µs | – |
| `aggregate users group by city compute count(), avg(age), sum(score)` | ~15 ms | – |
| `update users 4242 {...}` / insert เอกสารเดียว | ~1 µs | ~1 µs |
| query ผสม อ่านพร้อมกัน 16 thread | ~30,000 queries/s | ~29,000 queries/s |

**ผ่าน network** (`devdb load`): server 8 workers, 256 connection พร้อมกัน, pipeline 16, ข้อมูล 200k เอกสาร

| คำสั่ง | Windows | Linux |
| --- | ---: | ---: |
| `get users 4242` | ~2,700,000 | ~4,500,000 |
| `find users where name = "user777"` | ~1,300,000 | – |
| `insert events {...}` (memory only) | ~940,000 | ~710,000 |
| `insert events {...}` (WAL, sync ทุก 100ms) | ~160,000 | – |
| `find users where city = "Phuket" and age > 40 limit 10` | ~30,000 (~47,000 เมื่อใช้ 16 workers) | ~28,000 |

throughput ของ filter query คงที่ตั้งแต่ 16 ถึง 1,000 connection ตัวเลขทั้งหมดขึ้นกับเครื่องและข้อมูล
ลองวัดบนเครื่องของคุณด้วย `devdb bench` และ `devdb load`

## การทดสอบ

```powershell
.\build.ps1                 # Linux: ./build.sh
python tests\run_all.py     # รันทุกชุด
```

ชุดทดสอบทั้ง 21 ชุดเริ่ม DevDB ในเครื่องและใช้โฟลเดอร์ข้อมูลชั่วคราว ตารางนี้รวมทั้งการทดสอบผ่าน network และคำสั่งแบบ offline

| ไฟล์ | เคส | ครอบคลุม |
| --- | ---: | --- |
| `test_server.py` | 52 | ทุกคำสั่ง, TCP/HTTP/SSE, watch, 20 writer + 20 reader พร้อมกัน, 500 connection, restart จาก WAL, compact |
| `test_recovery.py` | 7 | kill server ระหว่างเขียนหนัก (insert ที่ตอบ ok ต้องไม่หาย), WAL ที่บรรทัดสุดท้ายเขียนค้าง |
| `test_chaos.py` | ปรับได้ | สุ่ม DQL, SQL, JSON เทียบกับ Python และจำลอง process ล่มซ้ำ รวมการจำกัดขนาดไฟล์บน Linux |
| `test_integrity.py` | 20 | ตรวจและซ่อม WAL, checksum, การย้ายเวอร์ชันไฟล์ |
| `test_limits.py` | 10 | เวลาอ่าน จำนวนแถวและขนาดคำตอบ |
| `test_memory.py` | — | คืน heap และ lock เมื่ออ่านเกินงบ ทดสอบ RSS การขยายคอลัมน์ และเริ่มใหม่หลังปฏิเสธการเขียน |
| `test_raft.py` | — | 3 และ 5 โหนด TLS และ pin เลือก leader สลับเครื่อง ตรวจ watch ย่อและกู้ journal |
| `test_monitor.py` | — | สิทธิ์อ่าน metrics ตัวนับข้าม worker และการปกปิดข้อมูลใน log |
| `test_failover.py` | — | สลับ leader, ปฏิเสธ snapshot ที่ไม่ครบ และนำเครื่องเก่ากลับเป็น replica |
| `test_auth.py` | 15 | token เต็มสิทธิ์ / อ่านอย่างเดียว ทาง TCP, HTTP, shell และ MCP |
| `test_features.py` | 65 | nested field, array, int/float, transaction (อ่านเห็นคิวของตัวเอง, 8 client พร้อมกัน, replay), หลาย join, sorted index, aggregate |
| `test_sql.py` | 28 | SELECT/INSERT/UPDATE/DELETE, JOIN, GROUP BY/HAVING, LIKE/BETWEEN/IN, error |
| `test_ecosystem.py` | 18 | dashboard, client Python/JS, backup และ restore |
| `test_replication.py` | 20 | snapshot, stream แบบ realtime, transaction, watch บน replica, ต่อจากตำแหน่งเดิม, replica ที่มี `--data` |
| `test_tls.py` | 12 | TLS ของ line protocol, HTTPS, SSE, shell, MCP, load, replica และ client Python |
| `test_paged.py` | 14–16 | `--paged` ได้ผลเท่ากับแบบ RAM, drop คืนพื้นที่, กู้จาก WAL, ลบไฟล์เมื่อปิด |
| `test_checkpoint.py` | 53 | compact → restart ได้คำตอบเหมือนเดิม (RAM และ `--paged`), checkpoint หาย, checkpoint อัตโนมัติ, replica ต่อข้าม checkpoint ของ leader |
| `test_ckpt_live.py` | 36 | checkpoint และ compact ขณะ 4 client เขียนต่อเนื่อง: การเขียนไม่หยุดรอนาน, index ถูกต้องเท่ากับ compact ตอนเงียบ, restart ได้สถานะเดิมทุกอย่าง |
| `test_parallel.py` | 46 | `--query-threads 8` ได้คำตอบเท่ากับ thread เดียวทุกคำสั่ง (filter, order by, aggregate, stats, count by, search; 400,000 เอกสาร) รวม 12 client ใช้ pool พร้อมกัน |
| `test_router.py` | 77 | router 3 shard เทียบกับเครื่องเดียว: find/count/search/stats/aggregate/SQL, id, upsert, watch, auth, shard ล่ม, เพิ่ม shard, rebalance (รวมระหว่างมีการเขียน) |
| `test_mcp.py` | 10 | MCP protocol แบบเดียวกับที่ agent ใช้ |

## โครงสร้างโค้ด

| ไฟล์ | หน้าที่ |
| --- | --- |
| `src/main.dev` | CLI: `serve`, `router`, `shell`, `bench`, `load`, `mcp`, `restore`, `check`, `promote` |
| `src/monitor.dev` | Prometheus และ JSON log ของคำสั่งที่ช้าหรือผิดพลาด |
| `src/server.dev` | network: accept, workers (WSAPoll), TCP line protocol, HTTP, SSE |
| `src/exec.dev` | catalog, รันคำสั่ง, realtime watch, WAL, compact |
| `src/engine.dev` | filter (bitmap / posting), sort, full-text search, scan แบบขนาน |
| `src/par.dev` | pool ของ thread สำหรับ query ขนานภายใน shard (`--query-threads`) |
| `src/query.dev` `sql.dev` | parser ของ DQL และตัวแปล SQL → DQL |
| `src/index.dev` | sorted index ของตัวเลข (main ที่เรียงแล้ว + delta) |
| `src/raftwire.dev`, `src/platform/raftcert.c` | เข้ารหัส RPC และตรวจใบรับรองปลายทาง |
| `src/raft.dev`, `src/raftlog.dev` | เลือก leader ยืนยันการเขียนด้วยเสียงข้างมาก และกู้ journal |
| `src/platform/memory.c`, `src/platform/linux/clock.c` | ตัวนับ heap การยกเลิกคำสั่งอ่าน และนาฬิกาสำหรับจับเวลา |
| `src/page.dev` | หน่วยความจำบนไฟล์ที่ map (`--paged`) |
| `src/router.dev` | sharding: กระจายคำสั่งและรวมผลจากหลาย shard |
| `src/ckpt.dev` | checkpoint แบบ binary ที่ไม่หยุดการเขียน (เขียนตอน checkpoint/compact อ่านตอนเริ่ม server) |
| `src/stream.dev` | การเชื่อมต่อฝั่ง client (TLS หรือไม่ก็ได้) ของ shell, mcp, load, replica และ router |
| `src/store.dev` | storage แบบ columnar, dictionary, posting list, text index |
| `src/json.dev` `text.dev` `strmap.dev` `vec.dev` `buf.dev` | JSON, tokenizer, hash dictionary, vector/bitmap, byte buffer |
| `src/repl.dev` | replication ฝั่ง follower |
| `src/conn.dev` `mcp.dev` `bench.dev` | สถานะ connection, MCP server, benchmark |
| `src/help.dev` `ui.dev` | สร้างจาก `docs/help.txt` และ `web/ui.html` ด้วย `tools/embed.py` |
| `clients/` | client library สำหรับ Python และ Node.js |
| `src/platform/windows/sys.dev` | ชั้น OS ของ Windows (Winsock + WSAPoll, SRW lock, CRT file I/O) |
| `src/platform/linux/sys.dev` | ชั้น OS ของ Linux (POSIX socket + poll, pthread rwlock, file I/O) |
| `src/platform/*/tls/tls.dev` | TLS: SChannel (Windows), OpenSSL (Linux), `none` เมื่อ build ไม่มี libssl |

รายละเอียดการออกแบบอยู่ใน [docs/DESIGN.md](docs/DESIGN.md)

## ข้อจำกัด

- Linux ต้องใช้ glibc (ใช้ layout ของ `pthread_rwlock_t` ของ glibc) ยังไม่รองรับ musl (Alpine) และ macOS
  binary ของ Linux ใน release build บน Ubuntu 24.04 จึงต้องมี glibc 2.39 ขึ้นไปและ `libssl3` สำหรับ TLS
  ระบบที่เก่ากว่าให้ build ด้วย `build.sh` หรือใช้ image ของ Docker
- `compact` ระหว่างที่มีการเขียนอาจทิ้งคำจากข้อความระหว่างทางของแถวที่ถูกแก้ซ้ำระหว่าง compact ไว้ใน full-text index เล็กน้อย
  (ผลค้นหายังถูกต้อง เพราะแถวเหล่านั้นถูกตรวจกับข้อความจริงเสมอ) และ compact ครั้งถัดไปจะล้างออก
- `--paged` ทำให้ข้อมูลใหญ่กว่า RAM ได้ แต่ query ที่ต้อง scan ข้อมูลที่ไม่อยู่ใน RAM จะช้าตามความเร็วดิสก์
- transaction ไม่มี isolation ระดับ snapshot: อ่านเห็นข้อมูลที่ commit แล้วรวมกับคิวของตัวเอง แต่ไม่ได้กันการเขียนของ client อื่นระหว่างทาง
- join ทำงานในเครื่องเดียว (ผ่าน router ใช้ไม่ได้) และฝั่ง "หลายเอกสาร" คืนได้สูงสุด 100 เอกสารต่อแถว
- ต้องไม่สลับลำดับใน `--shards` และระหว่าง `rebalance` ควรเขียนผ่าน router เท่านั้น (การเขียนตรงไปที่ shard ไม่ถูกพักระหว่างย้าย)
- router จำตำแหน่งของเอกสารที่ถูกย้ายไว้ในตาราง id → shard (โหลดใหม่จาก shard ทุกครั้งที่เริ่ม router) จึงไปที่ shard ที่ถูกต้องได้เลย
  ถ้าตารางไม่รู้ (เช่นถูกย้ายโดย router ตัวอื่น) จะถามทุก shard หนึ่งรอบแล้วจำไว้ `ping` แสดง `moved_ids` และ `id_fallbacks`
  เอกสารที่ถูกลบออกจากตารางเอง: `delete` ด้วย id และ `drop` ทันที, `delete ... where` ภายในราว 2 วินาที (router ตรวจกับ shard)
  ส่วน event `delete` ของ watch ที่มาจากการย้ายซ้ำครั้งที่สองขึ้นไปจะแสดง id ตามตำแหน่งชั่วคราว
- `search` ภาษาที่ไม่เว้นวรรค (ไทย จีน ญี่ปุ่น) อาจคืน `total` เป็นค่าประมาณ (`"total_is_estimate":true`) ส่วนเอกสารที่คืนมาตรวจแล้วว่าตรงจริง
- WAL เขียนครั้งละหนึ่ง entry ยังไม่ได้รวบหลาย entry เป็น group commit

## License

MIT ดูข้อความเต็มใน [LICENSE](LICENSE)
