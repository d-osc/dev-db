"""ทดสอบ MCP server (devdb mcp) แบบที่ AI agent ใช้จริง: JSON-RPC ผ่าน stdio

รัน: python tests/test_mcp.py [path/to/devdb.exe]
"""
import json
import os
import socket
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "bin", "devdb.exe" if os.name == "nt" else "devdb")
PORT = 18070 + os.getpid() % 1000
passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    passed += bool(cond)
    failed += not cond
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f" {detail}"))


def main():
    srv = subprocess.Popen([EXE, "serve", "--memory", "--port", str(PORT)], stdout=subprocess.DEVNULL)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", PORT), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.05)
    mcp = subprocess.Popen([EXE, "mcp", "--port", str(PORT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    seq = [0]

    def call(method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            seq[0] += 1
            msg["id"] = seq[0]
        mcp.stdin.write((json.dumps(msg) + "\n").encode())
        mcp.stdin.flush()
        if notify:
            return None
        return json.loads(mcp.stdout.readline())

    try:
        r = call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
        check("initialize", r["id"] == 1 and r["result"]["serverInfo"]["name"] == "devdb" and r["result"]["protocolVersion"] == "2025-06-18", r)
        call("notifications/initialized", notify=True)
        r = call("tools/list")
        names = [t["name"] for t in r["result"]["tools"]]
        check("tools/list", names == ["devdb_query", "devdb_schema", "devdb_help"], r)
        r = call("tools/call", {"name": "devdb_schema", "arguments": {}})
        check("schema on empty db", "empty" in r["result"]["content"][0]["text"], r)
        r = call("tools/call", {"name": "devdb_query", "arguments": {"command":
             'insert products [{"name":"Kettle","price":890,"tags":["kitchen"]},{"name":"Mug","price":120}]\nfind products where price < 500'}})
        lines = r["result"]["content"][0]["text"].split("\n")
        check("query: two commands, two results", len(lines) == 2 and json.loads(lines[1])["docs"][0]["name"] == "Mug", r)
        check("query: not an error", not r["result"].get("isError"), r)
        r = call("tools/call", {"name": "devdb_query", "arguments": {"command": "find products wher price > 1"}})
        check("query error sets isError", r["result"].get("isError") is True and "hint" in r["result"]["content"][0]["text"], r)
        r = call("tools/call", {"name": "devdb_schema", "arguments": {}})
        sch = json.loads(r["result"]["content"][0]["text"])
        check("schema lists fields", sch[0]["collection"] == "products" and [f["name"] for f in sch[0]["fields"]][:3] == ["id", "name", "price"], sch)
        r = call("tools/call", {"name": "devdb_help", "arguments": {}})
        check("help", "watch" in r["result"]["content"][0]["text"], r)
        r = call("resources/list")
        check("unknown method -> error", r["error"]["code"] == -32601, r)
        r = call("ping")
        check("ping", r["result"] == {}, r)
    finally:
        mcp.kill()
        srv.kill()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
