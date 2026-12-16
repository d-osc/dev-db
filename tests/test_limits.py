"""ข้อจำกัดต่อ query: เวลา (--query-timeout-ms), จำนวนเอกสาร (--max-rows), ขนาดคำตอบ (--max-result-mb)

รัน: python tests/test_limits.py [path/to/devdb]
"""
import json
import os
import subprocess
import sys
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


def main():
    p = subprocess.Popen([ts.EXE, "serve", "--memory", "--port", str(ts.PORT), "--query-timeout-ms", "1",
                          "--max-rows", "1000", "--max-result-mb", "1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                c = ts.Client(ts.PORT)
                c.q("ping")
                break
            except OSError:
                time.sleep(0.05)
        pad = "x" * 1500
        for k in range(0, 200000, 5000):
            c.q("insert big [" + ",".join(json.dumps({"n": i, "k": i % 1000, "s": "v%07d" % (199999 - i), "pad": pad if i < 2000 else ""})
                                          for i in range(k, k + 5000)) + "]")
        c.q("insert small [" + ",".join(json.dumps({"k": i}) for i in range(200)) + "]")
        print("timeout")
        for q in ["aggregate big group by n compute count() as c", "find big order by s limit 10",
                  "find small join big on k = k limit 100"]:
            r = c.q(q)
            check("times out: " + q, not r["ok"] and r["error"] == "query timed out" and "--query-timeout-ms" in r["hint"], r)
        check("fast reads still work", c.q("get big 5")["docs"][0]["n"] == 4 and c.q('count big where k = 7')["count"] == 200)
        r = c.q('update big where n >= 0 set {"x": 1}')
        check("writes are never cut off by the timeout", r.get("updated") == 200000, r)
        check("the server is fine afterwards", c.q("ping")["ok"] and c.q("count big where x = 1")["count"] == 200000)
        print("rows and size")
        r = c.q("find big limit 5000")
        check("limit above --max-rows is refused", not r["ok"] and r["error"] == "limit too large" and "offset" in r["hint"], r)
        r = c.q("get big " + json.dumps(list(range(1, 1500))))
        check("get with more ids than --max-rows is refused", not r["ok"] and r["error"] == "limit too large", str(r)[:200])
        r = c.q("find big where n < 1000 limit 1000")
        check("an answer above --max-result-mb is refused", not r["ok"] and r["error"] == "result too large", str(r)[:200])
        r = c.q("find big where n < 1000 limit 1000 fields n")
        check("the same query with fields fits", r["ok"] and r["count"] == 1000)
    finally:
        p.kill()
        p.wait()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
