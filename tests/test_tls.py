"""ทดสอบ TLS: server, HTTPS, SSE, client ในตัว (shell, mcp, load), replica และ client library

รัน: python tests/test_tls.py [path/to/devdb]
Windows สร้าง certificate ทดสอบ (PFX) ด้วย .NET ในหน่วยความจำ ไม่แตะ certificate store
Linux ใช้ openssl CLI สร้าง PEM (ถ้าไม่มี openssl หรือ build ไม่มี TLS จะข้าม)
"""
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "clients", "python"))
import test_server as ts  # noqa: E402
from devdb import DevDB  # noqa: E402

passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    passed += bool(cond)
    failed += not cond
    print(("  ok   " if cond else "  FAIL ") + name + ("" if cond else f" {str(detail)[:300]}"))


def make_cert(d):
    """คืน argument ของ serve สำหรับ TLS หรือ None ถ้าทำไม่ได้"""
    if os.name == "nt":
        # ใช้ไฟล์เดิมซ้ำ: SChannel ต้อง import key เข้า key store ของผู้ใช้ — ไฟล์เดิม = container เดิม (ไม่สะสม)
        cache = os.path.join(HERE, ".tls")
        os.makedirs(cache, exist_ok=True)
        pfx = os.path.join(cache, "test.pfx")
        if os.path.exists(pfx):
            return ["--tls-pfx", pfx, "--tls-pass", "devdb"]
        script = f'''
$rsa = [System.Security.Cryptography.RSA]::Create(2048)
$req = New-Object System.Security.Cryptography.X509Certificates.CertificateRequest("CN=localhost", $rsa, [System.Security.Cryptography.HashAlgorithmName]::SHA256, [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
$san = New-Object System.Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder
$san.AddDnsName("localhost"); $san.AddIpAddress([System.Net.IPAddress]::Parse("127.0.0.1"))
$req.CertificateExtensions.Add($san.Build())
$cert = $req.CreateSelfSigned([DateTimeOffset]::Now.AddDays(-1), [DateTimeOffset]::Now.AddYears(1))
[IO.File]::WriteAllBytes("{pfx}", $cert.Export([System.Security.Cryptography.X509Certificates.X509ContentType]::Pfx, "devdb"))
'''
        subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True, capture_output=True)
        return ["--tls-pfx", pfx, "--tls-pass", "devdb"]
    if not shutil.which("openssl"):
        return None
    cert, key = os.path.join(d, "cert.pem"), os.path.join(d, "key.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days", "2",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"], check=True, capture_output=True)
    return ["--tls-cert", cert, "--tls-key", key]


def tls_client():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def main():
    d = tempfile.mkdtemp(prefix="devdb-tls-")
    args = make_cert(d)
    if args is None:
        print("  skip (openssl not found)")
        print("\n0 passed, 0 failed")
        return
    srv = subprocess.Popen([ts.EXE, "serve", "--memory", "--port", str(ts.PORT), *args],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    time.sleep(0.8)
    if srv.poll() is not None:
        out = srv.stdout.read().decode(errors="replace")
        if "no TLS support" in out:
            print("  skip (this build has no TLS)")
            print("\n0 passed, 0 failed")
            return
        raise RuntimeError(out)
    replica = None
    try:
        print("server")
        ctx = tls_client()
        s = ctx.wrap_socket(socket.create_connection(("127.0.0.1", ts.PORT), timeout=10), server_hostname="localhost")
        check("TLS handshake", s.version() in ("TLSv1.2", "TLSv1.3"), s.version())
        f = s.makefile("rb")
        big = "x" * 200000
        s.sendall(('insert docs {"n":1,"big":"' + big + '"}\nget docs 1\n').encode())
        r1, r2 = json.loads(f.readline()), json.loads(f.readline())
        check("line protocol over TLS (200 KB document both ways)", r1["ok"] and len(r2["docs"][0]["big"]) == 200000, (r1, str(r2)[:80]))
        lines = [f'insert docs {{"n":{i}}}' for i in range(2, 2002)]
        s.sendall(("\n".join(lines) + "\n").encode())
        got = [json.loads(f.readline()) for _ in lines]
        check("2000 pipelined commands over TLS", all(x["ok"] for x in got) and got[-1]["id"] == 2001)
        req = urllib.request.Request(f"https://127.0.0.1:{ts.PORT}/query", data=b"count docs")
        with urllib.request.urlopen(req, context=ctx, timeout=10) as resp:
            check("HTTPS", json.loads(resp.read())["count"] == 2001)
        sse = ctx.wrap_socket(socket.create_connection(("127.0.0.1", ts.PORT), timeout=10), server_hostname="localhost")
        sse.sendall(b"GET /watch?q=docs%20where%20n%20%3E%205000 HTTP/1.1\r\nHost: x\r\n\r\n")
        buf = b""
        while b"data:" not in buf:
            buf += sse.recv(4096)
        s.sendall(b'insert docs {"n":9999}\n')
        f.readline()
        buf = b""
        while b"insert" not in buf:
            buf += sse.recv(4096)
        check("SSE over TLS delivers events", b'"n":9999' in buf, buf[:200])
        sse.close()
        plain = socket.create_connection(("127.0.0.1", ts.PORT), timeout=3)
        plain.sendall(b"ping\n")
        try:
            data = plain.recv(100)
        except OSError:
            data = b""
        check("plain TCP to a TLS port gets no reply", b"pong" not in data, data)
        plain.close()

        print("native clients")
        out = subprocess.run([ts.EXE, "shell", "--port", str(ts.PORT), "--tls-insecure"], input=b"count docs\n", capture_output=True, timeout=20)
        check("shell --tls-insecure", b'"count":2002' in out.stdout, out)
        out = subprocess.run([ts.EXE, "shell", "--port", str(ts.PORT), "--tls"], input=b"count docs\n", capture_output=True, timeout=20)
        check("shell --tls rejects an untrusted certificate", b'"count"' not in out.stdout, out)
        mcp = subprocess.Popen([ts.EXE, "mcp", "--port", str(ts.PORT), "--tls-insecure"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        mcp.stdin.write(b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"devdb_query","arguments":{"command":"count docs"}}}\n')
        mcp.stdin.flush()
        r = json.loads(mcp.stdout.readline())
        mcp.kill()
        check("mcp over TLS", json.loads(r["result"]["content"][0]["text"])["count"] == 2002, r)
        out = subprocess.run([ts.EXE, "load", "--port", str(ts.PORT), "--tls-insecure", "--clients", "4", "--seconds", "1",
                              "--query", "get docs 1"], capture_output=True, timeout=30)
        check("load over TLS", b"requests/sec" in out.stdout and b"completed 0 " not in out.stdout, out.stdout[-200:])

        print("replica over TLS")
        rport = ts.PORT + 1
        replica = subprocess.Popen([ts.EXE, "serve", "--memory", "--port", str(rport), "--replica-of", f"127.0.0.1:{ts.PORT}",
                                    "--leader-tls", "--tls-insecure"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        ok = False
        for _ in range(100):
            try:
                c = ts.Client(rport)
                if c.q("count docs").get("count") == 2002:
                    ok = True
                    break
                c.close()
            except OSError:
                pass
            time.sleep(0.05)
        check("replica follows a TLS leader", ok)

        print("python client")
        db = DevDB("127.0.0.1", ts.PORT, tls=True, tls_verify=False)
        check("DevDB(tls=True)", db.count("docs") == 2002)
        db.close()
    finally:
        if replica:
            replica.kill()
        srv.kill()
        srv.wait()
    shutil.rmtree(d, ignore_errors=True)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
