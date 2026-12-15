# DevDB

DevDB เป็น document database แบบ realtime ที่เขียนด้วย [DevLang](https://github.com/d-osc/DevLang) ทั้งหมด
คอมไพล์เป็น native executable ไฟล์เดียว (`bin/devdb.exe`) ไม่ต้องติดตั้ง runtime หรือ dependency เพิ่ม

| เป้าหมาย | DevDB ทำอย่างไร |
| --- | --- |
| 1. find / filter / search เร็วที่สุด | เก็บข้อมูลในหน่วยความจำแบบ **columnar** ใช้ dictionary encoding กับ string ทุกค่า (`city = "BKK"` เหลือแค่เทียบเลข) มี posting list ต่อค่า, bitmap filter ที่ C compiler vectorize ได้ และ full-text index ที่รองรับภาษาไทยด้วย bigram |
| 2. อ่าน/เขียนแบบ realtime | เขียนลงหน่วยความจำทันที (~1 µs ต่อเอกสาร) แล้วต่อท้าย WAL **`watch`** ส่ง event (insert/update/enter/leave/delete) ไปยัง client ทันทีที่ข้อมูลเปลี่ยน ทั้งผ่าน TCP และ Server-Sent Events |
| 3. ใช้ง่าย รองรับ AI agent | ภาษา query บรรทัดเดียว (DQL) ตอบเป็น JSON บรรทัดเดียว error มี `hint` และ "did you mean" ใช้ผ่าน TCP, HTTP (`curl`) หรือ **MCP server ในตัว** (`devdb mcp`) |
| 4. ผู้ใช้พร้อมกันจำนวนมาก | worker หลาย thread แต่ละตัวดูแลหลายพัน connection ด้วย non-blocking I/O, การอ่านขนานกันได้ทุก thread (SRW lock), ทดสอบแล้วที่ 1,000 connection พร้อมกัน |

## เริ่มใช้งาน

ต้องมี DevLang (`d`) และ Clang ใน PATH ตามที่ DevLang ต้องการสำหรับ native build

```powershell
.\build.ps1
.\bin\devdb.exe serve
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
collections | describe <coll> | compact | ping | help
```

เงื่อนไขใช้ได้: `= != > >= < <=`, `in [..]`, `not in [..]`, `contains "x"`, `prefix "x"`, `exists`,
`missing`, `is null`, `and` / `or` / `not` / วงเล็บ ส่วน `id` ใช้เป็นฟิลด์ได้ด้วย

ทุกคำตอบเป็น JSON บรรทัดเดียว:

```json
{"ok":true,"total":2,"count":2,"docs":[{"id":3,"name":"Cy","age":45},{"id":1,"name":"Ann","age":31}],"took_us":4}
{"ok":false,"error":"syntax error","detail":"...","near":"wher age > 3","hint":"send 'help' for the full syntax; ..."}
```

## ความเร็ว

วัดบน Snapdragon X2 Elite (18 cores), RAM 32 GB, Windows 11 ARM64 ด้วย build ปกติ (`.\build.ps1`)

**Engine** (`devdb bench --rows 1000000`): 1 ล้านเอกสาร ไม่ผ่าน network

| คำสั่ง | เวลาเฉลี่ย |
| --- | ---: |
| insert แบบ bulk (1,000 เอกสารต่อคำสั่ง รวม parse JSON และ text index) | ~270,000 docs/s |
| `get users 4242` | 0.8 µs |
| `find users where email = "user777@example.com"` (ค่าไม่ซ้ำ) | 7 µs |
| `find users where city = "Phuket" limit 10` (ตรง 62k แถว) | 0.15 ms |
| `count users where city = "Bangkok"` (ตรง 312k แถว) | 0.28 ms |
| `count users where age > 30` (scan 1M แถว) | 0.8 ms |
| `find users where city = "Phuket" and age > 40 limit 10` | 1.0 ms |
| `count users by city` | 0.8 ms |
| `search users "coffee travel" limit 10` | 0.9 ms |
| `search users "ฐานข้อมูล ทะเล" limit 10` | 1.9 ms |
| `update users 4242 {...}` / insert เอกสารเดียว | ~1 µs |
| query ผสม อ่านพร้อมกัน 16 thread | ~24,000 queries/s |

**ผ่าน network** (`devdb load`): server 8 workers, 256 connection พร้อมกัน, pipeline 16, ข้อมูล 200k เอกสาร

| คำสั่ง | requests/s |
| --- | ---: |
| `get users 4242` | ~2,700,000 |
| `find users where name = "user777"` | ~1,300,000 |
| `insert events {...}` (memory only) | ~940,000 |
| `insert events {...}` (WAL, sync ทุก 100ms) | ~160,000 |
| `find users where city = "Phuket" and age > 40 limit 10` | ~30,000 (ได้ ~47,000 เมื่อใช้ 16 workers) |

throughput ของ filter query คงที่ตั้งแต่ 16 ถึง 1,000 connection ตัวเลขทั้งหมดขึ้นกับเครื่องและข้อมูล
ลองวัดบนเครื่องของคุณด้วย `devdb bench` และ `devdb load`

## การทดสอบ

```powershell
.\build.ps1
python tests\test_server.py
python tests\test_mcp.py
```

`test_server.py` (52 เคส) ทดสอบผ่าน network จริง ครอบคลุมทุกคำสั่ง, TCP/HTTP/SSE, realtime watch,
20 writer กับ 20 reader พร้อมกัน, 500 connection ค้างเปิด, การ restart จาก WAL และ compact
`test_mcp.py` ทดสอบ MCP protocol แบบเดียวกับที่ agent ใช้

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
| `src/conn.dev` `mcp.dev` `bench.dev` `help.dev` | สถานะ connection, MCP server, benchmark, ข้อความ help |
| `src/sys.dev` | ชั้น OS ของ Windows (memory, lock, file, socket) |

รายละเอียดการออกแบบอยู่ใน [docs/DESIGN.md](docs/DESIGN.md)

## ข้อจำกัดของ v0.1

- ทำงานบน Windows เท่านั้น (ชั้น OS อยู่ใน `src/sys.dev` ไฟล์เดียว การพอร์ตไป Linux คือเขียนไฟล์นี้ใหม่ด้วย POSIX)
- ข้อมูลทั้งหมดต้องอยู่ในหน่วยความจำ (WAL ใช้กู้ข้อมูลตอนเริ่มระบบ)
- ยังไม่มี authentication และ TLS: ค่าเริ่มต้นจึงฟังแค่ `127.0.0.1` ถ้าจะเปิดให้เครื่องอื่นเข้า (`--host 0.0.0.0`) ควรมี proxy หรือ firewall คั่น
- ไม่มี transaction ข้ามหลายคำสั่ง (แต่ละคำสั่ง atomic ภายใน collection เดียว รวม bulk insert และ `update ... where`)
- object/array ที่ซ้อนกันเก็บเป็น JSON และใช้ `contains` ได้ แต่ยัง filter ด้วยฟิลด์ย่อย (`address.city`) ไม่ได้
- `search` ภาษาที่ไม่เว้นวรรค (ไทย จีน ญี่ปุ่น) อาจคืน `total` เป็นค่าประมาณ (`"total_is_estimate":true`) ส่วนเอกสารที่คืนมาตรวจแล้วว่าตรงจริง
- WAL เขียนครั้งละหนึ่งคำสั่ง ยังไม่ได้รวบหลายคำสั่งเป็น group commit
