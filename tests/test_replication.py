"""ทดสอบ replication: leader → follower

รัน: python tests/test_replication.py [path/to/devdb.exe]
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_server as ts  # noqa: E402

passed = failed = 0
RPORT = ts.PORT + 1


def check(name, cond, detail=""):
    global passed, failed
    passed += bool(cond)
    failed += not cond
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f" {detail}"))


LOGS = []


def start_replica(extra=()):
    log = tempfile.TemporaryFile()
    LOGS.append(log)
    p = subprocess.Popen([ts.EXE, "serve", "--port", str(RPORT), "--replica-of", f"127.0.0.1:{ts.PORT}", *extra],
                         stdout=subprocess.DEVNULL, stderr=log)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", RPORT), timeout=0.2).close()
            return p
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("replica did not start")


def replica_log():
    f = LOGS[-1]
    f.seek(0)
    return f.read().decode(errors="replace")


def wait_for(fn, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            v = fn()
        except (KeyError, IndexError, TypeError):
            # an error reply (for example an incomplete replica snapshot) is only "not ready" yet
            v = None
        if v:
            return v
        time.sleep(0.05)
    return fn()


def main():
    data = tempfile.mkdtemp(prefix="devdb-leader-")
    leader = ts.start(data, ("--token", "lead"))
    replica = None
    try:
        lc = ts.Client()
        lc.q("auth lead")
        lc.q('insert users [{"name":"Ann","age":31,"bio":"ฐานข้อมูล"},{"name":"Bo","age":17},{"name":"Cy","age":45}]')
        lc.q("delete users 2")

        print("snapshot")
        replica = start_replica(("--leader-token", "lead"))
        rc = ts.Client(RPORT)
        r = wait_for(lambda: rc.q("ping").get("connected") and rc.q("count users")["count"] == 2 and rc.q("ping"))
        check("replica reports role and connection", r and r["role"] == "replica" and r["connected"], r)
        r = rc.q("find users fields id,name")
        check("snapshot keeps ids and deletions", [(d["id"], d["name"]) for d in r["docs"]] == [(1, "Ann"), (3, "Cy")], r)
        r = rc.q('search users "ฐานข้อมูล"')
        check("search works on the replica", r["total"] == 1, r)
        r = lc.q("ping")
        check("leader counts the replica", r["role"] == "leader" and r["replicas"] == 1, r)

        print("live stream")
        wc = ts.Client(RPORT)
        wc.q("watch users where age > 40")
        lc.q('insert users {"name":"Dee","age":60}')
        ev = wc.recv()
        check("watch on the replica sees leader writes", ev["event"] == "insert" and ev["doc"]["name"] == "Dee", ev)
        lc.q('update users where age > 40 set {"vip":true}')
        lc.q("begin")
        lc.q('insert orders {"user_id":1,"total":90}')
        lc.q('update users 1 {"age":32}')
        lc.q("commit")
        r = wait_for(lambda: rc.q("count orders")["count"] == 1 and rc.q("get users 1")["docs"][0]["age"] == 32)
        check("transactions replicate", r, rc.q("get users 1"))
        r = rc.q("count users where vip = true")
        check("update ... where replicates", r["count"] == 2, r)
        r = rc.q('insert users {"name":"X"}')
        check("replica rejects writes with a hint", not r["ok"] and "read-only replica" in r["error"] and str(ts.PORT) in r["hint"], r)
        for i in range(2000):
            lc.send(f'insert events {{"i":{i}}}')
        for i in range(2000):
            lc.recv()
        r = wait_for(lambda: rc.q("count events")["count"] == 2000)
        check("2000 pipelined writes arrive", r, rc.q("count events"))
        wc.close()

        print("leader restart")
        lc.close()
        ts.stop(leader)
        r = wait_for(lambda: rc.q("ping")["connected"] is False)
        check("replica notices the leader is gone and keeps serving reads", r and rc.q("count users")["count"] == 3, rc.q("ping"))
        leader = ts.start(data, ("--token", "lead"))
        lc = ts.Client()
        lc.q("auth lead")
        lc.q('insert users {"name":"After"}')
        r = wait_for(lambda: rc.q("count users where name = 'After'")["count"] == 1, 8)
        check("replica reconnects after the leader comes back", r, rc.q("ping"))
        r = rc.q("count events")
        check("data is complete after reconnect", r["count"] == 2000, r)
        log = replica_log()
        check("reconnect continues from the log (no second snapshot)", log.count("full snapshot") == 1 and "catching up" in log, log)
        lp, rp = lc.q("ping"), rc.q("ping")
        check("replica position equals the leader's", (rp["epoch"], rp["lsn"]) == (lp["epoch"], lp["lsn"]), (lp, rp))
        rc.close()
        replica.kill()
        replica.wait()

        print("replica with --data restarts from its own log")
        rdata = tempfile.mkdtemp(prefix="devdb-replica-")
        replica = start_replica(("--leader-token", "lead", "--data", rdata))
        rc = ts.Client(RPORT)
        r = wait_for(lambda: rc.q("count events")["count"] == 2000)
        check("persistent replica receives the data", r, rc.q("ping"))
        rc.close()
        replica.kill()
        replica.wait()
        for i in range(300):
            lc.send(f'insert events {{"i":{2000 + i}}}')
        for i in range(300):
            lc.recv()
        replica = start_replica(("--leader-token", "lead", "--data", rdata))
        rc = ts.Client(RPORT)
        r = wait_for(lambda: rc.q("count events")["count"] == 2300, 8)
        check("restart catches up with writes made while it was down", r, rc.q("count events"))
        log = replica_log()
        check("restart did not need a snapshot", "catching up" in log and "full snapshot" not in log, log)

        print("compaction keeps the epoch")
        old = lc.q("ping")["epoch"]
        lc.q("compact")
        check("compact keeps the epoch", lc.q("ping")["epoch"] == old)
        lc.q('insert users {"name":"AfterCompact"}')
        r = wait_for(lambda: rc.q("count users where name = 'AfterCompact'")["count"] == 1)
        check("live stream continues across compaction", r)
        rc.close()
        replica.kill()
        replica.wait()
        replica = start_replica(("--leader-token", "lead", "--data", rdata))
        rc = ts.Client(RPORT)
        r = wait_for(lambda: rc.q("count users where name = 'AfterCompact'")["count"] == 1 and rc.q("count events")["count"] == 2300, 8)
        check("restart after compaction catches up without a snapshot", r and "catching up" in replica_log() and "full snapshot" not in replica_log(), replica_log())
        rc.close()
        lc.close()
        shutil.rmtree(rdata, ignore_errors=True)
    finally:
        if replica:
            replica.kill()
        ts.stop(leader)
    shutil.rmtree(data, ignore_errors=True)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
