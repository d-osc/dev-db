# การทดสอบ DevDB แบบ Raft

โหมดนี้เหมาะกับการทดลองใน staging ใช้กลุ่มคงที่ 3 หรือ 5 โหนด แต่ละโหนดมีข้อมูลทั้งชุด
เลือก leader อัตโนมัติเมื่อมีเสียงข้างมาก การเปิด `--replica-of` แบบเดิมยังเป็น asynchronous และต้องสลับ leader เอง

| จำนวนโหนด | จำนวนที่ต้องเขียน journal และ fsync สำเร็จรวม leader | จำนวนที่หยุดพร้อมกันได้ |
| ---: | ---: | ---: |
| 3 | 2 | 1 |
| 5 | 3 | 2 |

leader รอเสียงข้างมากก่อนนำคำสั่งไปเปลี่ยนข้อมูลและแจ้ง watcher เมื่อใช้ transaction การตอบ `queued`
หมายถึงเก็บไว้ที่ connection เท่านั้น คำสั่งทั้งหมดจะรวมเป็นหนึ่งรายการเมื่อส่ง `commit`
การตอบสำเร็จไม่รับประกันว่า follower ทุกตัวได้รับข้อมูลทันที

## เตรียม TLS สำหรับโหนด

**รุ่นนี้บังคับ TLS ที่พอร์ต Raft ทุกเครื่อง** การเชื่อมต่อไปยังโหนดอื่นตรวจช่วงเวลาของใบรับรองและ SHA-256
ของใบรับรองปลายทางแบบ DER ก่อนส่ง token ผู้รับตรวจ token ร่วมของคลัสเตอร์ภายใน TLS การตรวจตัวตนของ server
ใช้ pin ที่กำหนดแทนการตรวจชื่อ DNS ด้วย CA ส่วน client ของ Raft ใช้ token ร่วม จึงยังไม่มี mTLS แยกตัวตนรายเครื่อง
ดู API ที่ใช้ตรวจใบรับรองของ [SChannel](https://learn.microsoft.com/en-us/windows/win32/secauthn/querycontextattributes--schannel)
และ [OpenSSL](https://docs.openssl.org/3.0/man3/SSL_get_peer_certificate/)

1. เตรียมใบรับรอง server และ private key แยกแต่ละโหนด เก็บ private key เฉพาะเครื่องที่เป็นเจ้าของ
   Linux ใช้ PEM และต้อง build พร้อม OpenSSL ส่วน Windows ใช้ PFX พร้อมรหัสผ่าน พอร์ต client ยังตั้งค่า TLS แยกต่างหาก
2. คำนวณ SHA-256 จากไฟล์ใบรับรองที่ได้จากช่องทางที่เชื่อถือได้ ใช้เฉพาะใบรับรองของ server ตัวแรก
   บน Linux ใช้ `openssl x509 -in node1.pem -outform DER | openssl dgst -sha256` ใน bash แล้วนำมาเฉพาะเลขฐานสิบหก 64 ตัว
   บน Windows ใช้ `(Get-FileHash -Algorithm SHA256 .\node1.cer).Hash` เมื่อไฟล์ .cer เป็น DER อยู่แล้ว
   ห้ามใช้ hash ของไฟล์ PEM หรือ PFX โดยตรง
3. ตั้ง `DEVDB_RAFT_PINS` เป็นค่า hash เรียงตาม id คั่นด้วยจุลภาค ไม่มีช่องว่างและไม่มีเครื่องหมายคั่นภายใน hash
   ทุกเครื่องใช้รายการเดียวกัน ตรวจเวลาของทุกเครื่องก่อนเปิดระบบ
4. เมื่อต้องอัปเกรดจากรุ่นไม่เข้ารหัสหรือเปลี่ยน pin ให้วางแผนหยุดเขียน สำรองข้อมูล หยุดทุกเครื่อง
   แล้วเริ่มทุกโหนดด้วย config ชุดเดียวกัน เก็บโฟลเดอร์เดิมไว้สำหรับย้อนกลับ รุ่นเก่าอ่าน journal หลังย่อไม่ได้
   อย่าเปิดรุ่นเก่าและใหม่พร้อมกันในกลุ่มเดียวกัน

## เปิดคลัสเตอร์ทดสอบบนเครื่องเดียว

ใช้โปรแกรมรุ่นเดียวกันทั้งกลุ่ม กำหนดตัวแปรสภาพแวดล้อม `DEVDB_RAFT_TOKEN` เป็นค่าสุ่ม 16–64 ไบต์
และ `DEVDB_CLIENT_TOKEN` เป็นอีกค่าหนึ่งสำหรับ client ใช้ค่าชุดเดียวกันในทุกหน้าต่าง
ตัวอย่าง PowerShell ส่งค่าให้โปรแกรมผ่าน argument จึงต้องจำกัดสิทธิ์การดู command line ของ process ด้วย

เตรียม `node1.pfx` ถึง `node3.pfx` และตั้ง `DEVDB_RAFT_PFX_PASS` ในแต่ละหน้าต่างตามไฟล์ที่ใช้
เปิด PowerShell สามหน้าต่างที่โฟลเดอร์โปรเจกต์ รันบล็อกนี้ในแต่ละหน้าต่าง โดยเปลี่ยน `$id` เป็น 1, 2 และ 3 ตามลำดับ

```powershell
$id = 1
$peers = '127.0.0.1:8101,127.0.0.1:8102,127.0.0.1:8103'
if (!$env:DEVDB_RAFT_TOKEN -or !$env:DEVDB_CLIENT_TOKEN -or !$env:DEVDB_RAFT_PINS -or !$env:DEVDB_RAFT_PFX_PASS) { throw 'กรุณาตั้งค่า token, pins และรหัส PFX ก่อน' }
.\bin\devdb.exe serve --data "node$id" --port (7100 + $id) `
  --raft-id $id --raft-peers $peers --raft-token $env:DEVDB_RAFT_TOKEN `
  --raft-tls-pfx "node$id.pfx" --raft-tls-pass $env:DEVDB_RAFT_PFX_PASS `
  --raft-pins $env:DEVDB_RAFT_PINS --raft-compact-mb 256 --token $env:DEVDB_CLIENT_TOKEN
```

- แต่ละโหนดใช้โฟลเดอร์ใหม่แยกกันและใช้ดิสก์ที่เก็บข้อมูลได้เมื่อ process หยุด
  ห้ามใช้โฟลเดอร์ WAL เดิมหรือเปลี่ยน id และลำดับสมาชิกระหว่าง restart
- `--raft-id` เริ่มจาก 1 ตามตำแหน่งใน `--raft-peers` ซึ่งต้องตรงกันทุกตัว โหนดฟังพอร์ต Raft ที่ IPv4 ของตัวเองในรายการ
  พอร์ต client แยกต่างหากและฟังที่ `127.0.0.1` โดยปริยาย เปลี่ยนด้วย `--host` เมื่อต้องเชื่อมต่อข้ามเครื่อง
- สำหรับ Linux แทนตัวเลือก PFX ด้วย `--raft-tls-cert node1.pem --raft-tls-key node1.key` เปลี่ยนชื่อไฟล์ตามเครื่อง
  จำกัดการเข้าถึงพอร์ต Raft ไว้เฉพาะสมาชิก อย่าเปิดสู่อินเทอร์เน็ต
- ตัวอย่างบนเครื่องเดียวทดสอบกรณี process หยุดได้ ถ้าเครื่องหรือดิสก์เสียอาจเสียทั้งกลุ่ม
  การทดสอบหลายเครื่องควรแยกเครื่อง ดิสก์ และแหล่งจ่ายไฟตามความเสี่ยงที่ต้องการรองรับ

## ตรวจบทบาทและลองสลับ leader

จากหน้าต่างที่สี่ ตรวจทุกพอร์ต แล้วใช้พอร์ตที่ตอบ 200 เปิด shell

```powershell
foreach ($port in 7101..7103) {
  curl.exe -s -o NUL -w "$port %{http_code}\n" "http://127.0.0.1:$port/ready"
}
.\bin\devdb.exe shell --port 7101 --token $env:DEVDB_CLIENT_TOKEN
```

เปลี่ยน 7101 ตามผลที่ได้ ใน shell ลองส่งทีละบรรทัด

```text
ping
insert demo {"note":"before failover"}
count demo
```

1. ดู `node_id`, `role`, `leader_id`, `term` และ `commit_index` จาก `ping` ค่า `quorum` คือจำนวนเสียงที่ต้องใช้
2. หยุด process ของ leader หลัง insert ตอบสำเร็จ ตรวจ `/ready` ซ้ำจนพบ leader ใหม่
   เชื่อมต่อใหม่ เทียบ `term` และรัน `find demo` ตรวจเอกสารที่เพิ่งเขียน
3. เริ่มเครื่องเดิมด้วยคำสั่งเดิมและดิสก์เดิม ตรวจว่า `applied_index` ตามทัน `commit_index` ของ leader เมื่อหยุดเขียน
4. ลองหยุดสองโหนดจากสามโหนด เครื่องที่เหลือควรปฏิเสธการอ่านข้อมูลและการเขียน
   เปิดโหนดเดิมกลับมาให้ครบ ตรวจข้อมูลอีกครั้ง ใช้ `python tests/test_raft.py` เพื่อทดสอบซ้ำอัตโนมัติ

## การเชื่อมต่อของแอป

- `GET /health` ตรวจว่า process ตอบ HTTP ได้ ส่วน `GET /ready` ในโหมด Raft ตอบ 200 เมื่อ leader
  ได้รับการยืนยันจากเสียงข้างมากในรอบใหม่และมีรายการที่ commit ใน term นี้แล้ว กรณีอื่นตอบ 503
  ตั้ง load balancer ให้ใช้ `/ready` บนพอร์ต client และส่ง connection ใหม่ไปยังเครื่องที่ตอบ 200
- เมื่อ connection หลุด ให้เชื่อมต่อใหม่ ยืนยันตัวตนและตั้ง watch ใหม่ โหมดนี้รับ watch เฉพาะ collection ที่มีอยู่แล้ว ตรวจข้อมูลอีกครั้งเพื่อชดเชย event ระหว่างหลุด
  ไม่มีการย้าย session หรือ transaction ข้ามเครื่อง อาจมีช่วงที่ไม่มีเครื่องใดพร้อม
- การอ่านข้อมูลและเขียนผ่าน leader เท่านั้น เมื่อพบ `not leader or no quorum` ให้ตรวจ leader อีกครั้ง
  `leader_id` เป็นข้อมูลล่าสุดที่โหนดรู้ ค่า 0 หมายถึงยังไม่ทราบ การส่งคำสั่งตรงไปที่ follower จะไม่ถูกส่งต่อเอง
- ถ้าได้รับ `commit uncertain; verify before retrying` หรือหลุดก่อนเห็นคำตอบ การเขียนอาจสำเร็จแล้ว
  ตรวจผลกับ leader ใหม่ด้วยรหัสธุรกรรมของแอปก่อนส่งซ้ำ โดยเฉพาะ insert ที่สร้าง id ใหม่
  ถ้าเข้าคิวคำสั่งไม่สำเร็จ ให้ rollback ทั้ง transaction ก่อนเริ่มใหม่
- ติดตาม `devdb_raft_term`, `devdb_raft_leader_id`, `devdb_raft_last_index`, `devdb_raft_commit_index`,
  `devdb_raft_applied_index` และ `devdb_raft_journal_bytes` จาก `/metrics` บนแต่ละเครื่อง

## ย่อ journal

- ใช้ `compact` บน leader ด้วยสิทธิ์เต็ม ตรวจ `snapshot_index` และ `journal_bytes` ใน `ping` ของแต่ละเครื่อง
  `--raft-compact-mb 256` เป็นค่าเริ่มต้นอัตโนมัติ หน่วย MiB กำหนด 0 เพื่อปิดเฉพาะการทำอัตโนมัติ
- การเขียนปกติใช้เสียงข้างมาก ส่วนการย่อรอให้ **ทุกโหนด** บันทึกข้อมูลถึงตำแหน่ง commit ล่าสุด
  ถ้าสมาชิกตามหลัง ระบบยังต้องใช้ log เก่าในการส่งข้อมูล จึงอาจใช้ดิสก์เกินค่า trigger ได้
  คำสั่ง manual อาจตอบ error ระหว่างรอ ให้ตรวจโหนดที่ตามหลังและลองใหม่เมื่อทั้งกลุ่มพร้อม
- leader สร้าง `devdb-<index>.ckpt` ก่อนเปลี่ยน `devdb.raft` แบบ atomic แล้วจึงลบ checkpoint เก่า
  journal ใหม่เก็บ id และรายชื่อสมาชิก, term, vote, index และ term ของ snapshot พร้อม checksum
  การตอบสำเร็จของ `compact` ยืนยันการย่อบน leader โหนดอื่นสร้าง snapshot ของตัวเองตาม heartbeat
  ตรวจ `devdb_raft_snapshot_index`, `devdb_raft_snapshot_failures_total` และขนาด journal ทุกเครื่อง
- การทำ snapshot ถือ Raft lock จึงอาจเพิ่ม latency หรือทำให้เกิดการเลือกตั้งในช่วงที่ดิสก์ทำงานช้า
  เผื่อพื้นที่ว่างสำหรับ snapshot ใหม่และชุดเดิมพร้อมกัน เมื่อสำรองไฟล์ตอนปิดระบบให้คัดลอกทั้งโฟลเดอร์
  ห้ามแยก journal จาก checkpoint ที่อ้างถึง

ดู [การทดสอบต่อเนื่อง 72 ชั่วโมง](SOAK.md) สำหรับการทดลองบน staging หลายเครื่อง

## ขอบเขตการกู้ข้อมูล

`devdb.raft` บันทึกสมาชิก term การลงคะแนน รายการคำสั่งและตำแหน่ง commit แยกจาก WAL
ระบบตรวจ checksum ตัดส่วนท้ายที่เขียนไม่ครบ และใช้เฉพาะรายการที่ commit แล้วเพื่อสร้างข้อมูลเมื่อ restart
หาก checksum ผิด ให้รักษาไฟล์เดิมไว้และตรวจสาเหตุก่อน ห้ามลบ journal แล้วเริ่มโหนดเปล่าด้วย id เดิมในกลุ่มที่ใช้งานอยู่
เพราะจะเสียประวัติการโหวตและรายการที่เคยยืนยัน

- ยังไม่มีการเปลี่ยนสมาชิก การย้ายข้อมูลเดิมเข้า Raft อัตโนมัติ หรือการส่ง snapshot ไปกู้เครื่องที่เสียดิสก์ทั้งลูก
  ถ้าสมาชิกขาดหายไปนาน ให้ติดตามขนาด journal และพื้นที่ว่างจนกลับมาตามทัน
- ใช้ `backup demo.wal` บน leader เพื่อส่งออกข้อมูล แล้วทดลอง [restore แยกเป็น standalone](OPERATIONS.md)
  ไฟล์นี้ไม่เก็บสถานะ consensus จึงใช้แทน journal ของสมาชิกไม่ได้
- ไม่รองรับ `checkpoint`, `_replicate`, `_put` หรือใช้ร่วมกับ `--memory`, `--replica-of`,
  `--repair`, `--sync`, `--checkpoint-mb` และ router ใน process เดียวกัน คำสั่ง `check` และ `promote` ใช้กับ WAL ปกติ
- รายการเดียวรวมทั้ง transaction และไบต์ประเภทต้องไม่เกิน 64 MiB เมื่อมีคำสั่งเขียนในคิว ให้ commit หรือ rollback ก่อนอ่าน
  วัดผลกับขนาดคำสั่งจริงและเครือข่ายจริง เพราะ RPC มี timeout และเปิด TCP connection ใหม่ต่อครั้ง
