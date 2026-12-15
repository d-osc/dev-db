"""ทดสอบ authentication: --token (สิทธิ์เต็ม) และ --read-token (อ่านอย่างเดียว)

รัน: python tests/test_auth.py [path/to/devdb.exe]
"""
import json
import os
import socket
import subprocess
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
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f" {detail}"))


def http(path, body=None, token=None):
    req = urllib.request.Request(f"http://127.0.0.1:{ts.PORT}{path}", data=body.encode() if body else None)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def main():
    srv = ts.start(tempfile.mkdtemp(prefix="devdb-auth-"), ("--token", "s3cret-full", "--read-token", "reader 42"))
    try:
        print("TCP")
        c = ts.Client()
        r = c.q("ping")
        check("ping works without auth", r.get("pong") is True, r)
        r = c.q("find users")
        check("read needs auth", not r["ok"] and r["error"] == "authentication required" and "auth" in r["hint"], r)
        r = c.q("auth wrong")
        check("wrong token rejected", not r["ok"] and r["error"] == "invalid token", r)
        r = c.q("auth 'reader 42'")
        check("read token (quoted, with space)", r["ok"] and r["access"] == "read", r)
        r = c.q("count users")
        check("read allowed", r["ok"], r)
        r = c.q('insert users {"a":1}')
        check("write blocked for read token", not r["ok"] and r["error"] == "this token is read-only", r)
        r = c.q("auth s3cret-full")
        check("full token", r["access"] == "full", r)
        r = c.q('insert users {"a":1}')
        check("write allowed", r["ok"] and r["id"] == 1, r)
        c.close()

        print("HTTP")
        st, r = http("/query", "count users")
        check("HTTP without token -> 400", st == 400 and r["error"] == "authentication required", r)
        st, r = http("/query", "count users", "reader 42")
        check("HTTP bearer read token", st == 200 and r["count"] == 1, r)
        st, r = http("/query", 'insert users {"a":2}', "reader 42")
        check("HTTP read token cannot write", st == 400 and r["error"] == "this token is read-only", r)
        st, r = http("/query?token=s3cret-full", 'insert users {"a":2}')
        check("HTTP ?token= full", st == 200 and r["id"] == 2, r)
        st, r = http("/health")
        check("health stays public", st == 200, r)

        print("clients")
        out = subprocess.run([ts.EXE, "shell", "--port", str(ts.PORT), "--token", "s3cret-full"],
                             input=b"count users\n", capture_output=True, timeout=10).stdout
        lines = [json.loads(x) for x in out.decode().strip().split("\n")]
        check("shell --token", len(lines) == 1 and lines[0]["count"] == 2, lines)
        mcp = subprocess.Popen([ts.EXE, "mcp", "--port", str(ts.PORT), "--token", "reader 42"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        mcp.stdin.write(b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"devdb_query","arguments":{"command":"count users"}}}\n')
        mcp.stdin.flush()
        r = json.loads(mcp.stdout.readline())
        mcp.kill()
        check("mcp --token", json.loads(r["result"]["content"][0]["text"])["count"] == 2, r)
    finally:
        ts.stop(srv)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
