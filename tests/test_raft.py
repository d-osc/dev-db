"""ทดสอบ election, synchronous quorum และ recovery ด้วย process แยกและดิสก์แยก"""
from contextlib import ExitStack
from pathlib import Path
import hashlib
import ssl
import http.client
import test_tls
import os
import signal
import subprocess
import tempfile
import time
import socket

import test_server as ts


def eventually(fn, seconds=10):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(.05)
    raise AssertionError(f"condition failed: {fn()!r}")


def credentials(root, n):
    args = test_tls.make_cert(str(root))
    if not args:
        raise RuntimeError("Raft tests require OpenSSL")
    if os.name == "nt":
        code = r"""$cert = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($env:DEVDB_TEST_PFX, 'devdb', [System.Security.Cryptography.X509Certificates.X509KeyStorageFlags]::EphemeralKeySet)
[Convert]::ToBase64String($cert.RawData)"""
        import base64
        der = base64.b64decode(subprocess.check_output(["powershell", "-NoProfile", "-Command", code],
                                                      env=dict(os.environ, DEVDB_TEST_PFX=args[1])))
    else:
        der = ssl.PEM_cert_to_DER_cert(Path(args[1]).read_text())
    pin = hashlib.sha256(der).hexdigest()
    return [args[0].replace("--", "--raft-"), args[1], args[2].replace("--", "--raft-"), args[3],
            "--raft-pins", ",".join([pin] * n)]


def exercise(n):
    with ExitStack() as resources:
        root = Path(resources.enter_context(tempfile.TemporaryDirectory()))
        peers = ",".join(f"127.0.0.1:{ts.PORT + 10 + i}" for i in range(n))
        procs, clients = {}, {}
        secure = credentials(root, n)

        def cmd(i):
            return [ts.EXE, "serve", "--port", str(ts.PORT + i), "--data", root / str(i),
                    "--raft-id", str(i + 1), "--raft-peers", peers, "--raft-token", "separate-internal-key", *secure,
                    *(["--query-memory-mb", "1", "--max-memory-mb", "64"] if n == 3 else []),
                    "--raft-compact-mb", "1", "--token", "admin", "--read-token", "reader", "--workers", "2"]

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

        def ready(i):
            h = http.client.HTTPConnection("127.0.0.1", ts.PORT + i, timeout=5)
            try:
                h.request("GET", "/ready")
                return h.getresponse().status
            finally:
                h.close()

        def leader():
            roles = {i: c.q("ping") for i, c in clients.items()}
            elected = [i for i, s in roles.items() if s["role"] == "leader" and s["applied_index"]]
            if len(elected) == 1:
                i = elected[0]
                if clients[i].q("collections")["ok"]:
                    return clients[i]
            return None

        if n == 3:
            args = cmd(0)
            missing = args[:args.index("--raft-pins")] + args[args.index("--raft-pins")+2:]
            bad = subprocess.run(missing, capture_output=True, timeout=5)
            assert bad.returncode and b"Raft requires TLS" in bad.stderr
            # A syntactically valid but wrong fingerprint must prevent election.
            pins = secure[-1]
            secure[-1] = ",".join(["0" * 64] * n)
            for i in range(n):
                start(i)
            time.sleep(2)
            assert all(c.q("ping")["role"] != "leader" for c in clients.values())
            assert all(c.q("ping")["last_index"] == 0 for c in clients.values())
            for i in range(n):
                stop(i)
            secure[-1] = pins
        for i in range(n):
            start(i)
        c = eventually(leader)
        state = c.q("ping")
        primary = state["node_id"] - 1
        assert state["quorum"] == n // 2 + 1
        with socket.create_connection(("127.0.0.1", ts.PORT + 10 + primary), timeout=3) as raw:
            raw.sendall(b"plaintext disabled".ljust(96, b" "))
            try:
                assert raw.recv(1) in (b"", b"\x15")
            except ConnectionResetError:
                pass
        others = [i for i in clients if i != primary]
        assert ready(primary) == 200
        assert all(ready(i) == 503 for i in others)
        assert not clients[others[0]].q('insert t {"v":0}')["ok"]
        assert not clients[others[0]].q('INSERT INTO t (v) VALUES (0)')["ok"]
        watcher = ts.Client(ts.PORT + primary)
        resources.callback(watcher.close)
        assert watcher.q("auth reader")["ok"]
        assert not watcher.q("watch t")["ok"]
        assert c.q("auth reader")["ok"]
        before = c.q("ping")["last_index"]
        assert not c.q('insert t {"v":0}')["ok"]
        assert c.q("ping")["last_index"] == before
        assert c.q("auth admin")["ok"]
        assert c.q('insert t {"v":1}')["id"] == 1
        assert watcher.q("watch t")["ok"]
        assert c.q("begin")["ok"]
        assert c.q("INSERT INTO t (v) VALUES (2)")["queued"]
        assert c.q('update t 1 {"v":11}')["queued"]
        assert c.q("commit")["committed"] == 2
        events = [watcher.recv(), watcher.recv()]
        assert {e["event"] for e in events} == {"insert", "update"}, events
        watcher.close()
        assert c.q("index t v")["ok"]
        assert c.q("backup snap.wal")["ok"]
        assert not c.q("checkpoint")["ok"]
        assert not c.q("_replicate")["ok"]
        previous = c.q("ping")
        if n == 3:
            # Block journal replacement after the snapshot is written.
            # The active file must remain byte-for-byte intact for a retry.
            path = root / str(primary) / "devdb.raft"
            blocked = path.with_suffix(".raft.tmp")
            before = path.read_bytes()
            blocked.mkdir()
            try:
                assert not c.q("compact")["ok"]
                assert path.read_bytes() == before
                assert not list(path.parent.glob("devdb-*.ckpt"))
                assert c.q("ping")["snapshot_index"] == 0
                assert c.q("count t")["count"] == 2
            finally:
                blocked.rmdir()
        mark = c.q("compact")
        assert mark["ok"] and mark["snapshot_index"] == previous["commit_index"], mark
        assert c.q("ping")["journal_bytes"] < previous["journal_bytes"]
        eventually(lambda: all(x.q("ping")["snapshot_index"] == mark["snapshot_index"] for x in clients.values()))
        if n == 3:
            for i in range(3):
                assert c.q('insert scratch {"v":"' + "z" * 380000 + '"}')["ok"]
            eventually(lambda: all(x.q("ping")["snapshot_index"] > mark["snapshot_index"] for x in clients.values()))
            assert c.q("drop scratch")["ok"]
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
        assert not c.q("compact")["ok"]  # old leader still offline
        expected.append({"id": 4, "v": 4})
        start(primary)
        goal = c.q("ping")["commit_index"]
        eventually(lambda: all(x.q("ping")["applied_index"] >= goal for x in clients.values()))
        if os.name == "posix" and n == 3:
            # หยุด leader โดยคง process และ socket ไว้ แล้วให้กลับมาเจอ term ใหม่
            old = c.q("ping")["node_id"] - 1
            paused = clients.pop(old)
            procs[old].send_signal(signal.SIGSTOP)
            try:
                c = eventually(leader)
                assert c.q('update t 4 {"v":44}')["ok"]
                expected[-1]["v"] = 44
            finally:
                procs[old].send_signal(signal.SIGCONT)
                clients[old] = paused
            assert not paused.q('insert t {"v":99}')["ok"]
            assert ready(old) == 503
            eventually(lambda: paused.q("ping")["applied_index"] >= c.q("ping")["commit_index"])
        # เสีย quorum ต้องไม่ตอบสำเร็จทั้งเขียนและอ่าน และห้ามแจ้ง event
        c = eventually(leader)
        watcher = ts.Client(ts.PORT + c.q("ping")["node_id"] - 1)
        resources.callback(watcher.close)
        assert watcher.q("auth reader")["ok"]
        assert watcher.q("watch t")["ok"]
        for i in list(clients):
            if clients[i] != c:
                stop(i)
        assert not c.q('insert t {"v":99}')["ok"]
        assert not c.q('find t')["ok"]
        eventually(lambda: c.q("ping")["role"] != "leader")
        assert ready(c.q("ping")["node_id"] - 1) == 503
        assert watcher.q("ping")["pong"]
        watcher.close()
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
        for i in list(clients):
            stop(i)
        snapshot, = (root / "0").glob("devdb-*.ckpt")
        original = snapshot.read_bytes()
        snapshot.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        bad = subprocess.run(cmd(0), capture_output=True, timeout=5)
        assert bad.returncode and b"Raft snapshot" in bad.stderr, bad
        snapshot.write_bytes(original)
        # checksum ผิดกลางไฟล์ต้องปฏิเสธ ไม่ตัดทิ้งเสมือนท้ายไฟล์เขียนไม่ครบ
        contents = bytearray(journal.read_bytes())
        contents[56] ^= 1
        journal.write_bytes(contents)
        bad = subprocess.run(cmd(0), capture_output=True, timeout=5)
        assert bad.returncode and b"damaged Raft journal entry" in bad.stderr, bad
        assert journal.read_bytes() == contents


if __name__ == "__main__":
    exercise(3)
    exercise(5)
    print("Raft elections, majority commits and recovery passed (3 and 5 nodes)")
