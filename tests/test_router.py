"""ทดสอบ devdb router: 3 shard + router เทียบผลกับ server เครื่องเดียวที่มีข้อมูลชุดเดียวกัน

รัน: python tests/test_router.py [path/to/devdb]
"""
import json
import os
import random
import socket
import subprocess
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_server as ts  # noqa: E402

passed = failed = 0
BASE = ts.PORT + 100


def check(name, cond, detail=""):
    global passed, failed
    passed += bool(cond)
    failed += not cond
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f" {str(detail)[:400]}"))


def spawn(args, port):
    p = subprocess.Popen([ts.EXE, *args, "--port", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            c = ts.Client(port)
            c.q("ping")
            return p, c
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("did not start: " + " ".join(args))


def strip(r):
    r = dict(r)
    r.pop("took_us", None)
    return r


def no_ids(docs):
    return [{k: v for k, v in d.items() if k != "id"} for d in docs]


def close(a, b):
    if isinstance(a, float) or isinstance(b, float):
        return a is not None and b is not None and abs(a - b) < 1e-6 * max(1, abs(a))
    return a == b


def tie_only(q, a, b):
    """ค่าที่ใช้เรียงเท่ากัน ต่างกันแค่เอกสารไหนมาก่อนในกลุ่มที่เท่ากัน (id สากลไม่ใช่ลำดับ insert)"""
    key = q.split("order by ")[1].split()[0]
    return [d.get(key) for d in a] == [d.get(key) for d in b] if all(key in d for d in a + b) else "order by age" in q


def same_docs(a, b):
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if x.keys() != y.keys() or not all(close(x[k], y[k]) for k in x):
            return False
    return True


def main():
    procs = []
    try:
        shards = []
        for i in range(3):
            p, c = spawn(["serve", "--memory"], BASE + 1 + i)
            procs.append(p)
            shards.append(c)
        rp, r = spawn(["router", "--shards", ",".join(f"127.0.0.1:{BASE + 1 + i}" for i in range(3))], BASE)
        procs.append(rp)
        sp, ref = spawn(["serve", "--memory"], BASE + 5)
        procs.append(sp)

        print("load")
        rnd = random.Random(3)
        cities = ["Bangkok", "Tokyo", "Seoul", "Paris", "Lima", "Oslo"]
        words = ["alpha", "beta", "gamma", "delta"]
        docs = [{"name": f"user{i:05d}", "age": rnd.randint(18, 80), "city": rnd.choice(cities),
                 "score": round(rnd.random() * 100, 3), "email": f"u{i}@x.io",
                 "bio": " ".join(rnd.choice(words) for _ in range(3))} for i in range(3000)]
        rids = []
        for k in range(0, 2400, 400):
            body = "[" + ",".join(json.dumps(d) for d in docs[k:k + 400]) + "]"
            a, b = r.q("insert people " + body), ref.q("insert people " + body)
            rids += a.get("ids", [])
            check(f"bulk insert {k}", a["ok"] and a["count"] == 400 and len(a["ids"]) == 400, a)
        for d in docs[2400:]:
            a, b = r.q("insert people " + json.dumps(d)), ref.q("insert people " + json.dumps(d))
            rids.append(a["id"])
        check("ids are unique", len(set(rids)) == 3000)
        per = [s.q("count people")["count"] for s in shards]
        check("documents spread over all shards", min(per) >= 900 and sum(per) == 3000, per)

        print("reads compared with one server")
        for q in ['count people', 'count people where city = "Tokyo" and age > 40', 'count people where bio contains "alp"']:
            check(q, r.q(q)["count"] == ref.q(q)["count"], (r.q(q), ref.q(q)))
        a, b = r.q("count people by city"), ref.q("count people by city")
        check("count by", a["count"] == b["count"] and a["distinct"] == b["distinct"]
              and {json.dumps(g, sort_keys=True) for g in a["groups"]} == {json.dumps(g, sort_keys=True) for g in b["groups"]}, (a, b))
        for q in ["find people where age > 30 order by score desc limit 10 offset 5 fields name, score",
                  'find people where city = "Lima" order by name limit 20',
                  "find people order by age, limit 7 fields name".replace(",", ""),
                  "find people where age >= 70 order by score limit 400 offset 10 fields name, score"]:
            a, b = r.q(q), ref.q(q)
            da, db_ = no_ids(a["docs"]), no_ids(b["docs"])
            diff = [(i, x, y) for i, (x, y) in enumerate(zip(da, db_)) if x != y][:3]
            check(q[:70], a["ok"] and a["total"] == b["total"] and a["count"] == b["count"] and a.get("more") == b.get("more")
                  and (da == db_ or tie_only(q, da, db_)), diff or (strip(a), strip(b)))
        a = r.q("find people where age > 75 limit 1000")
        b = ref.q("find people where age > 75 limit 1000")
        check("find without order: same documents", sorted(d["name"] for d in a["docs"]) == sorted(d["name"] for d in b["docs"]))
        check("find without order follows global id", [d["id"] for d in a["docs"]] == sorted(d["id"] for d in a["docs"]))
        a = r.q("find people where age > 75 limit 5 offset 10 fields name")
        check("fields without id stay without id", a["count"] == 5 and all(list(d) == ["name"] for d in a["docs"]), a)
        a, b = r.q("stats people score where city = \"Paris\""), ref.q("stats people score where city = \"Paris\"")
        check("stats", all(close(a[k], b[k]) for k in ["count", "sum", "min", "max", "avg"]), (a, b))
        q = ("aggregate people where age > 20 group by city compute count() as n, avg(score) as s, sum(age), min(age), "
             "max(score) having n > 300 order by n desc limit 4")
        a, b = r.q(q), ref.q(q)
        check("aggregate with having/order/limit", a["ok"] and a["groups"] == b["groups"] and same_docs(a["docs"], b["docs"]), (a, b))
        q = "aggregate people compute count(), avg(age)"
        a, b = r.q(q), ref.q(q)
        check("aggregate without group by", same_docs(a["docs"], b["docs"]), (a, b))
        a = r.q("aggregate people group by city compute count_distinct(email)")
        check("count_distinct is refused", not a["ok"] and "router" in a["error"], a)
        a, b = r.q('search people "alpha gamma" limit 10'), ref.q('search people "alpha gamma" limit 10')
        check("search total and ranking", a["total"] == b["total"] and a["count"] == 10
              and all(a["docs"][i]["_score"] >= a["docs"][i + 1]["_score"] for i in range(9)), (strip(a), strip(b)))
        a, b = r.q("SELECT city, COUNT(*) AS n FROM people WHERE age < 30 GROUP BY city ORDER BY n DESC"), \
            ref.q("SELECT city, COUNT(*) AS n FROM people WHERE age < 30 GROUP BY city ORDER BY n DESC")
        check("SQL through the router", a["ok"] and same_docs(a["docs"], b["docs"]), (a, b))

        print("ids")
        pick = [rids[7], rids[1500], rids[2999], rids[3]]
        a = r.q("get people " + json.dumps(pick))
        check("get [ids] keeps the requested order", [d["id"] for d in a["docs"]] == pick
              and [d["name"] for d in a["docs"]] == [docs[7]["name"], docs[1500]["name"], docs[2999]["name"], docs[3]["name"]], a)
        a = r.q(f"get people [{rids[10]}] fields name")
        check("get with fields", a["docs"] == [{"name": docs[10]["name"]}], a)
        a = r.q(f'update people {rids[20]} {{"vip":true}}')
        check("update by id", a.get("updated") == 1 and r.q(f"get people {rids[20]}")["docs"][0]["vip"] is True, a)
        a = r.q(f"delete people [{rids[30]},{rids[31]},{rids[32]}]")
        check("delete [ids] on several shards", a.get("deleted") == 3 and r.q("count people")["count"] == 2997, a)
        ref.q("delete people where name in [\"user00030\",\"user00031\",\"user00032\"]")
        a, b = r.q('update people where city = "Oslo" set {"north":true}'), ref.q('update people where city = "Oslo" set {"north":true}')
        check("update where sums all shards", a["updated"] == b["updated"] and a["updated"] > 0, (a, b))
        a, b = r.q("delete people where age = 18"), ref.q("delete people where age = 18")
        check("delete where sums all shards", a["deleted"] == b["deleted"], (a, b))
        a = r.q('upsert people on email {"email":"new@x.io","name":"New"}')
        b = r.q('upsert people on email {"email":"new@x.io","name":"Newer"}')
        check("upsert creates once, then updates", a["created"] is True and b["created"] is False and a["id"] == b["id"], (a, b))
        a = r.q('upsert people on email {"email":"u100@x.io","age":99}')
        check("upsert finds a document on any shard", a["created"] is False and a["id"] == rids[100], a)
        check("refused: id condition", not r.q("find people where id > 5")["ok"])
        check("refused: join", not r.q("find people join people on email")["ok"])
        check("refused: transaction", not r.q("begin")["ok"])

        print("watch")
        w = ts.Client(BASE)
        a = w.q('watch people where city = "Tokyo" fields name')
        check("watch through the router", a["ok"] and a["shards"] == 3, a)
        ids = [r.q('insert people {"name":"W%d","city":"Tokyo"}' % i)["id"] for i in range(3)]
        evs = [w.recv() for _ in range(3)]
        check("events from every shard with global ids", sorted(e["id"] for e in evs) == sorted(ids)
              and all(e["watch"] == a["watch"] and e["doc"]["name"].startswith("W") for e in evs), evs)
        check("unwatch", w.q(f"unwatch {a['watch']}")["unwatched"] == 1)
        r.q('insert people {"name":"after","city":"Tokyo"}')
        w.sock.settimeout(0.3)
        try:
            extra = w.recv()
        except OSError:
            extra = None
        check("no events after unwatch", extra is None, extra)
        w.close()

        print("admin")
        a = r.q("collections")
        check("collections sums counts", a["collections"][0]["count"] == r.q("count people")["count"], a)
        check("describe", r.q("describe people")["count"] == r.q("count people")["count"])
        check("index on every shard", r.q("index people score")["ok"] and all(s.q("describe people")["ok"] for s in shards))
        a = r.q("ping")
        check("ping lists shards", a["role"] == "router" and a["up"] == 3, a)
        body = urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{BASE}/query", data=b"count people"), timeout=10).read()
        check("HTTP through the router", json.loads(body)["count"] == r.q("count people")["count"])
        check("help", r.q("help")["ok"])

        print("shard down")
        procs[2].kill()
        procs[2].wait()
        time.sleep(0.2)
        a = r.q("count people")
        check("a missing shard is reported", not a["ok"] and a["error"] == "shard unavailable", a)
        a = r.q("ping")
        check("ping shows the shard down", a["up"] == 2 and a["down"] == 1, a)
        r.close()
        for s in shards:
            try:
                s.close()
            except OSError:
                pass
        ref.close()
    finally:
        for p in procs:
            p.kill()
            p.wait()

    print("adding a shard")
    procs = []
    try:
        shard_ports = [BASE + 1, BASE + 2]
        for port in shard_ports:
            p, s = spawn(["serve", "--memory"], port)
            procs.append(p)
            s.close()
        rp, r = spawn(["router", "--shards", ",".join(f"127.0.0.1:{p}" for p in shard_ports)], BASE)
        first = r.q("insert t [" + ",".join(json.dumps({"n": i}) for i in range(4000)) + "]")
        old_ids = first["id_ranges"]
        r.close()
        rp.kill()
        rp.wait()
        p, s = spawn(["serve", "--memory"], BASE + 3)
        procs.append(p)
        rp, r = spawn(["router", "--shards", ",".join(f"127.0.0.1:{p}" for p in shard_ports + [BASE + 3])], BASE)
        procs.append(rp)
        a = r.q(f"get t [{old_ids[0]['first_id']},{old_ids[1]['last_id']}]")
        check("ids stay the same after adding a shard", [d["n"] for d in a["docs"]] == [0, 3999], a)
        time.sleep(2.5)
        for k in range(10):
            r.q("insert t [" + ",".join(json.dumps({"n": 4000 + k * 200 + i}) for i in range(200)) + "]")
        new = s.q("count t")["count"]
        check("the new empty shard receives new documents first", new >= 1000, new)
        check("count across all shards", r.q("count t")["count"] == 6000)
        a = r.q("ping")
        check("ping shows documents per shard", sum(x["docs"] for x in a["shards"]) >= 6000 - 2000, a)
        r.close()
        s.close()
    finally:
        for p in procs:
            p.kill()
            p.wait()

    rebalance_tests()

    print("router auth")
    procs = []
    try:
        p, s = spawn(["serve", "--memory", "--token", "shardsecret"], BASE + 1)
        procs.append(p)
        rp = subprocess.Popen([ts.EXE, "router", "--shards", f"127.0.0.1:{BASE + 1}", "--shard-token", "shardsecret",
                               "--token", "routersecret", "--port", str(BASE)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(rp)
        time.sleep(0.5)
        c = ts.Client(BASE)
        check("router asks for its token", not c.q("count t")["ok"])
        check("auth then query (router uses --shard-token)", c.q("auth routersecret")["ok"] and c.q('insert t {"a":1}')["ok"]
              and c.q("count t")["count"] == 1)
        c.close()
        s.close()
    finally:
        for p in procs:
            p.kill()
            p.wait()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


def has_gid(x):
    if isinstance(x, dict):
        return "_gid" in x or any(has_gid(v) for v in x.values())
    if isinstance(x, list):
        return any(has_gid(v) for v in x)
    return False


def rebalance_tests():
    print("rebalance")
    procs = []
    try:
        ports = [BASE + 1, BASE + 2]
        shard_clients = []
        for port in ports:
            p, c = spawn(["serve", "--memory"], port)
            procs.append(p)
            shard_clients.append(c)
        rp, r = spawn(["router", "--shards", ",".join(f"127.0.0.1:{x}" for x in ports)], BASE)
        ids = {}
        for k in range(0, 6000, 500):
            body = ",".join(json.dumps({"n": i, "tag": "t%d" % (i % 7), "meta": {"k": i % 5}}) for i in range(k, k + 500))
            res = r.q("insert t [" + body + "]")
            for i, g in zip(range(k, k + 500), res["ids"]):
                ids[g] = i
        r.close()
        rp.kill()
        rp.wait()
        p, c = spawn(["serve", "--memory"], BASE + 3)
        procs.append(p)
        shard_clients.append(c)
        ports.append(BASE + 3)
        rp, r = spawn(["router", "--shards", ",".join(f"127.0.0.1:{x}" for x in ports)], BASE)
        procs.append(rp)
        res = r.q("rebalance")
        per = [sc.q("count t")["count"] for sc in shard_clients]
        check("rebalance moves documents to the new shard", res.get("ok") and res["moved"] > 1500 and min(per) >= 1990 and sum(per) == 6000, (res, per))
        allids = sorted(ids)
        got = {}
        for k in range(0, len(allids), 500):
            a = r.q("get t " + json.dumps(allids[k:k + 500]))
            for d in a["docs"]:
                got[d["id"]] = d["n"]
        check("every old id still returns its document", got == ids, (len(got), len(ids)))
        a = r.q("find t where n < 20 order by n limit 20")
        check("find shows original ids and no _gid", [d["id"] for d in a["docs"]] == sorted(ids, key=lambda g: ids[g])[:20] and not has_gid(a), a)
        a = r.q("find t where meta.k = 3 limit 3000 fields n")
        check("projections hide _gid", a["total"] == 1200 and not has_gid(a) and all(list(d) == ["n"] for d in a["docs"]), str(a)[:200])
        check("describe hides _gid", not any(f["name"] == "_gid" for f in r.q("describe t")["fields"]))
        moved_local = shard_clients[2].q("find t limit 3")["docs"]
        mids = [d["_gid"] for d in moved_local]
        a = r.q("update t %d {\"v\": 1}" % mids[0])
        check("update by a moved id", a.get("updated") == 1 and r.q("get t %d" % mids[0])["docs"][0].get("v") == 1, a)
        a = r.q("update t %s {\"v\": 2}" % json.dumps(mids[1:] + [allids[0]]))
        check("update a mix of moved and unmoved ids", a.get("updated") == 3, a)
        a = r.q("delete t [%d]" % mids[2])
        check("delete by a moved id", a.get("deleted") == 1 and r.q("count t")["count"] == 5999, a)
        n1 = ids[mids[1]]
        a = r.q('upsert t on n {"n": %d, "w": true}' % n1)
        check("upsert of a moved document keeps its id", a.get("created") is False and a["id"] == mids[1], a)
        check("a second rebalance moves nothing", r.q("rebalance")["moved"] == 0)

        print("id table")
        live = [g for g in allids if g != mids[2]]

        def get_all(router):
            seen = {}
            for k in range(0, len(live), 500):
                for d in router.q("get t " + json.dumps(live[k:k + 500]))["docs"]:
                    seen[d["id"]] = d["n"]
            return seen
        pg = r.q("ping")
        # เอกสารที่ย้ายแล้วถูกลบไปหนึ่งตัว (mids[2]) จึงหายจากตารางไปหนึ่ง
        check("router remembers where moved documents went", pg["moved_ids"] == res["moved"] - 1, (pg, res["moved"]))
        fb0 = pg["id_fallbacks"]
        seen = get_all(r)
        check("reading every id needs no extra lookups", r.q("ping")["id_fallbacks"] == fb0 and len(seen) == len(live), (r.q("ping"), len(seen)))
        known = pg["moved_ids"]
        r.close()
        rp.kill()
        rp.wait()
        rp, r = spawn(["router", "--shards", ",".join(f"127.0.0.1:{x}" for x in ports)], BASE)
        procs.append(rp)
        loaded = False
        for _ in range(100):
            if r.q("ping")["moved_ids"] >= known - 1:
                loaded = True
                break
            time.sleep(0.05)
        check("a restarted router reloads the table from the shards", loaded, r.q("ping"))
        seen = get_all(r)
        check("after a restart moved ids are found directly", r.q("ping")["id_fallbacks"] == 0 and seen == {g: ids[g] for g in live},
              (r.q("ping"), len(seen)))

        print("deleted ids leave the table")
        before = r.q("ping")["moved_ids"]
        gone = [d["_gid"] for d in shard_clients[2].q("find t limit 5 offset 10 fields _gid")["docs"]]
        a = r.q("delete t " + json.dumps(gone))
        check("delete by moved ids removes them from the table", a.get("deleted") == 5 and r.q("ping")["moved_ids"] == before - 5,
              (a, r.q("ping")["moved_ids"], before))
        before = r.q("ping")["moved_ids"]
        in_range = sum(sc.q("count t where n < 300 and _gid exists")["count"] for sc in shard_clients)
        a = r.q("delete t where n < 300")
        dropped = False
        for _ in range(60):
            if r.q("ping")["moved_ids"] == before - in_range:
                dropped = True
                break
            time.sleep(0.1)
        check("delete where: the router clears its table shortly after (%d moved ids)" % in_range,
              a.get("deleted", 0) >= 290 and in_range > 0 and dropped, (a, r.q("ping")["moved_ids"], before, in_range))
        fb = r.q("ping")["id_fallbacks"]
        check("get of a deleted moved id finds nothing", r.q("get t " + json.dumps(gone[:2]))["count"] == 0 and r.q("ping")["moved_ids"] == before - in_range)
        alive_ids = set()
        for k in range(0, len(allids), 500):
            for d in r.q("get t " + json.dumps(allids[k:k + 500]) + " fields id")["docs"]:
                alive_ids.add(d["id"])

        print("rebalance while writing")
        p, c = spawn(["serve", "--memory"], BASE + 4)
        procs.append(p)
        shard_clients.append(c)
        ports.append(BASE + 4)
        r.close()
        rp.kill()
        rp.wait()
        rp, r = spawn(["router", "--shards", ",".join(f"127.0.0.1:{x}" for x in ports)], BASE)
        procs.append(rp)
        stop = threading.Event()
        live_ids = [g for g in allids[3:] if g in alive_ids]
        last = {}
        new_ids = []
        errs = []

        def writer():
            w = ts.Client(BASE)
            rnd = random.Random(9)
            k = 0
            while not stop.is_set():
                g = rnd.choice(live_ids)
                a = w.q("update t %d {\"v\": %d}" % (g, k))
                if a.get("updated") != 1:
                    errs.append((g, a))
                last[g] = k
                if k % 10 == 0:
                    new_ids.append(w.q('insert t {"n": %d}' % (100000 + k))["id"])
                k += 1
            w.close()
        th = threading.Thread(target=writer)
        th.start()
        time.sleep(0.3)
        res = r.q("rebalance")
        time.sleep(0.3)
        stop.set()
        th.join()
        per = [sc.q("count t")["count"] for sc in shard_clients]
        check("rebalance under writes", res.get("ok") and res["moved"] > 0 and max(per) - min(per) <= 60, (res, per))
        check("no update missed its document", not errs, errs[:3])
        wrong = []
        keys = list(last)
        for k in range(0, len(keys), 500):
            for d in r.q("get t " + json.dumps(keys[k:k + 500]) + " fields id, v")["docs"]:
                if d.get("v") != last[d["id"]]:
                    wrong.append(d)
        check("every update made during rebalance survived (%d ids)" % len(last), not wrong and len(last) > 50, wrong[:3])
        a = r.q("get t " + json.dumps(new_ids))
        check("inserts made during rebalance are all there", a["count"] == len(new_ids), (a["count"], len(new_ids)))
        check("total count is exact", r.q("count t")["count"] == len(alive_ids) + len(new_ids))
        check("drop clears the table", r.q("drop t")["ok"] and r.q("ping")["moved_ids"] == 0, r.q("ping"))
        r.close()
        for sc in shard_clients:
            sc.close()
    finally:
        for p in procs:
            p.kill()
            p.wait()


if __name__ == "__main__":
    main()
