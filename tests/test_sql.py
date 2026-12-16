"""ทดสอบ SQL (แปลเป็น DQL ภายใน server) เทียบผลกับ Python

รัน: python tests/test_sql.py [path/to/devdb]
"""
import json
import os
import random
import sys
import tempfile
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_server as ts  # noqa: E402

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    passed += bool(cond)
    failed += not cond
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f" {str(detail)[:400]}"))


def main():
    srv = ts.start(tempfile.mkdtemp(prefix="devdb-sql-"))
    try:
        c = ts.Client()
        rnd = random.Random(3)
        cities = ["BKK", "CNX", "HKT", "KKC"]
        people = []
        values = []
        for i in range(300):
            p = {"name": f"user{i}", "age": rnd.randint(15, 75), "city": rnd.choice(cities), "score": round(rnd.uniform(0, 100), 2)}
            people.append(p)
            values.append(f"('{p['name']}', {p['age']}, '{p['city']}', {p['score']})")
        print("insert / select")
        r = c.q("INSERT INTO people (name, age, city, score) VALUES " + ", ".join(values))
        check("INSERT ... VALUES (many rows)", r["ok"] and r["count"] == 300 and r["dql"].startswith("insert people ["), r)
        for i, p in enumerate(people):
            p["id"] = i + 1
        r = c.q("INSERT INTO people (name, note) VALUES ('O''Neil', 'it''s ok')")
        check("quotes are escaped", r["ok"], r)
        c.q("DELETE FROM people WHERE name = 'O''Neil'")

        def ids(q):
            r = c.q(q)
            assert r["ok"], r
            return [d["id"] for d in r["docs"]]

        want = [p["id"] for p in sorted((p for p in people if p["age"] > 60), key=lambda p: (-p["age"], -p["id"]))][:10]
        check("WHERE + ORDER BY DESC + LIMIT", ids("SELECT * FROM people WHERE age > 60 ORDER BY age DESC LIMIT 10") == want)
        want = [p["id"] for p in people if p["city"] in ("BKK", "HKT") and 20 <= p["age"] <= 30]
        check("IN + BETWEEN", ids("SELECT id, name FROM people p WHERE p.city IN ('BKK', 'HKT') AND age BETWEEN 20 AND 30 LIMIT 1000") == want)
        want = [p["id"] for p in people if p["name"].startswith("user1") and not p["city"] == "BKK"]
        check("LIKE 'x%' + <>", ids("SELECT * FROM people WHERE name LIKE 'user1%' AND city <> 'BKK' LIMIT 1000") == want)
        want = [p["id"] for p in people if "9" in p["name"] and not (p["age"] < 30 or p["age"] > 50)]
        check("LIKE '%x%' + NOT (... OR ...)", ids("select * from people where name like '%9%' and not (age < 30 or age > 50) limit 1000") == want)
        r = c.q("SELECT name, age FROM people WHERE id = 5")
        check("column list -> fields", r["docs"] == [{"name": "user4", "age": people[4]["age"]}], r)
        r = c.q("SELECT name FROM people ORDER BY score DESC LIMIT 2, 3")
        want = [p["name"] for p in sorted(people, key=lambda p: -p["score"])][2:5]
        check("LIMIT offset, count", [d["name"] for d in r["docs"]] == want, r)

        print("aggregates")
        r = c.q("SELECT city, COUNT(*) AS n, AVG(age) AS a, MAX(score) FROM people WHERE age >= 18 GROUP BY city "
                "HAVING COUNT(*) > 10 ORDER BY n DESC")
        groups = {}
        for p in people:
            if p["age"] >= 18:
                groups.setdefault(p["city"], []).append(p)
        want = sorted(((len(v), k) for k, v in groups.items() if len(v) > 10), reverse=True)
        ok = r["ok"] and [(d["city"], d["n"]) for d in r["docs"]] == [(k, n) for n, k in want]
        for d in r["docs"]:
            v = groups[d["city"]]
            ok = ok and abs(d["a"] - sum(p["age"] for p in v) / len(v)) < 1e-9 and d["expr3"] == max(p["score"] for p in v)
        check("GROUP BY + COUNT/AVG/MAX + HAVING + ORDER BY", ok, r)
        r = c.q("SELECT COUNT(*) AS n, SUM(age) AS total FROM people")
        check("aggregate without GROUP BY", r["docs"] == [{"n": 300, "total": sum(p["age"] for p in people)}], r)
        r = c.q("SELECT COUNT(DISTINCT city) AS cities FROM people")
        check("COUNT(DISTINCT x)", r["docs"] == [{"cities": len(cities)}], r)
        r = c.q("SELECT DISTINCT city FROM people ORDER BY city")
        check("SELECT DISTINCT", [d["city"] for d in r["docs"]] == sorted(cities), r)

        print("join")
        c.q("INSERT INTO orders (person_id, total) VALUES (1, 50), (2, 70), (1, 30), (999, 5)")
        r = c.q("SELECT o.total, p.name FROM orders o JOIN people p ON o.person_id = p.id WHERE o.total > 20 ORDER BY o.total DESC")
        check("JOIN ... ON a.x = b.id", [(d["total"], d["p"]["name"]) for d in r["docs"]] == [(70, "user1"), (50, "user0"), (30, "user0")], r)
        r = c.q("SELECT * FROM people p JOIN orders o ON o.person_id = p.id WHERE p.id = 1")
        check("one-to-many JOIN (either side order)", sorted(x["total"] for x in r["docs"][0]["o"]) == [30, 50], r)
        r = c.q("SELECT * FROM orders o JOIN people p ON o.person_id = p.id WHERE p.age > 20")
        check("WHERE on a joined table is rejected with a hint", not r["ok"] and "FROM table" in r["detail"], r)

        print("update / delete / index / drop")
        r = c.q("UPDATE people SET vip = true, tier = 'gold' WHERE score > 90")
        n_vip = sum(1 for p in people if p["score"] > 90)
        check("UPDATE ... SET ... WHERE", r["ok"] and r["updated"] == n_vip, r)
        r = c.q("SELECT COUNT(*) AS n FROM people WHERE vip = true AND tier = 'gold'")
        check("updated values visible", r["docs"][0]["n"] == n_vip, r)
        r = c.q("UPDATE people SET age = age + 1")
        check("expressions in SET are rejected", not r["ok"] and "literal" in r["detail"], r)
        r = c.q("CREATE INDEX idx_score ON people (score)")
        check("CREATE INDEX", r["ok"] and r["indexed"], r)
        r = c.q("DELETE FROM people WHERE age < 18")
        check("DELETE ... WHERE", r["ok"] and r["deleted"] == sum(1 for p in people if p["age"] < 18), r)
        r = c.q("DELETE FROM orders")
        check("DELETE without WHERE deletes all", r["ok"] and r["deleted"] == 4, r)
        r = c.q("DROP TABLE orders")
        check("DROP TABLE", r["ok"] and r["dropped"], r)
        r = c.q("CREATE TABLE t (a int)")
        check("CREATE TABLE explains it is not needed", not r["ok"] and "not needed" in r["detail"], r)

        print("errors and other paths")
        r = c.q("SELECT * FROM people WHERE")
        check("SQL syntax error has hint", not r["ok"] and "hint" in r, r)
        r = c.q("select people where age > 30 limit 1")
        check("DQL 'select' still works", r["ok"] and "dql" not in r, r)
        body = "SELECT COUNT(*) AS n FROM people WHERE city = 'BKK'"
        req = urllib.request.Request(f"http://127.0.0.1:{ts.PORT}/query", data=body.encode())
        with urllib.request.urlopen(req, timeout=10) as resp:
            r = json.loads(resp.read())
        check("SQL over HTTP", r["ok"] and r["docs"][0]["n"] == sum(1 for p in people if p["city"] == "BKK" and p["age"] >= 18), r)
        c.q("begin")
        r = c.q("INSERT INTO tx (a) VALUES (1)")
        check("SQL inside a transaction is queued as DQL", r.get("queued"), r)
        r = c.q("commit")
        check("commit SQL write", r["ok"] and r["committed"] == 1, r)
        c.close()
    finally:
        ts.stop(srv)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
