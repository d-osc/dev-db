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

        print("sorted index")
        import random as _random
        rnd = _random.Random(7)
        model = {}          # id -> score (None = missing)

        def rand_score():
            x = rnd.random()
            if x < 0.05:
                return None
            if x < 0.5:
                return rnd.randint(0, 100000)
            return round(rnd.uniform(0, 100000), 3)

        def doc(v):
            return {"g": rnd.randint(0, 9)} if v is None else {"g": rnd.randint(0, 9), "s": v}

        batch = [rand_score() for _ in range(3000)]
        r = c.q("insert ix " + _json.dumps([doc(v) for v in batch]))
        for i, v in enumerate(batch):
            model[r["first_id"] + i] = v
        r = c.q("index ix s")
        check("create index", r["ok"] and r["indexed"] and r["entries"] == sum(v is not None for v in model.values()), r)
        # เขียนหนัก: insert ทีละตัวให้ delta merge, update/delete ให้เกิด stale และ rebuild
        lines = []
        for i in range(6000):
            v = rand_score()
            lines.append(f"insert ix {_json.dumps(doc(v))}")
        for line in lines:
            c.send(line)
        ids = [c.recv()["id"] for _ in lines]
        for i, line in zip(ids, lines):
            body = _json.loads(line.split(" ", 2)[2])
            model[i] = body.get("s")
        for i in rnd.sample(sorted(model), 2500):
            v = rand_score()
            c.q(f"update ix {i} {_json.dumps({'s': v})}")
            model[i] = v
        for i in rnd.sample(sorted(model), 800):
            c.q(f"delete ix {i}")
            del model[i]

        def expect_order(desc, limit, pred=lambda v: True):
            nums = sorted(((v, i) for i, v in model.items() if v is not None and pred(v)), reverse=desc)
            return [i for _, i in nums][:limit]

        def got(q):
            return [d["id"] for d in c.q(q + " fields id")["docs"]]
        check("order by asc via index", got("find ix order by s limit 20") == expect_order(False, 20))
        check("order by desc via index", got("find ix order by s desc limit 20") == expect_order(True, 20))
        check("order by with offset", got("find ix order by s desc offset 30 limit 10") == expect_order(True, 40)[30:])
        want = sorted(i for i, v in model.items() if v is not None and v > 99000)
        check("narrow range via index", sorted(got("find ix where s > 99000 limit 1000")) == want, len(want))
        want = sorted(i for i, v in model.items() if v is not None and 500 <= v < 700)
        check("between via index", sorted(got("find ix where s >= 500 and s < 700 limit 1000")) == want, len(want))
        missing_last = got(f"find ix order by s limit {len(model)}")
        check("missing values sort last", all(model[i] is None for i in missing_last[-10:]) and len(missing_last) == len(model))
        r = c.q("describe ix")
        check("describe marks indexed fields", any(f["name"] == "s" and f.get("indexed") for f in r["fields"]), r)
        r = c.q("drop index ix s")
        check("drop index", r["ok"] and r["indexed"] is False, r)
        check("same results without index", got("find ix order by s desc limit 20") == expect_order(True, 20))
        c.q("index ix s")
        index_model = dict(model)

        print("aggregate")
        arow = [{"city": rnd.choice(["BKK", "CNX", "HKT"]), "vip": rnd.choice([True, False]),
                 "age": rnd.randint(18, 70), "spend": round(rnd.uniform(0, 500), 2)} for _ in range(1000)]
        for d in arow[::17]:
            del d["spend"]
        c.q("insert sales " + _json.dumps(arow))
        from collections import defaultdict
        groups = defaultdict(list)
        for d in arow:
            groups[(d["city"], d["vip"])].append(d)
        r = c.q("aggregate sales group by city, vip compute count() as n, sum(age), avg(age), min(spend), max(spend), "
                "count(spend) as with_spend, count_distinct(age) as ages limit 100")
        ok = r["groups"] == len(groups)
        for g in r["docs"]:
            rows = groups[(g["city"], g["vip"])]
            sp = [d["spend"] for d in rows if "spend" in d]
            ok = ok and g["n"] == len(rows) and g["sum_age"] == sum(d["age"] for d in rows)
            ok = ok and abs(g["avg_age"] - sum(d["age"] for d in rows) / len(rows)) < 1e-9
            ok = ok and g["min_spend"] == min(sp) and g["max_spend"] == max(sp) and g["with_spend"] == len(sp)
            ok = ok and g["ages"] == len({d["age"] for d in rows})
        check("group by two fields, six functions", ok, r["docs"][:2])
        r = c.q("aggregate sales where age >= 40 group by city compute count() as n having n > 100 order by n desc")
        want = sorted(((sum(1 for d in arow if d["city"] == k and d["age"] >= 40), k) for k in ["BKK", "CNX", "HKT"]), reverse=True)
        want = [(k, n) for n, k in want if n > 100]
        check("where + having + order by", [(d["city"], d["n"]) for d in r["docs"]] == want, (r, want))
        r = c.q("aggregate sales compute avg(spend) as a, count() as n")
        sp = [d["spend"] for d in arow if "spend" in d]
        check("aggregate without group by", r["groups"] == 1 and abs(r["docs"][0]["a"] - sum(sp) / len(sp)) < 1e-9, r)
        r = c.q("aggregate sales group by citty")
        check("unknown group field is reported", r.get("unknown_fields") == ["citty"], r)
        r = c.q("aggregate sales group by city compute avg() as x")
        check("aggregate syntax error has hint", not r["ok"] and "needs a field" in r["detail"], r)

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

        print("reads inside a transaction see its own writes")
        other = ts.Client()
        before_ids = sorted(d["id"] for d in c.q("find accounts limit 100")["docs"])
        c.q("begin")
        c.q('insert accounts {"owner":"cy","balance":10}')
        c.q('update accounts where owner = "ann" set {"balance":5}')
        c.q('delete accounts where owner = "bob"')
        c.q('insert ledger2 {"note":"new collection inside a transaction"}')
        r = c.q("find accounts order by owner fields owner,balance")
        check("find sees insert/update/delete in the queue",
              [(d["owner"], d["balance"]) for d in r["docs"]] == [("ann", 5), ("cy", 10)] and r.get("includes_uncommitted") == 4, r)
        r = c.q("count accounts where balance < 20")
        check("count sees queued writes", r["count"] == 2, r)
        r = c.q("aggregate accounts compute sum(balance) as total")
        check("aggregate sees queued writes", r["docs"][0]["total"] == 15, r)
        r = c.q("count ledger2")
        check("new collection is visible inside the transaction", r["count"] == 1, r)
        r = other.q("find accounts order by owner fields owner,balance")
        check("other clients still see committed data", [(d["owner"], d["balance"]) for d in r["docs"]] == [("ann", 70), ("bob", 80)], r)
        r = c.q("find accounts where owner = 'ann' join ledger on owner = from as sent")
        check("joins inside the transaction", r["docs"][0]["balance"] == 5 and len(r["docs"][0]["sent"]) >= 1, r)
        c.q("rollback")
        r = c.q("find accounts order by owner fields owner,balance")
        check("rollback leaves no trace", [(d["owner"], d["balance"]) for d in r["docs"]] == [("ann", 70), ("bob", 80)], r)
        r = c.q("count ledger2")
        check("rolled-back insert into a new collection is gone", r["count"] == 0, r)
        r = c.q('insert accounts {"owner":"dee","balance":1}')
        check("ids are not consumed by overlay reads", r["id"] == max(before_ids) + 1, (r, before_ids))
        c.q("delete accounts where owner = 'dee'")
        c.q("begin")
        c.q('update accounts 1 {"balance":71}')
        c.q("count accounts")
        r = c.q("commit")
        r2 = other.q("get accounts 1")
        check("commit after overlay reads applies once", r["ok"] and r2["docs"][0]["balance"] == 71, (r, r2))
        c.q('update accounts 1 {"balance":70}')
        other.close()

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
        c.q('insert companies [{"name":"Acme"},{"name":"Globex"}]')
        c.q('update users 1 {"company_id":2}')
        c.q('update users 2 {"company_id":1}')
        c.q('insert products [{"sku":"A1","title":"Kettle"},{"sku":"B2","title":"Mug"}]')
        c.q('update orders 1 {"sku":"B2"}')
        c.q('update orders 2 {"sku":"A1"}')
        r = c.q("find orders where total > 30 join users on user_id as user join products on sku = sku as product "
                "order by total desc")
        check("two joins in one query",
              [(d["user"]["name"], d["product"][0]["title"]) for d in r["docs"]] == [("Ann", "Mug"), ("Bob", "Kettle")], r)
        r = c.q("find orders where total > 30 join users on user_id as user join companies on user.company_id as company "
                "order by total desc fields total")
        check("chained join through a previous join",
              [(d["total"], d["company"]["name"]) for d in r["docs"]] == [(90, "Globex"), (40, "Acme")], r)
        r = c.q("find orders where total < 10 join users on user_id as user join companies on user.company_id as company")
        check("chain after a missing match -> null", r["docs"][0]["user"] is None and r["docs"][0]["company"] is None, r)
        r = c.q("get orders [1,2] join users on user_id as user")
        check("join in get", [d["user"]["name"] for d in r["docs"]] == ["Ann", "Bob"], r)
        c.q('update users 1 {"bio":"loves kettles"}')
        r = c.q('search users "kettles" join orders on id = user_id as orders')
        check("join in search", r["docs"][0]["name"] == "Ann" and r["docs"][0]["orders"][0]["total"] == 90 and "_score" in r["docs"][0], r)
        c.close()
    finally:
        ts.stop(srv)

    print("transactions in the WAL")
    # จำลองตัดก้อน transaction หลังบรรทัดแรก โดยใช้บรรทัดจริงพร้อม checksum
    with open(os.path.join(data, "devdb.wal"), "a+b") as f:
        f.seek(0)
        lines = f.readlines()
        start = next(i for i, line in enumerate(lines) if line.endswith(b" begin\n"))
        f.writelines(lines[start:start + 2])
    srv = ts.start(data)
    try:
        c = ts.Client()
        r = c.q("get accounts [1,2]")
        check("committed transaction replayed", [d["balance"] for d in r["docs"]] == [70, 80], r)
        r = c.q("count audit")
        check("concurrent transactions replayed", r["count"] == 400, r)
        with open(os.path.join(data, "devdb.wal"), "rb") as wal:
            check("uncommitted block dropped", wal.read() == b"".join(lines))
        r = c.q("describe ix")
        check("index survives restart", any(f["name"] == "s" and f.get("indexed") for f in r["fields"]), r)
        top = sorted(((v, i) for i, v in index_model.items() if v is not None), reverse=True)[:10]
        r = c.q("find ix order by s desc limit 10 fields id")
        check("index order after restart", [d["id"] for d in r["docs"]] == [i for _, i in top], r)
        r = c.q("compact")
        r = c.q("find ix order by s desc limit 10 fields id")
        check("index order after compact", r["ok"] and [d["id"] for d in r["docs"]] == [i for _, i in top], r)
        c.close()
    finally:
        ts.stop(srv)
    shutil.rmtree(data, ignore_errors=True)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
