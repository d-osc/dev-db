"""สลับ leader ในเครื่องเดียวด้วย process จริงและโฟลเดอร์ชั่วคราว"""
from contextlib import contextmanager
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import test_server as ts
from test_replication import wait_for


@contextmanager
def node(data, port, source=None, log=None):
    args = [ts.EXE, "serve", "--data", data, "--port", str(port), "--sync", "always"]
    if source:
        args += ["--replica-of", f"127.0.0.1:{source}"]
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=log if log else subprocess.STDOUT)
    try:
        for _ in range(100):
            if p.poll() is not None:
                raise RuntimeError(p.stdout.read())
            try:
                c = ts.Client(port)
                break
            except OSError:
                time.sleep(.05)
        else:
            raise RuntimeError("server startup timed out")
        try:
            yield c
        finally:
            c.close()
    finally:
        ts.stop(p)
        p.stdout.close()


def cli(cmd, path, *args, ok=True):
    r = subprocess.run([ts.EXE, cmd, "--data", path, *map(str, args)], capture_output=True, timeout=10)
    assert (r.returncode == 0) == ok, (args, r.stdout, r.stderr)
    return json.loads(r.stdout) if ok else r.stderr


def main():
    a, b = ts.PORT, ts.PORT + 1
    with tempfile.TemporaryDirectory() as d:
        original, standby, partial, stale = [Path(d) / s for s in ("a", "b", "partial", "stale")]
        with node(original, a) as leader:
            assert leader.q('insert t [{"n":1},{"n":2}]')["ok"]
            with node(standby, b, a) as follower:
                assert wait_for(lambda: follower.q("ping")["connected"])
                assert leader.q('insert t {"n":3}')["ok"]
                pos = leader.q("ping")
                e, l = pos["epoch"], pos["lsn"]
                args = ("--expect-epoch", e, "--expect-lsn", l)
                assert wait_for(lambda: follower.q("ping")["lsn"] == l)
                assert b"locked" in cli("promote", standby, *args, ok=False)
                assert b"locked" in cli("serve", standby, "--port", 0, ok=False)
            # จำลองขาดการเชื่อมต่อก่อน #snapshot-end
            partial.mkdir()
            wal = standby / "devdb.wal"
            lines = wal.read_bytes().splitlines(keepends=True)
            cut = next(i for i, line in enumerate(lines) if b" #repl " in line)
            (partial / "devdb.wal").write_bytes(b"".join(lines[:cut]))
            assert cli("check", partial)["role"] == "incomplete_snapshot"
            assert b"complete" in cli("promote", partial, *args, ok=False)
            with node(partial, b, a) as follower:
                assert wait_for(lambda: follower.q("ping")["connected"])
                assert follower.q("count t")["count"] == 3
                assert follower.q("checkpoint")["ok"]
            assert cli("check", partial)["role"] == "replica"
        shutil.copytree(original, stale)
        old = wal.read_bytes()
        assert b"promote" in cli("serve", standby, "--port", 0, ok=False)
        assert b"position" in cli("promote", standby, *args[:-1], l + 1, ok=False)
        assert b"position" in cli("promote", standby, "--expect-epoch", e + 1, "--expect-lsn", l, ok=False)
        assert wal.read_bytes() == old
        wal.write_bytes(old + b"~partial")
        assert b"torn" in cli("promote", standby, *args, ok=False)
        wal.write_bytes(old)
        r = cli("promote", standby, *args)
        assert r["role"] == "leader" and r["epoch"] > e and r["lsn"] == l and r["documents"] == 3, r
        assert b"complete" in cli("promote", standby, *args, ok=False)
        with node(standby, b) as new:
            assert new.q("ping")["epoch"] == r["epoch"]
            assert new.q('insert t {"n":4}')["id"] == 4
            with node(original, a, b) as rejoined:
                assert wait_for(lambda: rejoined.q("ping")["connected"])
                assert rejoined.q("get t 4")["docs"][0]["n"] == 4
                assert not rejoined.q("delete t 4")["ok"]
            assert new.q('insert t {"n":5}')["id"] == 5
            with node(original, a, b) as rejoined:
                assert wait_for(lambda: rejoined.q("count t").get("count") == 5)
        # เครื่องที่รู้ epoch ใหม่แล้วต้องไม่ย้อนกลับไปรับ snapshot ของ leader เก่า
        log = Path(d) / "replica.log"
        with log.open("wb") as f, node(stale, b), node(original, a, b, log=f) as follower:
            assert wait_for(lambda: b"refusing stale leader" in log.read_bytes())
            assert follower.q("ping")["epoch"] == r["epoch"] and not follower.q("ping")["connected"]
            assert follower.q("count t")["count"] == 5
    print("offline promotion, recovery and epoch checks passed")


if __name__ == "__main__":
    main()
