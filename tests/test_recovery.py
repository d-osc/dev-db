"""ทดสอบการกู้ข้อมูลหลัง process ล่ม

1. ฆ่า server (kill) ระหว่างมีการเขียนหนักจาก 8 client: ทุก insert ที่ได้คำตอบ ok ต้องยังอยู่หลัง restart
2. WAL ที่บรรทัดสุดท้ายเขียนค้าง (ไม่มี newline) ต้องถูกตัดทิ้ง และไม่ปนกับคำสั่งถัดไป

รัน: python tests/test_recovery.py [path/to/devdb.exe]
"""
import os
import shutil
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_server as ts  # noqa: E402

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    passed += bool(cond)
    failed += not cond
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f" {detail}"))


def main():
    data = tempfile.mkdtemp(prefix="devdb-recovery-")
    print("kill during writes")
    srv = ts.start(data)
    acked = {}
    stop = threading.Event()

    def writer(k):
        c = ts.Client()
        n = 0
        try:
            while not stop.is_set():
                r = c.q(f'insert crash {{"k":{k},"n":{n}}}')
                if r.get("ok"):
                    acked[k] = n + 1
                n += 1
        except Exception:
            pass

    threads = [threading.Thread(target=writer, args=(k,)) for k in range(8)]
    for t in threads:
        t.start()
    time.sleep(1.5)
    ts.stop(srv)          # ล่มกลางคัน
    stop.set()
    for t in threads:
        t.join()
    total_acked = sum(acked.values())
    srv = ts.start(data)
    try:
        c = ts.Client()
        r = c.q("count crash")
        check(f"all {total_acked} acknowledged inserts survived", r["count"] >= total_acked, (r, total_acked))
        r = c.q("count crash by k")
        ok = all(next(g["count"] for g in r["groups"] if g["k"] == k) >= acked[k] for k in acked)
        check("per-client sequence complete", ok, r)
        # ลำดับต่อเนื่อง: n ของแต่ละ client ต้องไม่มีช่องว่าง
        gaps = []
        for k in acked:
            rr = c.q(f"stats crash n where k = {k}")
            if rr["max"] != rr["count"] - 1:
                gaps.append((k, rr))
        check("no gaps in per-client sequences", not gaps, gaps[:2])
        c.close()
    finally:
        ts.stop(srv)

    print("torn WAL tail")
    wal = os.path.join(data, "devdb.wal")
    with open(wal, "ab") as f:
        f.write(b'drop cras')          # คำสั่งที่เขียนไม่จบ
    srv = ts.start(data)
    try:
        out = b""
        c = ts.Client()
        r = c.q('insert crash {"after":true}')
        check("insert after torn tail", r["ok"], r)
        c.close()
    finally:
        ts.stop(srv)
        out = srv.stdout.read()
    check("startup reports the dropped tail", b"incomplete last entry of 9 bytes" in out, out)
    with open(wal, "rb") as f:
        content = f.read()
    check("torn bytes removed from WAL", b"drop cras" not in content and content.endswith(b"\n"), content[-60:])
    srv = ts.start(data)
    try:
        c = ts.Client()
        r = c.q("count crash where after = true")
        check("state after second restart", r["count"] == 1, r)
        c.close()
    finally:
        ts.stop(srv)
    shutil.rmtree(data, ignore_errors=True)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
