"""ตรวจตัวนับข้าม worker, สิทธิ์อ่าน metrics และการไม่บันทึกข้อมูลผู้ใช้ลง log"""
import json
import tempfile
import urllib.request

import test_server as ts


def metrics():
    req = urllib.request.Request(f"http://127.0.0.1:{ts.PORT}/metrics",
                                 headers={"Authorization": "Bearer reader"})
    with urllib.request.urlopen(req, timeout=5) as r:
        assert "version=0.0.4" in r.headers["Content-Type"]
        lines = r.read().decode().splitlines()
    assert "# TYPE devdb_queries_total counter" in lines
    return {k: int(v) for k, v in (line.split() for line in lines if not line.startswith("#"))}


def main():
    with tempfile.TemporaryDirectory() as d:
        server = ts.start(d, ("--token", "private", "--read-token", "reader", "--log-json", "--slow-query-ms", "0"))
        try:
            assert ts.http("/metrics")[0] == ts.http("/metrics?token=invalid")[0] == 401
            assert metrics()["devdb_queries_total"] == 0
            c = ts.Client()
            assert c.q("auth private")["ok"]
            assert c.q('insert t {"s":"sensitive"}')["ok"]
            assert not c.q("unknownsecret")["ok"]
            assert ts.http("/query?token=reader", "count t\nfind t")[0] == 200
            m = metrics()
            assert m["devdb_queries_total"] == m["devdb_slow_queries_total"] == 5, m
            assert m["devdb_query_errors_total"] == 1
            assert m["devdb_connections"] >= 2 and m["devdb_result_bytes_total"] > 0
            assert m["devdb_wal_bytes"] > 0 and m["devdb_lsn"] == 1
            c.close()
        finally:
            ts.stop(server)
        raw = server.stdout.read()
        assert all(s not in raw for s in (b"sensitive", b"private", b"reader", b"unknownsecret")), raw
        logs = [json.loads(line) for line in raw.splitlines() if line.startswith(b"{")]
        assert [e["command"] for e in logs] == ["auth", "insert", "other", "count", "find"], logs
        assert all(e["event"] == "slow_query" and e["duration_us"] >= 0 for e in logs)
        assert not logs[2]["ok"]
        server = ts.start(d, ("--log-json", "--slow-query-ms", "60000"))
        try:
            assert ts.http("/metrics")[0] == 200
            assert ts.http("/query", "ping\ninvalid")[0] == 400
        finally:
            ts.stop(server)
        logs = [json.loads(line) for line in server.stdout.read().splitlines() if line.startswith(b"{")]
        assert len(logs) == 1 and logs[0]["event"] == "query_error", logs
    print("metrics and JSON logs passed")


if __name__ == "__main__":
    main()
