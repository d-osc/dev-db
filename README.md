# DevDB

DevDB เป็น document database แบบ realtime ที่เขียนด้วย [DevLang](https://github.com/d-osc/DevLang) ทั้งหมด
คอมไพล์เป็น native executable ไฟล์เดียว (`bin/devdb.exe` บน Windows, `bin/devdb` บน Linux) ไม่ต้องติดตั้ง runtime หรือ dependency เพิ่ม

| เป้าหมาย | DevDB ทำอย่างไร |
| --- | --- |
| 1. find / filter / search เร็วที่สุด | เก็บข้อมูลในหน่วยความจำแบบ **columnar** ใช้ dictionary encoding กับ string ทุกค่า (`city = "BKK"` เหลือแค่เทียบเลข) มี posting list ต่อค่า, bitmap filter ที่ C compiler vectorize ได้ และ full-text index ที่รองรับภาษาไทยด้วย bigram |
| 2. อ่าน/เขียนแบบ realtime | เขียนลงหน่วยความจำทันที (~1 µs ต่อเอกสาร) แล้วต่อท้าย WAL **`watch`** ส่ง event (insert/update/enter/leave/delete) ไปยัง client ทันทีที่ข้อมูลเปลี่ยน ทั้งผ่าน TCP และ Server-Sent Events |
| 3. ใช้ง่าย รองรับ AI agent | ภาษา query บรรทัดเดียว (DQL) ตอบเป็น JSON บรรทัดเดียว error มี `hint` และ "did you mean" ใช้ผ่าน TCP, HTTP (`curl`) หรือ **MCP server ในตัว** (`devdb mcp`) |
| 4. ผู้ใช้พร้อมกันจำนวนมาก | worker หลาย thread แต่ละตัวดูแลหลายพัน connection ด้วย non-blocking I/O, การอ่านขนานกันได้ทุก thread (read-write lock), ทดสอบแล้วที่ 1,000 connection พร้อมกัน |

## เริ่มใช้งาน

ต้องมี DevLang (`d`) และ Clang ใน PATH ตามที่ DevLang ต้องการสำหรับ native build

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

### Backup และ replication

```text
backup nightly.wal                                         # snapshot ลง data\backups\nightly.wal ขณะ server ทำงาน
devdb restore data\backups\nightly.wal --data data2         # ตอน server หยุด
devdb serve --port 7071 --replica-of 127.0.0.1:7070        # replica อ่านอย่างเดียว ตามข้อมูล leader แบบ realtime
```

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
find <coll> ... join <other> on <field> [= <other_field>] [as <name>]
begin | commit | rollback                    auth <token>
collections | describe <coll> | backup [name] | compact | ping | help
```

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

ทุกชุดทดสอบผ่าน network จริงกับ `bin/devdb` (รวม 146 เคส) และผ่านครบทั้งบน Windows และ Linux:

| ไฟล์ | เคส | ครอบคลุม |
| --- | ---: | --- |
| `test_server.py` | 52 | ทุกคำสั่ง, TCP/HTTP/SSE, watch, 20 writer + 20 reader พร้อมกัน, 500 connection, restart จาก WAL, compact |
| `test_recovery.py` | 7 | kill server ระหว่างเขียนหนัก (insert ที่ตอบ ok ต้องไม่หาย), WAL ที่บรรทัดสุดท้ายเขียนค้าง |
| `test_auth.py` | 15 | token เต็มสิทธิ์ / อ่านอย่างเดียว ทาง TCP, HTTP, shell และ MCP |
| `test_features.py` | 32 | nested field, array, ตัวเลขในคอลัมน์ int/float/ปนกัน, transaction (รวม 8 client พร้อมกันและ replay จาก WAL), join |
| `test_ecosystem.py` | 18 | dashboard, client Python/JS, backup และ restore |
| `test_replication.py` | 12 | snapshot, stream แบบ realtime, transaction, watch บน replica, leader restart |
| `test_mcp.py` | 10 | MCP protocol แบบเดียวกับที่ agent ใช้ |

## โครงสร้างโค้ด

| ไฟล์ | หน้าที่ |
| --- | --- |
| `src/main.dev` | CLI: `serve`, `shell`, `bench`, `load`, `mcp` |
| `src/server.dev` | network: accept, workers (WSAPoll), TCP line protocol, HTTP, SSE |
| `src/exec.dev` | catalog, รันคำสั่ง, realtime watch, WAL, compact |
| `src/engine.dev` | filter (bitmap / posting), sort, full-text search |
| `src/query.dev` | parser ของ DQL |
| `src/store.dev` | storage แบบ columnar, dictionary, posting list, text index |
| `src/json.dev` `text.dev` `strmap.dev` `vec.dev` `buf.dev` | JSON, tokenizer, hash dictionary, vector/bitmap, byte buffer |
| `src/repl.dev` | replication ฝั่ง follower |
| `src/conn.dev` `mcp.dev` `bench.dev` | สถานะ connection, MCP server, benchmark |
| `src/help.dev` `ui.dev` | สร้างจาก `docs/help.txt` และ `web/ui.html` ด้วย `tools/embed.py` |
| `clients/` | client library สำหรับ Python และ Node.js |
| `src/platform/windows/sys.dev` | ชั้น OS ของ Windows (Winsock + WSAPoll, SRW lock, CRT file I/O) |
| `src/platform/linux/sys.dev` | ชั้น OS ของ Linux (POSIX socket + poll, pthread rwlock, file I/O) |

รายละเอียดการออกแบบอยู่ใน [docs/DESIGN.md](docs/DESIGN.md)

## ข้อจำกัด

- Linux ต้องใช้ glibc (ใช้ layout ของ `pthread_rwlock_t` ของ glibc) ยังไม่รองรับ musl (Alpine) และ macOS
- ข้อมูลทั้งหมดต้องอยู่ในหน่วยความจำ (WAL ใช้กู้ข้อมูลตอนเริ่มระบบ)
- ยังไม่มี TLS: ถ้าเปิดให้เครื่องอื่นเข้า (`--host 0.0.0.0`) ให้ใช้ `--token` และวาง reverse proxy ที่ทำ TLS (เช่น Caddy, nginx) ไว้ข้างหน้า
- transaction ไม่มี isolation ระดับ snapshot: การอ่านภายใน transaction เห็นข้อมูลที่ commit แล้ว ไม่เห็นคำสั่งในคิวของตัวเอง
- join ได้ครั้งละหนึ่ง collection ต่อ query และใช้กับ `find` เท่านั้น
- replica อยู่ในหน่วยความจำ และรับ snapshot ใหม่ทั้งหมดทุกครั้งที่ต่อ leader (watcher บน replica จะได้ event `drop` ตอน resync)
- `search` ภาษาที่ไม่เว้นวรรค (ไทย จีน ญี่ปุ่น) อาจคืน `total` เป็นค่าประมาณ (`"total_is_estimate":true`) ส่วนเอกสารที่คืนมาตรวจแล้วว่าตรงจริง
- WAL เขียนครั้งละหนึ่ง entry ยังไม่ได้รวบหลาย entry เป็น group commit
