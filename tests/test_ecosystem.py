"""ทดสอบ backup/restore, web dashboard และ client library (Python, JavaScript)

รัน: python tests/test_ecosystem.py [path/to/devdb.exe]
(ส่วน JavaScript ต้องมี node ใน PATH ถ้าไม่มีจะข้าม)
"""
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "clients", "python"))
import test_server as ts  # noqa: E402
from devdb import DevDB, DevDBError  # noqa: E402

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    passed += bool(cond)
    failed += not cond
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f" {detail}"))


JS = r"""
import { DevDB } from %s;
const db = await DevDB.connect({ port: %d });
const ids = await db.insert("js", [{ n: 1, tag: "a" }, { n: 2, tag: "b" }, { n: 3, tag: "a" }]);
const events = [];
const stop = await db.watch("js", { where: 'tag = "a"' }, (e) => events.push(e.event));
const [found, cnt] = await Promise.all([db.find("js", { where: 'tag = "a"', orderBy: "n desc" }), db.count("js")]);
await db.transaction(['update js 1 {"tag":"c"}', 'insert js {"n":4,"tag":"a"}']);
await new Promise((r) => setTimeout(r, 200));
stop();
let err = "";
try { await db.find("js", { where: "n >" }); } catch (e) { err = e.constructor.name; }
console.log(JSON.stringify({ ids, n: found.map((d) => d.n), cnt, events, err }));
db.close();
"""


def main():
    data = tempfile.mkdtemp(prefix="devdb-eco-")
    srv = ts.start(data)
    try:
        print("dashboard")
        with urllib.request.urlopen(f"http://127.0.0.1:{ts.PORT}/ui", timeout=10) as r:
            html = r.read().decode()
            check("GET /ui serves the dashboard", r.status == 200 and "text/html" in r.headers["Content-Type"] and "EventSource" in html, html[:80])

        print("python client")
        db = DevDB("127.0.0.1", ts.PORT)
        uid = db.insert("people", {"name": "Ann", "age": 31, "city": "BKK"})
        ids = db.insert("people", [{"name": "Bo", "age": 17, "city": "CNX"}, {"name": "Cy", "age": 45, "city": "BKK"}])
        check("insert", uid == 1 and ids == [2, 3], (uid, ids))
        docs = db.find("people", where='city = "BKK"', order_by="age desc", fields=["name"])
        check("find", [d["name"] for d in docs] == ["Cy", "Ann"], docs)
        check("count by", {g["city"]: g["count"] for g in db.count("people", by="city")} == {"BKK": 2, "CNX": 1})
        check("update / get", db.update("people", 2, {"age": 18}) == 1 and db.get("people", 2)[0]["age"] == 18)
        check("upsert", db.upsert("people", "name", {"name": "Dee", "age": 50}) == 4)
        try:
            db.find("people", where="age >")
            check("errors raise DevDBError", False)
        except DevDBError as e:
            check("errors raise DevDBError", "hint" in str(e), str(e))
        events = []

        def listen():
            for ev in db.watch("people", where="age > 40"):
                events.append(ev["event"])
                if len(events) == 2:
                    break
        t = threading.Thread(target=listen)
        t.start()
        import time
        time.sleep(0.3)
        res = db.transaction(['insert people {"name":"Eve","age":60}', 'update people 1 {"age":41}'])
        t.join(timeout=5)
        check("transaction + watch", len(res) == 2 and sorted(events) == ["enter", "insert"], (res, events))
        replies = db.pipeline([f'insert bulk {{"i":{i}}}' for i in range(1000)])
        check("pipeline 1000 inserts", all(r["ok"] for r in replies) and db.count("bulk") == 1000)

        print("javascript client")
        node = shutil.which("node")
        if node:
            mod = "file:///" + os.path.join(os.path.dirname(HERE), "clients", "js", "devdb.mjs").replace("\\", "/")
            script = os.path.join(data, "t.mjs")
            with open(script, "w", encoding="utf-8") as f:
                f.write(JS % (repr(mod).replace("'", '"'), ts.PORT))
            out = subprocess.run([node, script], capture_output=True, timeout=20, text=True)
            import json
            try:
                r = json.loads(out.stdout.strip().splitlines()[-1])
            except Exception:
                r = {"stdout": out.stdout, "stderr": out.stderr}
            check("js insert/find/count", r.get("ids") == [1, 2, 3] and r.get("n") == [3, 1] and r.get("cnt") == 3, r)
            check("js transaction + watch", sorted(r.get("events", [])) == ["insert", "leave"], r)
            check("js errors throw DevDBError", r.get("err") == "DevDBError", r)
        else:
            print("  skip (node not found)")

        print("backup / restore")
        r = db.command("backup snap-1.wal")
        check("backup", r["ok"] and r["backup"].endswith("backups/snap-1.wal"), r)
        r = db.command("backup ../evil.wal", check=False)
        check("backup rejects paths", not r["ok"], r)
        before = db.count("people"), db.count("bulk")
        db.close()
    finally:
        ts.stop(srv)
    restored = tempfile.mkdtemp(prefix="devdb-restored-")
    shutil.rmtree(restored)
    out = subprocess.run([ts.EXE, "restore", os.path.join(data, "backups", "snap-1.wal"), "--data", restored], capture_output=True)
    check("restore command", out.returncode == 0 and b"restored" in out.stdout, out)
    out2 = subprocess.run([ts.EXE, "restore", os.path.join(data, "backups", "snap-1.wal"), "--data", restored], capture_output=True)
    check("restore refuses to overwrite without --force", out2.returncode != 0, out2)
    srv = ts.start(restored)
    try:
        db = DevDB("127.0.0.1", ts.PORT)
        after = db.count("people"), db.count("bulk")
        check("restored data matches", after == before, (before, after))
        check("ids continue after restore", db.insert("people", {"name": "New"}) == 6)
        db.close()
    finally:
        ts.stop(srv)
    shutil.rmtree(data, ignore_errors=True)
    shutil.rmtree(restored, ignore_errors=True)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
