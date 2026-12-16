"""Run a bounded local or multi-host Raft soak. JSON lines on stdout."""
import argparse
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
CLOCK = time.monotonic


def report(event, **data):
    print(json.dumps(dict(event=event, unix=int(time.time()), **data)), flush=True)


def local_group(resources, exe, token):
    sys.path.insert(0, str(ROOT / "tests"))
    from test_raft import credentials
    root = Path(resources.enter_context(tempfile.TemporaryDirectory(prefix="devdb-soak-")))
    opts = credentials(root, 3)
    with ExitStack() as sockets:
        ports = []
        for _ in range(6):
            s = sockets.enter_context(socket.socket())
            s.bind(("127.0.0.1", 0))
            ports.append(s.getsockname()[1])
    nodes = [("127.0.0.1", p) for p in ports[:3]]
    peers = ",".join(f"127.0.0.1:{p}" for p in ports[3:])
    secret = secrets.token_hex(24)
    processes = {}

    def stop(i):
        p = processes.pop(i, None)
        if p:
            p.kill()
            p.wait(timeout=10)

    def start(i):
        processes[i] = subprocess.Popen(
            [exe, "serve", "--port", str(ports[i]), "--workers", "4",
             "--data", root / str(i), "--token", token, "--raft-id", str(i+1),
             "--raft-peers", peers, "--raft-token", secret, *opts,
             "--raft-compact-mb", "1", "--max-rss-mb", "256", "--max-memory-mb", "128"],
            stdout=subprocess.DEVNULL)
        if processes[i].poll() is not None:
            raise RuntimeError(f"node {i+1} failed to start")

    for i in range(3):
        resources.callback(stop, i)
        start(i)
    return nodes, start, stop


class Client:
    def __init__(self, nodes, token, ctx):
        self.nodes, self.token, self.ctx = nodes, token, ctx
        self.active = None
        self.index = 0
        self.reconnects = self.uncertain = 0

    def close(self):
        if self.active:
            self.active.close()
            self.active = None

    def raw(self, command):
        self.sock.sendall(command.encode() + b"\n")
        data = self.reader.readline(65536)
        if not data:
            raise EOFError
        return json.loads(data)

    def connect(self, i):
        self.close()
        self.active = ExitStack()
        host, port = self.nodes[i]
        sock = self.active.enter_context(socket.create_connection((host, port), timeout=5))
        if self.ctx:
            sock = self.active.enter_context(self.ctx.wrap_socket(sock, server_hostname=host))
        self.sock = sock
        self.reader = self.active.enter_context(sock.makefile("rb"))
        if not self.raw("auth " + self.token)["ok"]:
            raise RuntimeError("client authentication failed")
        ping = self.raw("ping")
        if ping.get("node_id") != i+1 or not ping.get("raft"):
            raise RuntimeError("supply voter client endpoints in --raft-id order")
        return ping

    def request(self, command):
        deadline = CLOCK() + 25
        while CLOCK() < deadline:
            try:
                if not self.active and self.connect(self.index)["role"] != "leader":
                    raise ConnectionError
                reply = self.raw(command)
                if reply.get("ok"):
                    return reply
                error = reply.get("error", "")
                if error.startswith("commit uncertain"):
                    self.uncertain += 1
                elif error != "not leader or no quorum":
                    raise RuntimeError(error)
            except ssl.SSLCertVerificationError:
                raise
            except (EOFError, OSError):
                pass
            self.close()
            self.reconnects += 1
            self.index = (self.index + 1) % len(self.nodes)
            time.sleep(.12)
        raise TimeoutError("no successful operation within 25s")


def inspect(nodes, token, ctx):
    samples = []
    for i, node in enumerate(nodes):
        try:
            with closing(Client(nodes, token, ctx)) as c:
                status = c.connect(i)
            h = http.client.HTTPSConnection(*node, timeout=4, context=ctx) if ctx else http.client.HTTPConnection(*node, timeout=4)
            with closing(h):
                h.request("GET", "/metrics", headers={"Authorization": "Bearer " + token, "Connection": "close"})
                response = h.getresponse()
                if response.status != 200:
                    raise RuntimeError("metrics unavailable")
                metrics = dict(line.split() for line in response.read().decode().splitlines() if line.startswith("devdb_"))
            samples.append(dict(node=i+1, role=status["role"], term=status["term"],
                                commit=status["commit_index"], applied=status["applied_index"],
                                snapshot=status["snapshot_index"], journal=status["journal_bytes"],
                                rss=int(metrics["devdb_process_resident_bytes"]),
                                rejects=int(metrics["devdb_memory_rejections_total"]),
                                snapshot_errors=int(metrics["devdb_raft_snapshot_failures_total"])))
        except ssl.SSLCertVerificationError:
            raise
        except (EOFError, OSError):
            samples.append(dict(node=i+1, role="unavailable"))
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--local", action="store_true", help="start three isolated loopback processes")
    target.add_argument("--nodes", help="TLS client host:port,... in voter order (dedicated staging only)")
    parser.add_argument("--ca", help="trusted CA PEM for remote client TLS")
    parser.add_argument("--exe", default=ROOT / "bin" / ("devdb.exe" if os.name == "nt" else "devdb"))
    parser.add_argument("--seconds", type=int, default=72*3600)
    parser.add_argument("--clients", type=int, default=4)
    parser.add_argument("--rate", type=float, default=2, help="write/read pairs per client per second")
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--failover-every", type=int, default=0, help="local only, kill leader and rejoin after 3s")
    a = parser.parse_args()
    if not (1 <= a.clients <= 256 and 0 < a.rate <= 1000 and a.seconds > 0 and a.interval > 0):
        parser.error("invalid clients, rate, seconds or interval")
    if a.failover_every and (not a.local or a.failover_every < 10):
        parser.error("automatic failover exercises require --local and an interval of at least 10s")
    with ExitStack() as stack:
        if a.local:
            token = secrets.token_hex(24)
            nodes, start, stop = local_group(stack, a.exe, token)
            ctx = None
        else:
            token = os.environ.get("DEVDB_CLIENT_TOKEN", "")
            if not token or any(s.isspace() for s in token):
                parser.error("set DEVDB_CLIENT_TOKEN to a client token without whitespace")
            nodes = [(h, int(p)) for h, p in (s.rsplit(":", 1) for s in a.nodes.split(","))]
            if len(set(nodes)) != len(nodes) or len(nodes) not in (3, 5):
                parser.error("expected 3 or 5 distinct client endpoints")
            ctx = ssl.create_default_context(cafile=a.ca)
        table = "soak_" + secrets.token_hex(6)
        with closing(Client(nodes, token, ctx)) as c:
            c.request("count " + table)
        initial = inspect(nodes, token, ctx)
        if any(n["role"] == "unavailable" for n in initial):
            raise RuntimeError("not all voters reachable at startup")
        report("start", table=table, seconds=a.seconds, clients=a.clients, rate=a.rate, local=a.local, nodes=initial)
        started = CLOCK()
        end = started + a.seconds
        done = threading.Event()
        counts = Counter()
        lock = threading.Lock()
        latency = deque(maxlen=10000)
        clients = [stack.enter_context(closing(Client(nodes, token, ctx))) for _ in range(a.clients)]
        # Each worker owns its keys. Retry only the identical idempotent upsert.
        def worker(i):
            c = clients[i]
            seq = 0
            values = {}
            while CLOCK() < end and not done.is_set():
                t = CLOCK()
                key = f"{i}_{seq % 32}"
                value = dict(slot=key, seq=seq, data="a"*768)
                reply = c.request(f"upsert {table} on slot " + json.dumps(value))
                seq += 1
                found = c.request(f'find {table} where slot = "{key}" limit 2')["docs"]
                if len(found) != 1 or any(found[0].get(k) != v for k, v in value.items()):
                    raise RuntimeError(f"readback mismatch for {key} after {reply}")
                values[key] = value
                elapsed = CLOCK()-t
                with lock:
                    counts["pairs"] += 1
                    latency.append(elapsed*1000)
                done.wait(max(0, min(end-CLOCK(), 1/a.rate-elapsed)))
            return values

        def stats():
            with lock:
                times = sorted(latency)
                result = dict(counts)
            for p in (50, 95, 99):
                result[f"p{p}_ms"] = round(times[(len(times)-1)*p//100], 2) if times else 0
            return dict(result, elapsed=round(CLOCK()-started, 2),
                        reconnects=sum(c.reconnects for c in clients),
                        uncertain=sum(c.uncertain for c in clients))

        with ThreadPoolExecutor(max_workers=a.clients) as pool:
            tasks = [pool.submit(worker, i) for i in range(a.clients)]
            sample, kill = started+a.interval, started+a.failover_every
            try:
                while CLOCK() < end:
                    for task in tasks:
                        if task.done():
                            task.result()
                    if a.failover_every and CLOCK() >= kill and end-CLOCK() > 6:
                        leader, = [s["node"]-1 for s in inspect(nodes, token, ctx) if s["role"] == "leader"]
                        report("stop_leader", node=leader+1)
                        stop(leader)
                        time.sleep(3)
                        new, = [s["node"]-1 for s in inspect(nodes, token, ctx) if s["role"] == "leader"]
                        if new == leader:
                            raise RuntimeError("no failover")
                        start(leader)
                        report("rejoin", node=leader+1, leader=new+1)
                        counts["failovers"] += 1
                        kill += a.failover_every
                    if CLOCK() >= sample:
                        report("sample", **stats(), nodes=inspect(nodes, token, ctx))
                        sample += a.interval
                    time.sleep(.2)
            finally:
                done.set()
            expected = {k: v for t in tasks for k, v in t.result().items()}
        if not expected:
            raise RuntimeError("no successful readbacks")
        with closing(Client(nodes, token, ctx)) as c:
            if c.request("count " + table)["count"] != len(expected):
                raise RuntimeError("unexpected document count")
            for k, value in expected.items():
                docs = c.request(f'find {table} where slot = "{k}" limit 2')["docs"]
                if len(docs) != 1 or any(docs[0].get(f) != v for f, v in value.items()):
                    raise RuntimeError("final mismatch for " + k)
        deadline = CLOCK() + 25
        while True:
            last = inspect(nodes, token, ctx)
            if (sum(s["role"] == "leader" for s in last) == 1 and
                    all(s["role"] in ("leader", "follower") for s in last) and
                    len({s["applied"] for s in last} | {s["commit"] for s in last}) == 1):
                break
            if CLOCK() > deadline:
                raise RuntimeError(f"voters did not converge: {last}")
            time.sleep(.3)
        if any(x["snapshot_errors"] > y["snapshot_errors"] for x, y in zip(last, initial)):
            raise RuntimeError("snapshot failure observed")
        report("pass", **stats(), verified=len(expected), nodes=last)


if __name__ == "__main__":
    main()
