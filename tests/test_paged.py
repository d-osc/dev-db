"""ทดสอบ serve --paged: array ใหญ่ของ collection อยู่บนไฟล์ที่ map เข้าหน่วยความจำ

รัน: python tests/test_paged.py [path/to/devdb]
ทดสอบผลลัพธ์ให้ตรงกับโหมดปกติ, การคืนพื้นที่เมื่อ drop, การกู้คืนจาก WAL และการลบไฟล์เมื่อปิด
(การทดสอบข้อมูลใหญ่กว่า RAM จริงทำบน Linux ด้วย container ที่จำกัดหน่วยความจำ — ดู docs/DESIGN.md)
"""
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
    p = subprocess.Popen([ts.EXE, "serve", "--port", str(ts.PORT), *args], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # replaying a multi-megabyte WAL into page files can take several seconds, longer under emulation
    for _ in range(600):
        try:
            c = ts.Client(ts.PORT)
            c.q("ping")
            return p, c
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("server did not start")


def stop(p, c):
    c.close()
    p.kill()
    p.wait()


QUERIES = [
    'count docs where city = "Bangkok"',
    "count docs where n > 150000",
    'find docs where city = "Tokyo" and n > 100000 order by score desc limit 5 fields n, score',
    "find docs order by score desc limit 3 fields n",
    'search docs "alpha beta" limit 3 fields n',
    "aggregate docs group by city compute count() as c, avg(score) as s order by city",
    'count docs where tag prefix "t12"',
]


def load(c, rows):
    rnd = random.Random(7)
    cities = ["Bangkok", "Tokyo", "Seoul", "Paris", "Lima"]
    words = ["alpha", "beta", "gamma", "delta", "omega"]
    batch = []
    for i in range(rows):
        batch.append(json.dumps({"n": i, "city": cities[i % 5], "score": rnd.random() * 100, "tag": f"t{i}",
                                 "text": " ".join(rnd.choice(words) for _ in range(4))}))
        if len(batch) == 2000:
            r = c.q("insert docs [" + ",".join(batch) + "]")
            assert r["ok"], r
            batch = []
    c.q("index docs score")


def answers(c):
    out = []
    for q in QUERIES:
        r = c.q(q)
        r.pop("took_us", None)
        out.append(r)
    return out


def main():
    d = tempfile.mkdtemp(prefix="devdb-paged-")
    pages, data = os.path.join(d, "pages"), os.path.join(d, "data")
    rows = 200000
    try:
        print("reference (in RAM)")
        p, c = start(["--memory"])
        load(c, rows)
        ref = answers(c)
        stop(p, c)

        print("paged")
        p, c = start(["--data", data, "--paged", pages])
        check("ping reports paged_mb", c.q("ping").get("paged_mb") == 0)
        load(c, rows)
        mb = c.q("ping")["paged_mb"]
        check("column data is in page files", mb >= 8, mb)
        if os.name == "nt":
            check("page files exist while running", len(os.listdir(pages)) > 0)
        got = answers(c)
        for q, a, b in zip(QUERIES, ref, got):
            check("same answer: " + q[:60], a == b, (a, b))
        r = c.q('update docs where n < 1000 set {"city":"Oslo"}')
        check("bulk update on paged columns", r.get("updated") == 1000, r)
        check("query after update", c.q('count docs where city = "Oslo"')["count"] == 1000)
        c.q("insert other {\"x\":1}")
        r = c.q("drop docs")
        after = c.q("ping")["paged_mb"]
        check("drop releases page files", r["ok"] and after < mb, (mb, after))
        stop(p, c)
        if os.name == "nt":
            check("page files are removed when the process exits", os.listdir(pages) == [], os.listdir(pages))

        print("recovery with --paged")
        p, c = start(["--data", data, "--paged", pages])
        check("WAL replays into paged storage", c.q("count other")["count"] == 1 and not c.q("count docs").get("count"))
        load(c, 50000)
        stop(p, c)
        p, c = start(["--data", data, "--paged", pages])
        check("restart keeps data", c.q("count docs")["count"] == 50000 and c.q("ping")["paged_mb"] > 0)
        stop(p, c)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
