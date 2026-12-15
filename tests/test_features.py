"""ทดสอบความสามารถด้านข้อมูล: nested field, array, transaction และ join

รัน: python tests/test_features.py [path/to/devdb.exe]
"""
import os
import shutil
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_server as ts  # noqa: E402

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    passed += bool(cond)
    failed += not cond
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f" {detail}"))


def names(r, key="name"):
    return sorted(d[key] for d in r["docs"])


def main():
    data = tempfile.mkdtemp(prefix="devdb-features-")
    srv = ts.start(data)
    try:
        c = ts.Client()
        print("nested fields")
        c.q('insert people [{"name":"A","address":{"city":"BKK","geo":{"lat":13.7}}},'
            '{"name":"B","address":{"city":"CNX","geo":{"lat":18.8}}},{"name":"C","address":"unknown"}]')
        r = c.q('find people where address.city = "BKK"')
        check("filter nested", names(r) == ["A"] and r["docs"][0]["address"]["geo"]["lat"] == 13.7, r)
        r = c.q("find people where address.geo.lat > 15 fields name,address.geo.lat")
        check("deep nested + projection", r["docs"] == [{"name": "B", "address.geo.lat": 18.8}], r)
        r = c.q('update people 1 {"address":{"city":"HKT"}}')
        r = c.q("find people where address.geo.lat exists")
        check("rewriting the parent clears old sub-fields", names(r) == ["B"], r)
        r = c.q("count people by address.city")
        check("group by nested", {g["address.city"]: g["count"] for g in r["groups"]} == {"HKT": 1, "CNX": 1, None: 1}, r)
        r = c.q('search people "hkt"')
        check("nested text is searchable", names(r) == ["A"], r)
        r = c.q("describe people")
        nested = [f["name"] for f in r["fields"] if f.get("nested")]
        check("describe marks nested fields", "address.city" in nested, r)

        print("arrays")
        c.q('insert items [{"n":"a","tags":["kitchen","sale"],"sizes":[1,2.5]},{"n":"b","tags":"kitchen"},{"n":"c","tags":["garden"]}]')
        r = c.q('find items where tags = "kitchen"')
        check("= matches array members and plain values", names(r, "n") == ["a", "b"], r)
        r = c.q('find items where tags in ["garden","sale"]')
        check("in over arrays", names(r, "n") == ["a", "c"], r)
        r = c.q("find items where sizes = 2.5")
        check("numeric array member", names(r, "n") == ["a"], r)

        print("numbers (int-only, float-only and mixed columns)")
        rows = [{"k": i, "ints": i, "floats": i + 0.5, "mixed": i if i % 2 else i + 0.25} for i in range(200)]
        import json as _json
        c.q("insert nums " + _json.dumps(rows))
        c.q('insert nums {"k":999,"ints":"text","floats":null}')

        def keys(q):
            return sorted(d["k"] for d in c.q(q + " fields k limit 1000")["docs"])
        cases = [
            ("ints > 150", [r["k"] for r in rows if r["ints"] > 150]),
            ("ints >= 150.5", [r["k"] for r in rows if r["ints"] >= 150.5]),
            ("ints = 7", [7]),
            ("ints = 7.0", [7]),
            ("floats < 10", [r["k"] for r in rows if r["floats"] < 10]),
            ("floats = 3.5", [3]),
            ("floats <= 3", [r["k"] for r in rows if r["floats"] <= 3]),
            ("mixed > 100", [r["k"] for r in rows if r["mixed"] > 100]),
            ("mixed = 4.25", [4]),
            ("mixed = 5", [5]),
            ("mixed < 10.3", [r["k"] for r in rows if r["mixed"] < 10.3]),
            ("not (mixed >= 10)", [r["k"] for r in rows if not r["mixed"] >= 10] + [999]),
        ]
        bad = [(q, keys("find nums where " + q)) for q, want in cases if keys("find nums where " + q) != sorted(want)]
        check(f"{len(cases)} numeric filters agree with Python", not bad, bad[:2])
        r = c.q("stats nums floats")
        check("stats over floats", r["count"] == 200 and r["min"] == 0.5 and r["max"] == 199.5, r)
        r = c.q("find nums where mixed exists order by mixed desc limit 3 fields k")
        check("order by mixed column", [d["k"] for d in r["docs"]] == [199, 198, 197], r)
        r = c.q("get nums 5 fields floats,mixed")
        check("float values render back", r["docs"][0] == {"floats": 4.5, "mixed": 4.25}, r)

        print("transactions")
        c.q('insert accounts [{"owner":"ann","balance":100},{"owner":"bob","balance":50}]')
        w = ts.Client()
        w.q("watch accounts")
        r = c.q("begin")
        check("begin", r["ok"] and r["transaction"] == "open", r)
        r = c.q('update accounts 1 {"balance":70}')
        check("write is queued", r["queued"] and r["position"] == 1, r)
        c.q('update accounts 2 {"balance":80}')
        c.q('insert ledger {"from":"ann","to":"bob","amount":30}')
        r = c.q('insert ledger {"bad":}')
        check("invalid write rejected, not queued", not r["ok"], r)
        r2 = ts.Client().q("get accounts [1,2]")
        check("other clients do not see queued writes", [d["balance"] for d in r2["docs"]] == [100, 50], r2)
        r = c.q("drop accounts")
        check("drop not allowed inside a transaction", not r["ok"], r)
        r = c.q("commit")
        check("commit runs every write", r["ok"] and r["committed"] == 3 and all(x["ok"] for x in r["results"]), r)
        r = c.q("get accounts [1,2]")
        check("committed values", [d["balance"] for d in r["docs"]] == [70, 80], r)
        evs = [w.recv(), w.recv()]
        check("watchers see committed changes", sorted(e["id"] for e in evs) == [1, 2], evs)
        w.close()
        c.q("begin")
        c.q('update accounts 1 {"balance":0}')
        r = c.q("rollback")
        check("rollback", r["rolled_back"] == 1, r)
        r = c.q("get accounts 1")
        check("rollback discards writes", r["docs"][0]["balance"] == 70, r)
        r = c.q("commit")
        check("commit without begin is an error", not r["ok"], r)

        # ผู้เขียนหลายรายพร้อมกัน: โอนเงินกลับไปกลับมา ยอดรวมต้องคงที่
        def transfer(k):
            cl = ts.Client()
            for i in range(50):
                cl.q("begin")
                cl.q(f'insert ledger {{"k":{k},"i":{i}}}')
                cl.q(f'insert audit {{"k":{k},"i":{i}}}')
                cl.q("commit")
            cl.close()
        th = [threading.Thread(target=transfer, args=(k,)) for k in range(8)]
        for t in th:
            t.start()
        for t in th:
            t.join()
        a = c.q("count audit")["count"]
        l = c.q("count ledger where k exists")["count"]
        check("concurrent transactions over two collections", a == 400 and l == 400, (a, l))

        print("join")
        c.q('insert users [{"name":"Ann","email":"ann@x.io"},{"name":"Bob","email":"bob@x.io"}]')
        c.q('insert orders [{"user_id":1,"total":90,"email":"bob@x.io"},{"user_id":2,"total":40},{"user_id":9,"total":5}]')
        r = c.q("find orders where total > 30 join users on user_id order by total desc")
        check("join by id -> object", [d["users"]["name"] for d in r["docs"]] == ["Ann", "Bob"], r)
        r = c.q("find orders where total < 10 join users on user_id as user")
        check("missing match -> null, alias", r["docs"][0]["user"] is None, r)
        r = c.q("find orders where email exists join users on email = email as buyer fields total")
        check("join on another field -> array", r["docs"][0]["buyer"][0]["name"] == "Bob" and r["docs"][0]["total"] == 90, r)
        r = c.q("find users where name = 'Ann' join orders on id = user_id as orders")
        check("one-to-many", [o["total"] for o in r["docs"][0]["orders"]] == [90], r)
        c.close()
    finally:
        ts.stop(srv)

    print("transactions in the WAL")
    with open(os.path.join(data, "devdb.wal"), "ab") as f:
        f.write(b'begin\ninsert accounts {"owner":"ghost"}\n')     # ก้อนที่ไม่มี commit
    srv = ts.start(data)
    try:
        c = ts.Client()
        r = c.q("get accounts [1,2]")
        check("committed transaction replayed", [d["balance"] for d in r["docs"]] == [70, 80], r)
        r = c.q("count audit")
        check("concurrent transactions replayed", r["count"] == 400, r)
        r = c.q("count accounts where owner = 'ghost'")
        check("uncommitted block dropped", r["count"] == 0, r)
        c.close()
    finally:
        ts.stop(srv)
    shutil.rmtree(data, ignore_errors=True)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
