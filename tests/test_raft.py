"""ทดสอบ election, synchronous quorum และ recovery ด้วย process แยกและดิสก์แยก"""
from contextlib import ExitStack
from pathlib import Path
import subprocess
import tempfile
import time

import test_server as ts


def eventually(fn, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(.05)
    raise AssertionError(f"condition failed: {fn()!r}")


def exercise(n):
    with ExitStack() as resources:
        root = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        peers = ",".join(f"127.0.0.1:{ts.PORT + 10 + i}" for i in range(n))
        procs, clients = {}, {}

        def cmd(i):
            return [ts.EXE, "serve", "--port", str(ts.PORT + i), "--data", root / str(i),
                    "--raft-id", str(i + 1), "--raft-peers", peers, "--raft-token", "separate-internal-key",
                    "--token", "admin", "--read-token", "reader", "--workers", "2"]

        def stop(i):
            if i in clients:
                clients.pop(i).close()
            if i in procs:
                p = procs.pop(i)
                ts.stop(p)
                p.stdout.close()

        def start(i):
            p = procs[i] = subprocess.Popen(cmd(i), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            resources.callback(stop, i)
            for _ in range(100):
                assert p.poll() is None, p.stdout.read()
                try:
                    c = clients[i] = ts.Client(ts.PORT + i)
                    assert c.q("auth admin")["ok"]
                    return
                except OSError:
                    time.sleep(.03)
            raise AssertionError("startup timed out")

        def leader():
            roles = {i: c.q("ping") for i, c in clients.items()}
            elected = [i for i, s in roles.items() if s["role"] == "leader" and s["applied_index"]]
            if len(elected) == 1:
                i = elected[0]
                if clients[i].q("collections")["ok"]:
                    return clients[i]
            return None

        for i in range(n):
            start(i)
        c = eventually(leader)
        state = c.q("ping")
        primary = state["node_id"] - 1
        assert state["quorum"] == n // 2 + 1
        others = [i for i in clients if i != primary]
        assert not clients[others[0]].q('insert t {"v":0}')["ok"]
        assert not clients[others[0]].q('INSERT INTO t (v) VALUES (0)')["ok"]
        assert c.q("auth reader")["ok"]
        before = c.q("ping")["last_index"]
        assert not c.q('insert t {"v":0}')["ok"]
        assert c.q("ping")["last_index"] == before
        assert c.q("auth admin")["ok"]
        assert c.q('insert t {"v":1}')["id"] == 1
        assert c.q("begin")["ok"]
        assert c.q("INSERT INTO t (v) VALUES (2)")["queued"]
        assert c.q('update t 1 {"v":11}')["queued"]
        assert c.q("commit")["committed"] == 2
        assert c.q("index t v")["ok"]
        assert c.q("backup snap.wal")["ok"]
        assert not c.q("checkpoint")["ok"]
        assert not c.q("_replicate")["ok"]
        # เหลือพอดี quorum จากนั้นหยุด leader ทันทีหลังได้รับคำตอบ
        for i in others[:n // 2]:
            stop(i)
        assert c.q("INSERT INTO t (v) VALUES (3)")["id"] == 3
        stop(primary)
        for i in others[:n // 2]:
            start(i)
        c = eventually(leader)
        assert c.q("ping")["term"] > state["term"]
        expected = [{"id": 1, "v": 11}, {"id": 2, "v": 2}, {"id": 3, "v": 3}]
        assert c.q("find t")["docs"] == expected
        assert c.q('insert t {"v":4}')["id"] == 4
        expected.append({"id": 4, "v": 4})
        start(primary)
        goal = c.q("ping")["commit_index"]
        eventually(lambda: all(x.q("ping")["applied_index"] >= goal for x in clients.values()))
        # เสีย quorum ต้องไม่ตอบสำเร็จทั้งเขียนและอ่าน และไม่มี event ที่ยังไม่ commit
        c = eventually(leader)
        for i in list(clients):
            if clients[i] != c:
                stop(i)
        assert not c.q('insert t {"v":99}')["ok"]
        assert not c.q('find t')["ok"]
        eventually(lambda: c.q("ping")["role"] != "leader")
        for i in list(clients):
            stop(i)
        journal = root / "0" / "devdb.raft"
        with journal.open("ab") as f:
            f.write(b"partial")
        # ป้องกันการนำ directory เดิมกลับมาเป็นเครื่องอิสระหรือเปลี่ยนสมาชิก
        for args in [[ts.EXE, "serve", "--data", root / "0", "--port", "0"],
                     [*cmd(0)[:6], "--raft-id", "2", *cmd(0)[8:]]]:
            r = subprocess.run(args, capture_output=True, timeout=5)
            assert r.returncode and b"Raft" in r.stderr, r
        for i in range(n):
            start(i)
        c = eventually(leader)
        assert c.q("find t")["docs"] == expected
        assert c.q('insert t {"v":5}')["id"] == 5
        assert c.q("count t")["count"] == 5


if __name__ == "__main__":
    exercise(3)
    exercise(5)
    print("Raft elections, majority commits and recovery passed (3 and 5 nodes)")
