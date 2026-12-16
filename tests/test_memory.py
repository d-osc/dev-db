"""ตรวจเพดาน allocation ระหว่าง query, การคืน lock/heap และการปฏิเสธก่อนเริ่มเขียน"""
from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import tempfile

import test_server as ts


def metrics():
    code, body = ts.http("/metrics")
    assert code == 200
    return {k: int(v) for k, v in (s.split() for s in body.splitlines() if s.startswith("devdb_"))}


def denied(r):
    assert r.get("ok") is False and "memory limit" in r["error"], str(r)[:300]


def query_limits(d):
    p = ts.start(d, ("--query-memory-mb", "1", "--max-memory-mb", "96", "--max-result-mb", "0"))
    try:
        c = ts.Client()
        for start in range(0, 40000, 1000):
            data = [{"v": i, "s": "x" * 64} for i in range(start, start + 1000)]
            r = c.q("insert t " + json.dumps(data))
            assert r.get("count") == 1000, r
        assert c.q('insert u {"v":1}')["ok"]
        heavy = ["aggregate t group by v compute count() as n", "count t by v",
                 "SELECT * FROM t ORDER BY v LIMIT 5", "find t limit 40000",
                 "find t join u on v = v limit 40000", "search t \"xxx\" limit 40000"]
        for q in heavy:
            denied(c.q(q))
        assert c.q("count t")["count"] == 40000
        assert c.q('update u 1 {"v":2}')["ok"]
        assert c.q('update t 1 {"v":-1}')["ok"]
        code, body = ts.http("/query", "count t\nfind t limit 40000\nget t 1")
        assert code == 400
        reads = json.loads(body)
        denied(reads[1])
        assert reads[0]["count"] == 40000 and reads[2]["docs"][0]["v"] == -1
        assert c.q("begin")["ok"]
        assert c.q('insert t {"v":-2}')["queued"]
        assert not c.q("find t")["ok"]
        assert c.q("rollback")["ok"]
        assert c.q("count t")["count"] == 40000

        def repeat(_):
            client = ts.Client()
            try:
                for _ in range(6):
                    denied(client.q("find t order by v limit 10"))
                    assert client.q("count t")["count"] == 40000
            finally:
                client.close()

        before = metrics()
        assert before["devdb_heap_limit_bytes"] == 96 << 20
        assert before["devdb_query_memory_limit_bytes"] == 1 << 20
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(repeat, range(12)))
        after = metrics()
        assert after["devdb_memory_rejections_total"] >= 72 + len(heavy)
        assert after["devdb_heap_bytes"] <= before["devdb_heap_bytes"] + (1 << 20), (before, after)
        assert c.q("checkpoint")["ok"]
        c.close()
    finally:
        ts.stop(p)
        if p.returncode not in (-9, 1):
            print(p.stdout.read().decode(errors="replace"))


def heap_limit(d):
    p = ts.start(d, ("--max-memory-mb", "8"))
    try:
        c = ts.Client()
        # เพดานรวมปฏิเสธการเขียนขนาดใหญ่ก่อนแก้ collection
        denied(c.q('insert rejected {"note":"' + "x" * 700000 + '"}'))
        assert c.q("count rejected")["count"] == 0
        assert c.q('insert small {"v":1}')["ok"]
        assert c.q("count small")["count"] == 1
        assert metrics()["devdb_heap_bytes"] < 8 << 20
        c.close()
    finally:
        ts.stop(p)


def rss_pressure(d):
    # Below the process baseline. Status/metrics must still work, and no
    # proposal or collection should be created when a write is refused.
    p = ts.start(d, ("--max-rss-mb", "1"))
    try:
        c = ts.Client()
        before = metrics()
        assert before["devdb_process_resident_bytes"] > before["devdb_rss_limit_bytes"] == 1 << 20
        for _ in range(8):
            denied(c.q('insert pressure {"v":1}'))
        assert c.q("ping")["ok"]
        assert c.q("count pressure")["count"] == 0
        assert metrics()["devdb_write_reserved_bytes"] == 0
        c.close()
    finally:
        ts.stop(p)


def growth_pressure(d):
    p = ts.start(d, ("--max-memory-mb", "8", "--workers", "2"))
    try:
        c = ts.Client()
        accepted = 0
        for i in range(550):
            payload = {f"f{j}": i for j in range(70)}
            r = c.q("insert wide " + json.dumps([payload] * 25))
            if not r["ok"]:
                denied(r)
                break
            accepted += r["count"]
        assert 0 < accepted <= 8192, (accepted, metrics())
        assert metrics()["devdb_heap_overruns_total"] == 0
        assert c.q("count wide")["count"] == accepted
        assert c.q("ping")["ok"]
        assert metrics()["devdb_write_reserved_bytes"] == 0
        c.close()
    finally:
        ts.stop(p)
    p = ts.start(d, ("--max-memory-mb", "64"))
    try:
        c = ts.Client()
        assert c.q("count wide")["count"] == accepted
        assert c.q('insert wide {"v":1}')["ok"]
        c.close()
    finally:
        ts.stop(p)


if __name__ == "__main__":
    for flag in ("--query-memory-mb", "--max-memory-mb", "--max-rss-mb"):
        result = subprocess.run([ts.EXE, "serve", "--memory", flag, "-1"], capture_output=True, timeout=5)
        assert result.returncode and b"memory limits" in result.stderr
    with tempfile.TemporaryDirectory() as d:
        query_limits(d)
    with tempfile.TemporaryDirectory() as d:
        heap_limit(d)
    for run in (rss_pressure, growth_pressure):
        with tempfile.TemporaryDirectory() as d:
            run(d)
    print("query cleanup, concurrent readers, RSS and write admission, restart passed")
