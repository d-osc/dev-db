"""checkpoint ขณะมีการเขียนต่อเนื่อง: การเขียนต้องไม่หยุดรอนาน และ restart ต้องได้สถานะสุดท้ายเหมือนเดิมทุกอย่าง

รัน: python tests/test_ckpt_live.py [path/to/devdb]
"""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_server as ts  # noqa: E402

passed = failed = 0
ROWS = int(os.environ.get("DEVDB_LIVE_ROWS", "300000"))


def check(name, cond, detail=""):
    global passed, failed
    passed += bool(cond)
    failed += not cond
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f" {str(detail)[:300]}"))


def start(d):
    p = subprocess.Popen([ts.EXE, "serve", "--port", str(ts.PORT), "--data", d, "--checkpoint-mb", "0"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(600):
        try:
            c = ts.Client(ts.PORT)
            c.q("ping")
            return p, c
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("server did not start")


WORDS = ["alpha", "beta", "gamma", "delta", "ฐานข้อมูล", "ทะเล", "coffee", "travel"]


def doc(rnd, i):
    d = {"n": i, "city": rnd.choice(["Tokyo", "Lima", "Oslo", "Rome"]), "score": rnd.random() * 100,
         "text": " ".join(rnd.choice(WORDS) for _ in range(3)), "tags": rnd.sample(["a", "b", "c", "d"], 2)}
    if i % 5 == 0:
        d["meta"] = {"zip": 10000 + i % 50}
    return d


def writer(seed, stop, lat, errors, counter):
    rnd = random.Random(seed)
    c = ts.Client(ts.PORT)
    i = 0
    while not stop.is_set():
        k = rnd.random()
        if k < 0.5:
            q = "insert docs " + json.dumps(doc(rnd, 1000000 * seed + i), ensure_ascii=False)
        elif k < 0.8:
            q = 'update docs %d {"score": %f, "w": %d, "new_field_%d": true}' % (rnd.randint(1, ROWS), rnd.random(), seed, seed)
        elif k < 0.9:
            q = 'update docs where n = %d set {"city": "Paris", "text": "เปลี่ยน %d"}' % (rnd.randint(0, ROWS - 1), i)
        else:
            q = "delete docs %d" % rnd.randint(1, ROWS)
        t0 = time.perf_counter()
        r = c.q(q)
        lat.append(time.perf_counter() - t0)
        if not r.get("ok"):
            errors.append(r)
        if k < 0.5 and i % 97 == 0:
            c.q("insert side%d {\"i\": %d}" % (seed, i))
        i += 1
        counter[0] += 1
    c.close()


QUERIES = [
    "count docs", 'count docs where city = "Paris"', "count docs where w exists", "stats docs score",
    "find docs order by score desc limit 5", "find docs where meta.zip = 10010 order by n limit 5",
    'search docs "ฐานข้อมูล" limit 3 fields n', 'count docs where text contains "เปลี่ยน"',
    "aggregate docs group by city compute count() as c, avg(score) as s order by city",
    "get docs [1, 2, 3, 100, 299999]", "collections", "describe docs",
]


def answers(c):
    out = []
    for q in QUERIES:
        r = c.q(q)
        r.pop("took_us", None)
        if q.startswith("search"):
            r.pop("docs", None)  # คะแนนอาจต่างเล็กน้อยเพราะ posting ซ้ำของแถวที่ถูกแก้ระหว่าง checkpoint
        out.append(r)
    return out


def same_estimate(a, b):
    """คำตอบเทียบเท่ากัน โดยยอมให้ total ที่เป็นค่าประมาณต่างกันได้ไม่เกิน 1% (เอกสารที่คืนมาตรวจแล้วว่าตรงจริงเสมอ)"""
    if a.get("total_is_estimate") and b.get("total_is_estimate"):
        a, b = dict(a), dict(b)
        ta, tb = a.pop("total"), b.pop("total")
        return abs(ta - tb) <= max(10, tb // 100) and a == b
    return a == b


def live(c, cmd):
    """รัน cmd ขณะ 4 client เขียนต่อเนื่อง คืน (คำตอบ, เวลา, จำนวนการเขียนระหว่างนั้น, การเขียนที่ช้าที่สุด, error)"""
    stop = threading.Event()
    lats, errors, counter = [[] for _ in range(4)], [], [0]
    ths = [threading.Thread(target=writer, args=(s + 11, stop, lats[s], errors, counter)) for s in range(4)]
    for t in ths:
        t.start()
    time.sleep(1.0)
    before = counter[0]
    mark = [len(x) for x in lats]
    t0 = time.perf_counter()
    r = c.q(cmd)
    took = time.perf_counter() - t0
    during = counter[0] - before
    worst = max(max(x[m:] or [0]) for x, m in zip(lats, mark))
    time.sleep(0.3)
    stop.set()
    for t in ths:
        t.join()
    return r, took, during, worst, errors


def main():
    d = tempfile.mkdtemp(prefix="devdb-live-")
    try:
        p, c = start(d)
        rnd = random.Random(1)
        for k in range(0, ROWS, 5000):
            body = ",".join(json.dumps(doc(rnd, i), ensure_ascii=False) for i in range(k, k + 5000))
            c.q("insert docs [" + body + "]")
        c.q("index docs score")
        print("checkpoint while 4 clients write")
        stop = threading.Event()
        lats, errors, counter = [[] for _ in range(4)], [], [0]
        ths = [threading.Thread(target=writer, args=(s + 1, stop, lats[s], errors, counter)) for s in range(4)]
        for t in ths:
            t.start()
        time.sleep(1.0)
        before = counter[0]
        mark = [len(x) for x in lats]
        t0 = time.perf_counter()
        r = c.q("checkpoint")
        took = time.perf_counter() - t0
        during = counter[0] - before
        worst = max(max(x[m:] or [0]) for x, m in zip(lats, mark))
        time.sleep(0.5)
        r2 = c.q("checkpoint")
        time.sleep(0.5)
        stop.set()
        for t in ths:
            t.join()
        print(f"    checkpoint {took * 1000:.0f} ms, writes during it {during}, slowest write {worst * 1000:.1f} ms,"
              f" writes paused {r.get('writes_paused_us', 0) / 1000:.1f} ms")
        check("checkpoint succeeds while writing", r["ok"] and r2["ok"], (r, r2))
        check("no write failed", not errors, errors[:3])
        check("writes kept going during the checkpoint", during > 50, during)
        # ข้อมูลทดสอบเล็ก checkpoint ทั้งหมดใช้ ~40 ms: fsync ช้าครั้งเดียวบน Windows อาจเกิน 1/3 จึงยอมให้ต่ำกว่า 50 ms ด้วย
        check("writes were paused only briefly (< 1/3 of the checkpoint or < 50 ms)", r["writes_paused_us"] / 1e6 < max(took / 3, 0.05), (r, took))
        c.q('insert docs {"n": -1, "city": "Tail"}')
        want = answers(c)
        c.close()
        p.kill()
        p.wait()
        p, c = start(d)
        got = answers(c)
        # posting ซ้ำของแถวที่ถูกแก้ระหว่าง checkpoint ค้างอยู่จนกว่าจะ compact ค่าประมาณของ total จึงต่างจาก index ที่สร้างใหม่ตอนเปิดได้
        for q, a, b in zip(QUERIES, want, got):
            check("same after restart: " + q[:50], same_estimate(a, b), (a, b))
        check("WAL tail after the checkpoint", c.q('count docs where city = "Tail"')["count"] == 1)
        side = [c.q("count side%d" % s)["count"] for s in range(1, 5)]
        check("collections created during the checkpoint", all(x > 0 for x in side), side)

        print("compact while 4 clients write")
        r, took, during, worst, errors = live(c, "compact")
        print(f"    compact {took * 1000:.0f} ms, writes during it {during}, slowest write {worst * 1000:.1f} ms,"
              f" writes paused {r.get('writes_paused_us', 0) / 1000:.1f} ms")
        check("compact succeeds while writing", r.get("ok") and r.get("compacted"), r)
        check("no write failed during compact", not errors, errors[:3])
        check("writes kept going during compact", during > 50, during)
        check("writes were paused only briefly (< 1/3 of compact or < 50 ms)", r["writes_paused_us"] / 1e6 < max(took / 3, 0.05), (r, took))
        live_answers = answers(c)
        # compact โดยไม่มีการเขียน = index ชุดที่ถูกต้องแน่นอน → ต้องตอบเหมือนกัน
        c.q("compact")
        quiet = answers(c)
        for q, a, b in zip(QUERIES, live_answers, quiet):
            if a.get("total_is_estimate") and b.get("total_is_estimate"):
                check("estimated search total after a live compact: " + q[:30], same_estimate(a, b), (a, b))
                continue
            if "text_index_terms" in a and "text_index_terms" in b:
                # คำจากข้อความระหว่างทางของแถวที่ถูกแก้ซ้ำระหว่าง compact ค้างได้ (แถวเหล่านั้นยังถูกตรวจกับข้อความจริงตอนค้นหา)
                a, b = dict(a), dict(b)
                extra = a.pop("text_index_terms") - b.pop("text_index_terms")
                check("leftover terms from rows edited during compact are few", 0 <= extra <= during, (extra, during))
            diff = a
            if "fields" in a and "fields" in b:
                diff = [(x, y) for x, y in zip(a["fields"], b["fields"]) if x != y] + \
                    [(k, a.get(k), b.get(k)) for k in set(a) | set(b) if k != "fields" and a.get(k) != b.get(k)]
            check("indexes after a live compact are correct: " + q[:40], a == b, diff)
        c.close()
        p.kill()
        p.wait()
        p, c = start(d)
        check("same after restart following compaction", all(same_estimate(a, b) for a, b in zip(answers(c), quiet)))
        c.close()
        p.kill()
        p.wait()
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
