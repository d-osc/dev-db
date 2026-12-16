"""สุ่ม DQL/SQL/JSON และตรวจทุก transaction หลังหยุด server ซ้ำระหว่าง checkpoint"""
import http.client
import json
import operator
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import tempfile
import time

import test_server as ts


def random_queries(c, rng, count):
    alphabet = 'ab กขฮ日🐘\n\t"\\/'
    docs = [{"v": rng.randint(-200, 200), "k": rng.randrange(6),
             "note": "".join(rng.choices(alphabet, k=rng.randrange(12)))} for _ in range(96)]
    r = c.q("insert samples " + json.dumps(docs, ensure_ascii=False))
    assert r.get("count") == len(docs), r
    for i, doc in enumerate(docs, 1):
        doc["id"] = i
    assert c.q("find samples limit 100")["docs"] == docs
    ops = {"=": operator.eq, ">": operator.gt, "<=": operator.le, "<": operator.lt, ">=": operator.ge}
    for i in range(count):
        op = rng.choice(list(ops))
        v, k, n = rng.randint(-225, 225), rng.randrange(6), rng.randint(1, 40)
        clause = f"v {op} {v} and k = {k}"
        want = [d for d in docs if ops[op](d["v"], v) and d["k"] == k][:n]
        for prefix in ["find samples", "SELECT * FROM samples"]:
            q = f"{prefix} where {clause} limit {n}"
            r = c.q(q)
            assert r.get("docs") == want, (q, r, want)
    # HTTP กำหนดขอบเขตข้อความได้ชัดเจนแม้ JSON ขาดวงเล็บหรือเครื่องหมายคำพูด
    h = http.client.HTTPConnection("127.0.0.1", ts.PORT, timeout=5)
    try:
        for i in range(min(count, 100)):
            bad = rng.choice([f"find samples where v {rng.choice(list(ops))}",
                              f"SELECT * FROM samples WHERE k = {rng.randrange(6)} AND",
                              'insert samples {"v":' + str(i) + ', "k":}'])
            h.request("POST", "/query", bad)
            resp = h.getresponse()
            result = json.loads(resp.read())
            assert resp.status == 400 and result.get("ok") is False, (bad, result)
    finally:
        h.close()
    assert c.q("count samples")["count"] == len(docs)
    return docs


def verify(c, docs, n):
    assert c.q("find samples limit 100")["docs"] == docs
    for coll in ("debits", "credits"):
        got = c.q(f"find {coll} limit {n + 1}")["docs"]
        assert got == [{"id": i + 1, "seq": i} for i in range(n)], (coll, n, got[-3:])


def restart_test(rng, cycles, count):
    with tempfile.TemporaryDirectory() as d:
        n = 0
        for cycle in range(cycles + 1):
            p = ts.start(d, ("--sync", "always"))
            c = other = None
            try:
                c = ts.Client()
                if cycle == 0:
                    docs = random_queries(c, rng, count)
                else:
                    verify(c, docs, n)
                if cycle == cycles:
                    break
                for _ in range(rng.randrange(2, 9)):
                    assert c.q("begin")["ok"]
                    for coll in ("debits", "credits"):
                        assert c.q(f'insert {coll} {{"seq":{n}}}')["queued"]
                    assert c.q("commit")["committed"] == 2
                    n += 1
                assert c.q("begin")["ok"]
                assert c.q('insert credits {"seq":-1}')["queued"]
                other = ts.Client()
                other.send(rng.choice(["checkpoint", "compact"]))
                time.sleep(rng.uniform(0, .004))
                assert p.poll() is None, p.stdout.read()
            finally:
                ts.stop(p)
                p.stdout.close()
                if c:
                    c.close()
                if other:
                    other.close()


def write_limit():
    """จำกัดขนาดไฟล์ของ process ทดสอบเท่านั้น ไม่ต้องเติมข้อมูลจนดิสก์เต็ม"""
    import resource

    def restrict_file_size():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (4096, 4096))

    with tempfile.TemporaryDirectory() as d:
        # ข้อมูลและ backup เก่าเขียนได้เต็มไฟล์ก่อนเริ่มจำกัดขนาด
        p = ts.start(d)
        try:
            c = ts.Client()
            assert c.q('insert t {"n":1}')["ok"]
            assert c.q('insert big {"s":"' + "y" * 8192 + '"}')["ok"]
            assert c.q("backup safe.wal")["ok"]
            assert c.q("checkpoint")["ok"]
            c.close()
        finally:
            ts.stop(p)
        backup = Path(d) / "backups" / "safe.wal"
        before = backup.read_bytes()
        wal = Path(d) / "devdb.wal"
        original = wal.read_bytes()
        r = subprocess.run([ts.EXE, "restore", backup, "--data", d, "--force"],
                           preexec_fn=restrict_file_size, capture_output=True, timeout=5)
        assert r.returncode != 0 and wal.read_bytes() == original
        p = subprocess.Popen([ts.EXE, "serve", "--port", str(ts.PORT), "--data", d, "--sync", "always"],
                             preexec_fn=restrict_file_size, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            for _ in range(100):
                try:
                    c = ts.Client()
                    break
                except OSError:
                    time.sleep(.05)
            else:
                raise RuntimeError("limited server did not start")
            assert not c.q("backup safe.wal")["ok"] and backup.read_bytes() == before
            assert not c.q("checkpoint")["ok"] and wal.read_bytes() == original
            assert c.q('insert t {"n":2}')["ok"]
            try:
                c.q('insert t {"s":"' + "x" * 8192 + '"}')
                raise AssertionError("unexpected reply after WAL failure")
            except (EOFError, ConnectionResetError):
                pass
            c.close()
            assert p.wait(timeout=5) != 0 and b"WAL write failed" in p.stderr.read()
            assert (Path(d) / "devdb.wal").stat().st_size == 4096
        finally:
            ts.stop(p)
            p.stderr.close()
        p = ts.start(d)
        try:
            c = ts.Client()
            assert c.q("find t")["docs"] == [{"id": 1, "n": 1}, {"id": 2, "n": 2}]
            assert c.q("get big 1")["docs"][0]["s"] == "y" * 8192
            c.close()
        finally:
            ts.stop(p)


if __name__ == "__main__":
    seed = int(os.getenv("DEVDB_TEST_SEED", "176"))
    cycles = int(os.getenv("DEVDB_CRASH_CYCLES", "4"))
    count = int(os.getenv("DEVDB_RANDOM_CASES", "120"))
    print(f"seed={seed}, cycles={cycles}, cases={count}", flush=True)
    restart_test(random.Random(seed), cycles, count)
    if sys.platform == "linux":
        write_limit()
    print(f"{count} randomized query pairs and {cycles} crash cycles passed" +
          (", including file size limit" if sys.platform == "linux" else ""))
