"""query ขนานภายใน shard (--query-threads) ต้องได้คำตอบเหมือนทำทีละ thread ทุกคำสั่ง

รัน: python tests/test_parallel.py [path/to/devdb]
ข้อมูล 400,000 เอกสาร (เกินเกณฑ์ที่เริ่มแบ่ง scan) บน server สองตัว: --query-threads 0 และ 8
"""
import json
import os
import random
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_server as ts  # noqa: E402

passed = failed = 0
ROWS = 400000


def check(name, cond, detail=""):
    global passed, failed
    passed += bool(cond)
    failed += not cond
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f" {str(detail)[:300]}"))


def start(port, threads):
    p = subprocess.Popen([ts.EXE, "serve", "--memory", "--port", str(port), "--query-threads", str(threads)],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(200):
        try:
            c = ts.Client(port)
            c.q("ping")
            return p, c
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("server did not start")


QUERIES = [
    "count docs where age > 30",
    "count docs where age >= 25 and age < 35 and active = true",
    'count docs where city = "Lima" or score < 1.5',
    "count docs where not (age > 40)",
    'count docs where name contains "ab"',
    'count docs where email prefix "u12"',
    'count docs where city in ["Tokyo", "Oslo"] and score > 90',
    "count docs where note missing",
    "count docs where note exists",
    "count docs where note is null",
    'count docs where tags = "red"',
    "count docs where addr.zip >= 10040",
    "count docs where ratio < 0.25",
    'count docs where city > "M"',
    "find docs where age > 70 order by score desc limit 10 fields n, score",
    "find docs where age > 20 order by age limit 25 offset 100 fields n, age",
    "find docs order by city desc limit 15 offset 3 fields n, city",
    "find docs where active = false order by ratio limit 12 fields n, ratio",
    'find docs where name contains "zz" limit 20 fields n',
    "find docs where age = 33 limit 30 offset 7 fields n",
    "count docs by city",
    "aggregate docs where age > 50 group by city compute count() as c, avg(score) as s order by city",
    'search docs "alpha" where age > 60 limit 5 fields n',
    'search docs "alpha gamma" limit 20 fields n',
    'search docs "beta" limit 10 offset 30 fields n',
    'search docs "ทะเล" limit 10 fields n',
    'search docs "ฐานข้อมูล ทะเล" where city = "Rome" limit 10 fields n',
    "aggregate docs group by city, active compute count() as c, sum(age) as s, min(score) as lo, max(score) as hi, avg(ratio) as r order by city",
    "aggregate docs group by age compute count(note) as notes, count_distinct(city) as cities, avg(score) as s having notes > 1000 order by age desc limit 7",
    "aggregate docs compute count() as c, sum(score) as s, min(age) as a, max(ratio) as r",
    "aggregate docs where age > 1000 group by city compute count() as c",
    "aggregate docs group by name compute count() as c order by c desc limit 3",
    "aggregate docs group by addr.zip compute avg(age) as a, count() as c order by addr.zip limit 5",
    "stats docs score", "stats docs age where city = \"Rome\"", "stats docs ratio", "stats docs note", "stats docs id where age > 70",
    "count docs by age limit 100", "count docs by note", "count docs by active", "count docs by addr.zip limit 60",
    "count docs by name limit 5", "count docs where age > 60 by city", "count docs by ratio limit 10",
]


def same(x, y):
    """เท่ากันทุกค่า ยกเว้นทศนิยมที่ต่างได้ในหลักท้าย ๆ (ผลรวมของ float ที่บวกต่างลำดับ)"""
    if isinstance(x, float) and isinstance(y, float):
        return abs(x - y) <= 1e-9 * max(1.0, abs(x), abs(y))
    if isinstance(x, dict) and isinstance(y, dict):
        return x.keys() == y.keys() and all(same(x[k], y[k]) for k in x)
    if isinstance(x, list) and isinstance(y, list):
        return len(x) == len(y) and all(same(a, b) for a, b in zip(x, y))
    return x == y


def answers(c):
    out = []
    for q in QUERIES:
        r = c.q(q)
        r.pop("took_us", None)
        out.append(r)
    return out


def main():
    p0, c0 = start(ts.PORT, 0)
    p8, c8 = start(ts.PORT + 1, 8)
    try:
        rnd = random.Random(5)
        cities = ["Tokyo", "Lima", "Oslo", "Paris", "Rome", "Bangkok"]
        letters = "abcdefghijklmnopqrstuvwxyz"
        for k in range(0, ROWS, 5000):
            batch = []
            for i in range(k, k + 5000):
                d = {"n": i, "age": rnd.randint(18, 80), "city": rnd.choice(cities), "score": rnd.random() * 100,
                     "active": rnd.random() < 0.5, "name": "".join(rnd.choice(letters) for _ in range(6)),
                     "email": "u%d@x.io" % i, "tags": rnd.sample(["red", "green", "blue"], 2),
                     "addr": {"zip": 10000 + i % 50},
                     "text": rnd.choice(["alpha beta", "gamma", "alpha", "ฐานข้อมูล ทะเล", "beta ทะเล"])}
                if i % 3 == 0:
                    d["ratio"] = rnd.random()
                if i % 4 == 0:
                    d["ratio"] = rnd.randint(0, 3)
                if i % 5 == 0:
                    d["note"] = None if i % 10 == 0 else "x"
                batch.append(json.dumps(d))
            body = "insert docs [" + ",".join(batch) + "]"
            c0.q(body)
            c8.q(body)
        a0, a8 = answers(c0), answers(c8)
        for q, x, y in zip(QUERIES, a0, a8):
            check("same answer with 8 query threads: " + q[:55], same(x, y), (x, y))

        print("many clients at once")
        errs = []

        def worker(seed):
            c = ts.Client(ts.PORT + 1)
            rr = random.Random(seed)
            for _ in range(40):
                i = rr.randrange(len(QUERIES))
                r = c.q(QUERIES[i])
                r.pop("took_us", None)
                if not same(r, a0[i]):
                    errs.append((QUERIES[i], r))
            c.close()
        ths = [threading.Thread(target=worker, args=(s,)) for s in range(12)]
        for t in ths:
            t.start()
        for t in ths:
            t.join()
        check("12 clients sharing the pool get correct answers", not errs, errs[:2])
    finally:
        for p in (p0, p8):
            p.kill()
            p.wait()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
