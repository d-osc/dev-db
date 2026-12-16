"""ทดสอบ checkpoint แบบ binary: compact → restart ต้องได้คำตอบเหมือนเดิมทุกคำสั่ง

รัน: python tests/test_checkpoint.py [path/to/devdb]
"""
import glob
import json
import os
import random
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


def start(args):
    p = subprocess.Popen([ts.EXE, "serve", "--port", str(ts.PORT), *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(200):
        try:
            c = ts.Client(ts.PORT)
            c.q("ping")
            return p, c
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(p.stdout.read().decode(errors="replace"))


def stop(p, c):
    c.close()
    p.kill()
    p.wait()


QUERIES = [
    "count docs",
    'count docs where city = "Tokyo"',
    "find docs where n > 1500 order by score desc limit 5",
    "find docs where address.zip = 10110 limit 3",
    'find docs where tags = "red" order by n limit 4 fields n, tags',
    'search docs "ฐานข้อมูล" limit 3 fields n',
    'search docs "alpha" where city = "Lima" limit 3',
    'count docs where note prefix "no"',
    "find docs order by score limit 3 fields n, score",
    "aggregate docs group by city compute count() as c, avg(score) as s order by city",
    "get docs [1, 7, 500, 2999]",
    "describe docs",
    "collections",
    "count other",
]


def answers(c):
    out = []
    for q in QUERIES:
        r = c.q(q)
        r.pop("took_us", None)
        out.append(r)
    return out


def load(c):
    rnd = random.Random(11)
    cities = ["Tokyo", "Lima", "Oslo", "Paris"]
    batch = []
    for i in range(3000):
        d = {"n": i, "city": rnd.choice(cities), "score": rnd.random() * 100, "address": {"zip": 10100 + i % 20},
             "tags": rnd.sample(["red", "green", "blue"], 2), "text": rnd.choice(["alpha beta", "ฐานข้อมูลเร็ว", "gamma"])}
        if i % 7 == 0:
            d["note"] = "note %d" % i
        batch.append(json.dumps(d, ensure_ascii=False))
        if len(batch) == 500:
            c.q("insert docs [" + ",".join(batch) + "]")
            batch = []
    c.q("delete docs where n % 1 = 0 and n < 0")
    c.q("delete docs [3, 4, 5]")
    c.q('update docs where city = "Oslo" set {"score": 1.5}')
    c.q("index docs score")
    c.q('insert other {"x": 1}')


def bulk(c, start, k, tag):
    body = ",".join(json.dumps({"n": start + i, "pad": "x" * 200, "tag": tag}) for i in range(k))
    r = c.q("insert big [" + body + "]")
    assert r["ok"], r


def wait_for(fn, timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if fn():
                return True
        except (OSError, KeyError, ValueError):
            pass
        time.sleep(0.1)
    return False


def auto_checkpoint():
    print("automatic checkpoint")
    d = tempfile.mkdtemp(prefix="devdb-auto-")
    rd = os.path.join(d, "replica")
    lp, rp = ts.PORT, ts.PORT + 1
    procs = []
    try:
        p, c = start(["--data", d, "--checkpoint-mb", "1"])
        procs.append(p)
        rep = subprocess.Popen([ts.EXE, "serve", "--port", str(rp), "--replica-of", f"127.0.0.1:{lp}", "--data", rd,
                                "--checkpoint-mb", "1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(rep)
        check("replica connects", wait_for(lambda: ts.Client(rp).q("ping").get("connected")))
        for k in range(10):
            bulk(c, k * 1000, 1000, "a")
        check("checkpoint starts by itself when the WAL passes the limit", wait_for(lambda: c.q("ping")["checkpoints"] >= 1), c.q("ping"))
        ping = c.q("ping")
        check("the WAL is small again", ping["wal_mb"] < 1 and os.path.getsize(os.path.join(d, "devdb.wal")) < 1000000, ping)
        check("one checkpoint file", len(glob.glob(os.path.join(d, "devdb-*.ckpt"))) == 1)
        before = ping["epoch"]
        c.q("update big where n < 50 set {\"tag\": \"b\"}")
        check("epoch stays the same (replicas keep streaming)", c.q("ping")["epoch"] == before)
        r = ts.Client(rp)
        check("replica follows across the leader's checkpoint",
              wait_for(lambda: r.q("count big")["count"] == 10000 and r.q('count big where tag = "b"')["count"] == 50), r.q("count big"))
        check("replica checkpoints its own WAL too", wait_for(lambda: r.q("ping")["checkpoints"] >= 1), r.q("ping"))
        r.close()
        # replica หยุด → leader เขียนน้อยกว่าเกณฑ์ → replica ต่อจากตำแหน่งเดิม
        rep.kill()
        rep.wait()
        c.q('insert big {"n": 99999, "tag": "while-away"}')
        rep = subprocess.Popen([ts.EXE, "serve", "--port", str(rp), "--replica-of", f"127.0.0.1:{lp}", "--data", rd,
                                "--checkpoint-mb", "1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(rep)
        check("replica restarts from its checkpoint and catches up",
              wait_for(lambda: ts.Client(rp).q('count big where tag = "while-away"')["count"] == 1
                       and ts.Client(rp).q("count big")["count"] == 10001))
        # replica หยุดระหว่างที่ leader ทำ checkpoint → ต้องได้ snapshot และข้อมูลครบ
        rep.kill()
        rep.wait()
        for k in range(6):
            bulk(c, 20000 + k * 1000, 1000, "c")
        check("leader checkpoints again", wait_for(lambda: c.q("ping")["checkpoints"] >= 2))
        rep = subprocess.Popen([ts.EXE, "serve", "--port", str(rp), "--replica-of", f"127.0.0.1:{lp}", "--data", rd,
                                "--checkpoint-mb", "1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(rep)
        check("replica that missed a checkpoint resyncs completely",
              wait_for(lambda: ts.Client(rp).q("count big")["count"] == 16001, 20))
        want = answers_big(c)
        stop(p, c)
        p, c = start(["--data", d, "--checkpoint-mb", "1"])
        procs.append(p)
        check("leader restart: checkpoint + WAL tail", answers_big(c) == want, (answers_big(c), want))
        c.close()
    finally:
        for p in procs:
            p.kill()
            p.wait()
        shutil.rmtree(d, ignore_errors=True)


def answers_big(c):
    out = []
    for q in ["count big", 'count big where tag = "b"', "find big order by n desc limit 3 fields n, tag", "get big [1, 500, 16001]"]:
        r = c.q(q)
        r.pop("took_us", None)
        out.append(r)
    return out


def main():
    for mode in [[], ["--paged", "PAGES"]]:
        d = tempfile.mkdtemp(prefix="devdb-ckpt-")
        args = ["--data", d] + [a.replace("PAGES", os.path.join(d, "pages")) for a in mode]
        print("checkpoint" + (" with --paged" if mode else ""))
        try:
            p, c = start(args)
            load(c)
            before = answers(c)
            r = c.q("compact")
            check("compact writes a checkpoint", r["ok"] and len(glob.glob(os.path.join(d, "devdb-*.ckpt"))) == 1, r)
            wal = open(os.path.join(d, "devdb.wal"), encoding="utf-8").read()
            check("the WAL only holds markers after compact", wal.startswith("#wal 1\n") and "#epoch" in wal and "#ckpt" in wal and "_put" not in wal, wal[:200])
            # compact ล้างแถวที่ถูกลบออกจาก full-text index: คะแนน search อาจเปลี่ยนเล็กน้อย ที่เหลือต้องเท่าเดิม
            compacted = answers(c)
            check("same answers after compact (except search scores)",
                  [a for q, a in zip(QUERIES, before) if not q.startswith("search")] ==
                  [a for q, a in zip(QUERIES, compacted) if not q.startswith("search")])
            before = compacted
            stop(p, c)
            p, c = start(args)
            after = answers(c)
            for q, a, b in zip(QUERIES, before, after):
                check("restart from checkpoint: " + q[:55], a == b, (a, b))
            # เขียนต่อหลัง checkpoint แล้ว restart: checkpoint + ส่วนท้ายของ WAL
            c.q('insert docs {"n": 9001, "city": "Tokyo", "text": "alpha"}')
            c.q("delete docs [1]")
            want = answers(c)
            stop(p, c)
            p, c = start(args)
            check("checkpoint + WAL tail", answers(c) == want)
            first = glob.glob(os.path.join(d, "devdb-*.ckpt"))
            c.q("compact")
            want = answers(c)
            second = glob.glob(os.path.join(d, "devdb-*.ckpt"))
            check("a new compact replaces the old checkpoint", len(second) == 1 and second != first, (first, second))
            stop(p, c)
            p, c = start(args)
            check("restart after the second compact", answers(c) == want)
            stop(p, c)
            # checkpoint ที่หายไป: ต้องแจ้ง error ชัดเจน ไม่เริ่มด้วยข้อมูลว่าง
            for f in glob.glob(os.path.join(d, "devdb-*.ckpt")):
                os.rename(f, f + ".moved")
            p = subprocess.Popen([ts.EXE, "serve", "--port", str(ts.PORT), *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            out = p.communicate(timeout=20)[0].decode(errors="replace")
            check("a missing checkpoint stops the server with a clear error", p.returncode != 0 and "checkpoint" in out, out)
        finally:
            shutil.rmtree(d, ignore_errors=True)
    auto_checkpoint()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
