"""ชุดทดสอบ end-to-end ของ DevDB server

รัน:  python tests/test_server.py            (ใช้ bin/devdb.exe)
      python tests/test_server.py path/to/devdb.exe

ทดสอบผ่าน network จริง: TCP line protocol, HTTP, SSE, realtime watch,
การเขียนพร้อมกันหลาย client, WAL หลัง restart และ compact
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "bin", "devdb.exe" if os.name == "nt" else "devdb")
PORT = 17070 + os.getpid() % 1000

passed = 0
failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        failed += 1
        print(f"  FAIL {name} {detail}")


class Client:
    """TCP line-protocol client"""

    def __init__(self, port=PORT):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        self.buf = b""

    def send(self, line):
        self.sock.sendall(line.encode() + b"\n")

    def recv(self):
        while b"\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("closed")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def q(self, line):
        self.send(line)
        return self.recv()

    def close(self):
        self.sock.close()


def http(path, body=None):
    url = f"http://127.0.0.1:{PORT}{path}"
    data = body.encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def start(data_dir, extra=()):
    p = subprocess.Popen([EXE, "serve", "--port", str(PORT), "--data", data_dir, "--workers", "4", *extra],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=0.2).close()
            return p
        except OSError:
            time.sleep(0.05)
    p.kill()
    raise RuntimeError("server did not start: " + p.stdout.read().decode(errors="replace"))


def stop(p):
    p.kill()
    p.wait()


def main():
    data = tempfile.mkdtemp(prefix="devdb-test-")
    server = start(data)
    try:
        run_tests(data)
    finally:
        stop(server)
    # ---- restart: WAL replay ----
    print("restart (WAL replay)")
    server = start(data)
    try:
        c = Client()
        r = c.q("count users")
        check("documents survive restart", r["ok"] and r["count"] == 4, r)
        r = c.q("get users 2")
        check("updated values survive restart", r["docs"][0]["age"] == 41 and r["docs"][0]["tags"] == ["x", "y"], r)
        r = c.q("get users 3")
        check("deleted stays deleted", r["count"] == 0 and r["missing"] == [3], r)
        r = c.q("insert users {\"name\":\"After\"}")
        check("ids continue after restart", r["id"] == 10, r)
        r = c.q("compact")
        check("compact", r["ok"] and r["compacted"], r)
        r = c.q("insert users {\"name\":\"AfterCompact\"}")
        check("ids continue after compact", r["id"] == 11, r)
        r = c.q("search users \"ฐานข้อมูล\"")
        check("text index rebuilt by compact", r["total"] == 1, r)
        c.close()
    finally:
        stop(server)
    print("restart after compact")
    server = start(data)
    try:
        c = Client()
        r = c.q("find users order by id fields id,name")
        ids = [d["id"] for d in r["docs"]]
        check("snapshot restores ids", ids == [1, 2, 4, 5, 10, 11], ids)
        r = c.q("insert users {\"name\":\"Next\"}")
        check("ids continue after snapshot", r["id"] == 12, r)
        r = c.q("get users 2")
        check("values after snapshot", r["docs"][0]["age"] == 41, r)
        c.close()
    finally:
        stop(server)
    shutil.rmtree(data, ignore_errors=True)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


def run_tests(data):
    print("TCP line protocol")
    c = Client()
    r = c.q("ping")
    check("ping", r["ok"] and r["pong"] and r["role"] == "leader", r)
    r = c.q('insert users {"name":"Ann","age":31,"city":"BKK","bio":"loves fast databases"}')
    check("insert one", r["ok"] and r["id"] == 1, r)
    r = c.q('insert users [{"name":"Bo","age":40,"city":"CNX","tags":["x","y"]},'
            '{"name":"Cy","age":17,"city":"BKK"},{"name":"Dee","age":55.5,"city":"HKT","bio":"ระบบฐานข้อมูลเร็วมาก"}]')
    check("bulk insert", r["ok"] and r["first_id"] == 2 and r["last_id"] == 4, r)
    # multi-line JSON on the line protocol (newline inside brackets continues the command)
    c.send('insert users {\n  "name": "Eve",\n  "age": 28,\n  "city": "BKK"\n}')
    r = c.recv()
    check("multi-line JSON command", r["ok"] and r["id"] == 5, r)
    r = c.q('find users where age >= 18 and city = "BKK" order by age desc fields name,age')
    check("find + order + fields", [d["name"] for d in r["docs"]] == ["Ann", "Eve"] and "city" not in r["docs"][0], r)
    r = c.q("find users where city in ['BKK','HKT'] and not (age < 30)")
    check("in / not / single quotes", sorted(d["name"] for d in r["docs"]) == ["Ann", "Dee"], r)
    r = c.q("find users where bio contains 'FAST'")
    check("contains is case-insensitive", r["total"] == 1 and r["docs"][0]["name"] == "Ann", r)
    r = c.q("find users where name prefix 'd'")
    check("prefix", r["total"] == 1, r)
    r = c.q("find users where bio missing")
    check("missing", r["total"] == 3, r)
    r = c.q("find users where age > 30 limit 1")
    check("limit + more flag", r["count"] == 1 and r["total"] == 3 and r.get("more") is True, r)
    r = c.q("count users by city")
    check("count by", r["groups"][0] == {"city": "BKK", "count": 3}, r)
    r = c.q("stats users age")
    check("stats", r["count"] == 5 and r["min"] == 17 and r["max"] == 55.5, r)
    r = c.q('search users "database"')
    check("search prefix match", r["total"] == 1 and r["docs"][0]["name"] == "Ann", r)
    r = c.q('search users "ฐานข้อมูล"')
    check("search thai", r["total"] == 1 and r["docs"][0]["name"] == "Dee", r)
    r = c.q("find users where agee > 1")
    check("did-you-mean field", "did you mean 'age'" in r.get("warning", ""), r)
    r = c.q("find user")
    check("did-you-mean collection", "did you mean 'users'" in r.get("warning", ""), r)
    r = c.q("find users wher age > 1")
    check("syntax error has hint", not r["ok"] and "hint" in r and r["near"].startswith("wher"), r)
    r = c.q('insert users {"id":9}')
    check("id is reserved", not r["ok"], r)
    r = c.q('insert users {"name":}')
    check("invalid JSON rejected", not r["ok"] and r["error"] == "invalid JSON document", r)
    r = c.q("describe users")
    names = [f["name"] for f in r["fields"]]
    check("describe", r["ok"] and names[:3] == ["id", "name", "age"], r)

    print("realtime watch (TCP)")
    w = Client()
    r = w.q('watch users where city = "BKK"')
    check("watch ok", r["ok"] and r["watch"] >= 1, r)
    wid = r["watch"]
    c.q('insert users {"name":"Fay","city":"BKK"}')
    ev = w.recv()
    check("insert event", ev["event"] == "insert" and ev["doc"]["name"] == "Fay" and ev["watch"] == wid, ev)
    c.q('insert users {"name":"Gus","city":"CNX"}')
    c.q('update users 2 {"city":"BKK","age":41}')
    ev = w.recv()
    check("enter event (non-matching insert skipped)", ev["event"] == "enter" and ev["id"] == 2, ev)
    c.q('update users 2 {"city":"CNX"}')
    ev = w.recv()
    check("leave event", ev["event"] == "leave" and ev["id"] == 2, ev)
    c.q('update users 1 {"age":32}')
    ev = w.recv()
    check("update event", ev["event"] == "update" and ev["doc"]["age"] == 32, ev)
    c.q("delete users 3")
    ev = w.recv()
    check("delete event", ev["event"] == "delete" and ev["id"] == 3, ev)
    r = w.q(f"unwatch {wid}")
    check("unwatch", r["unwatched"] == 1, r)
    c.q('insert users {"name":"Hal","city":"BKK"}')
    r = w.q("ping")
    check("no events after unwatch", r.get("pong") is True, r)
    w.close()
    c.q("delete users [6,7]")   # Fay, Gus  → ลบเพื่อให้การทดสอบ restart นับได้ตรง
    c.q("delete users 8")       # Hal (id 8)
    r = c.q("count users")
    check("count after deletes", r["count"] == 4, r)

    print("HTTP")
    st, body = http("/health")
    check("GET /health", st == 200 and json.loads(body)["ok"], body)
    st, body = http("/")
    check("GET / shows help", st == 200 and "DevDB" in body and "watch" in body, body[:80])
    st, body = http("/query", "find users where age > 30 fields name")
    check("POST /query", st == 200 and json.loads(body)["total"] == 3, body)
    st, body = http("/query?q=" + urllib.parse.quote("count users where city = 'BKK'"))
    check("GET /query?q=", st == 200 and json.loads(body)["count"] == 2, body)
    st, body = http("/query", "count users\ncount users where age > 50\n")
    arr = json.loads(body)
    check("POST batch returns array", isinstance(arr, list) and arr[0]["count"] == 4 and arr[1]["count"] == 1, body)
    st, body = http("/query", "find users wher x")
    check("HTTP 400 on error", st == 400 and not json.loads(body)["ok"], body)
    st, body = http("/query", 'insert users {\n "name": "Ivy",\n "age": 22\n}')
    check("POST multi-line JSON", st == 200 and json.loads(body)["id"] == 9, body)
    c.q("delete users 9")

    print("SSE watch")
    s = socket.create_connection(("127.0.0.1", PORT), timeout=10)
    s.sendall(b"GET /watch?q=" + urllib.parse.quote("users where age > 50").encode() + b" HTTP/1.1\r\nHost: x\r\n\r\n")
    got = b""
    while b"\r\n\r\n" not in got or b"data:" not in got:
        got += s.recv(4096)
    check("SSE headers", b"text/event-stream" in got and b'"watch"' in got, got)
    c.q('update users 4 {"age":60}')
    got = b""
    while b"\n\n" not in got:
        got += s.recv(4096)
    ev = json.loads(got.split(b"data: ", 1)[1].split(b"\n\n")[0])
    check("SSE event", ev["event"] == "update" and ev["doc"]["age"] == 60, ev)
    s.close()
    c.q('update users 4 {"age":55.5}')
    c.q('update users 2 {"tags":["x","y"]}')

    print("concurrency")
    errors = []

    def writer(k):
        try:
            cl = Client()
            for i in range(200):
                r = cl.q(f'insert load {{"k":{k},"i":{i}}}')
                if not r["ok"]:
                    errors.append(r)
            cl.close()
        except Exception as e:  # noqa
            errors.append(repr(e))

    def reader():
        try:
            cl = Client()
            for _ in range(200):
                r = cl.q("count load where k >= 0")
                if not r["ok"]:
                    errors.append(r)
            cl.close()
        except Exception as e:  # noqa
            errors.append(repr(e))

    ts = [threading.Thread(target=writer, args=(k,)) for k in range(20)] + [threading.Thread(target=reader) for _ in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    r = c.q("count load")
    check("20 writers x 200 inserts + 20 readers", not errors and r["count"] == 4000, (errors[:3], r))
    r = c.q("count load by k limit 3")
    check("per-writer counts", all(g["count"] == 200 for g in r["groups"]), r)
    # many idle connections
    many = [socket.create_connection(("127.0.0.1", PORT)) for _ in range(500)]
    r = c.q("ping")
    check("500 extra open connections", r.get("pong") is True, r)
    for s2 in many:
        s2.close()
    r = c.q("drop load")
    check("drop", r["dropped"] is True, r)
    c.close()


if __name__ == "__main__":
    main()
