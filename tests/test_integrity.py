"""checksum ของ WAL และ checkpoint: ไฟล์เสียหายต้องถูกตรวจพบ ไม่ใช่โหลดข้อมูลผิดเงียบ ๆ

รัน: python tests/test_integrity.py [path/to/devdb]
"""
import glob
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_server as ts  # noqa: E402

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    passed += bool(cond)
    failed += not cond
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f" {str(detail)[:300]}"))


def start(d, *extra):
    p = subprocess.Popen([ts.EXE, "serve", "--port", str(ts.PORT), "--data", d, "--checkpoint-mb", "0", *extra],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(100):
        if p.poll() is not None:
            return p, None
        try:
            c = ts.Client(ts.PORT)
            c.q("ping")
            return p, c
        except OSError:
            time.sleep(0.05)
    return p, None


def stop(p, c):
    if c:
        c.close()
    p.kill()
    p.wait()


def run_check(d):
    r = subprocess.run([ts.EXE, "check", "--data", d], capture_output=True, timeout=60)
    return r.returncode, (r.stdout + r.stderr).decode(errors="replace")


def fill(d):
    p, c = start(d)
    for i in range(50):
        c.q('insert t {"n": %d, "s": "value %d"}' % (i, i))
    c.q("begin")
    c.q('update t 1 {"n": 100}')
    c.q('insert t {"n": 999}')
    c.q("commit")
    c.q("delete t 2")
    stop(p, c)


def flip(path, line_index):
    """เปลี่ยนตัวอักษรหนึ่งตัวในบรรทัดที่ line_index (นับจาก 0) ของไฟล์"""
    data = open(path, "rb").read().split(b"\n")
    ln = bytearray(data[line_index])
    ln[11] ^= 0x01  # ตัวอักษรหลังคำนำหน้า "~HHHHHHHH "
    data[line_index] = bytes(ln)
    open(path, "wb").write(b"\n".join(data))


def main():
    root = tempfile.mkdtemp(prefix="devdb-int-")
    try:
        print("WAL")
        d = os.path.join(root, "a")
        fill(d)
        wal = os.path.join(d, "devdb.wal")
        lines = open(wal, "rb").read().split(b"\n")[:-1]
        check("every log line carries a checksum", all(l.startswith(b"~") or l.startswith(b"#") for l in lines), lines[:3])
        code, out = run_check(d)
        info = json.loads(out.strip().splitlines()[-1]) if code == 0 else {}
        check("devdb check on a healthy directory", code == 0 and info.get("documents") == 50, out)
        size = os.path.getsize(wal)
        # กลางไฟล์เสีย
        flip(wal, 11)
        p, c = start(d)
        msg = p.stdout.read().decode(errors="replace") if c is None else ""
        check("a damaged line in the middle stops the server with a clear error", c is None and "damaged" in msg and "--repair" in msg, msg)
        stop(p, c)
        code, out = run_check(d)
        check("devdb check reports the damage", code != 0 and "damaged" in out, out)
        check("check does not modify the file", os.path.getsize(wal) == size)
        p, c = start(d, "--repair")
        check("--repair starts and keeps the records before the damage", c is not None and c.q("count t")["count"] == 9, c and c.q("count t"))
        if c:
            c.q('insert t {"n": 7777}')
        stop(p, c)
        p, c = start(d)
        check("after --repair the log is clean and new writes survive", c is not None and c.q("count t where n = 7777")["count"] == 1)
        stop(p, c)

        print("torn last line")
        d = os.path.join(root, "b")
        fill(d)
        wal = os.path.join(d, "devdb.wal")
        n_lines = len(open(wal, "rb").read().split(b"\n")) - 1
        flip(wal, n_lines - 1)
        p, c = start(d)
        # บรรทัดสุดท้ายคือ "delete t 2": ถูกตัดทิ้ง เอกสาร 2 จึงยังอยู่ (50 + 1)
        check("a bad checksum on the last line is treated as a torn write", c is not None and c.q("count t")["count"] == 51, c and c.q("count t"))
        stop(p, c)

        print("checkpoint")
        d = os.path.join(root, "c")
        fill(d)
        p, c = start(d)
        c.q("compact")
        stop(p, c)
        ck = glob.glob(os.path.join(d, "devdb-*.ckpt"))[0]
        data = bytearray(open(ck, "rb").read())
        check("checkpoint format 4 with a checksum", data[:8] == b"DEVDBCK4")
        code, out = run_check(d)
        check("check passes on a healthy checkpoint", code == 0, out)
        data[len(data) // 2] ^= 0x40
        open(ck, "wb").write(bytes(data))
        p, c = start(d)
        msg = p.stdout.read().decode(errors="replace") if c is None else ""
        check("a damaged checkpoint stops the server", c is None and "damaged" in msg, msg)
        stop(p, c)
        code, out = run_check(d)
        check("devdb check reports the damaged checkpoint", code != 0 and "damaged" in out, out)

        print("older formats")
        d = os.path.join(root, "d")
        os.makedirs(d)
        open(os.path.join(d, "devdb.wal"), "w").write('#epoch 5\ninsert t {"n": 1}\ninsert t {"n": 2}\n')
        p, c = start(d)
        check("a WAL written before checksums still loads", c is not None and c.q("count t")["count"] == 2)
        if c:
            c.q('insert t {"n": 3}')
        stop(p, c)
        p, c = start(d)
        check("old and new lines mix in one file", c is not None and c.q("count t")["count"] == 3)
        assert c.q("checkpoint")["ok"]
        stop(p, c)
        info = json.loads(run_check(d)[1])
        check("checkpoint migrates legacy WAL", (info["wal_version"], info["checkpoint_version"], info["documents"]) == (1, 4, 3), info)
        ck = next(Path(d).glob("*.ckpt"))
        # รุ่น 3 มี layout เดียวกัน แต่ไม่มี checksum 8 ไบต์ท้ายไฟล์
        ck.write_bytes(b"DEVDBCK3" + ck.read_bytes()[8:-8])
        info = json.loads(run_check(d)[1])
        check("version 3 checkpoint remains readable", info["checkpoint_version"] == 3 and info["documents"] == 3)
        ck.write_bytes(b"DEVDBCK9" + ck.read_bytes()[8:])
        check("unknown checkpoint version rejected", run_check(d)[0] != 0)
        wal = Path(d) / "devdb.wal"
        wal.write_bytes(b"#wal 999\ninsert t {}\n")
        p, c = start(d, "--repair")
        check("unknown WAL version rejected even with repair", c is None and run_check(d)[0] != 0 and wal.read_bytes() == b"#wal 999\ninsert t {}\n")
        stop(p, c)
        wal.write_bytes(b"#wal 1\n")
        check("partial header rejected", run_check(d)[0] != 0)
        wal.write_bytes(b"backup surprise.wal\n")
        check("check cannot execute administrative commands", run_check(d)[0] != 0 and not (Path(d) / "backups").exists())
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
