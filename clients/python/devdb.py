"""DevDB client สำหรับ Python (ไม่มี dependency นอกจาก standard library)

    from devdb import DevDB

    db = DevDB("127.0.0.1", 7070, token=None)          # TLS: DevDB(..., tls=True) / tls_verify=False สำหรับ cert ทดสอบ
    uid = db.insert("users", {"name": "Ann", "age": 31})
    docs = db.find("users", where="age > 30", order_by="age desc", limit=10)
    for event in db.watch("users", where='city = "BKK"'):   # บล็อกและรับ event ไปเรื่อย ๆ
        print(event["event"], event["id"])

ทุกเมธอดคืน dict ของคำตอบ (หรือค่าที่ดึงออกมาให้แล้ว) และโยน DevDBError เมื่อ "ok" เป็น false
"""
import json
import socket
import ssl
import threading

__all__ = ["DevDB", "DevDBError", "quote"]


class DevDBError(Exception):
    def __init__(self, reply):
        self.reply = reply
        msg = reply.get("error", "error")
        if reply.get("detail"):
            msg += ": " + reply["detail"]
        if reply.get("hint"):
            msg += " (hint: " + reply["hint"] + ")"
        super().__init__(msg)


def quote(value):
    """แปลงค่า Python เป็น literal ของ DQL (string ใส่ quote และ escape ให้)"""
    return json.dumps(value, ensure_ascii=False)


def _name(name):
    return "`" + name.replace("`", "") + "`"


class DevDB:
    def __init__(self, host="127.0.0.1", port=7070, token=None, timeout=30, tls=False, tls_verify=True, tls_ca=None):
        self.host, self.port, self.token, self.timeout = host, port, token, timeout
        self.tls, self.tls_verify, self.tls_ca = tls, tls_verify, tls_ca
        self._lock = threading.Lock()
        self._sock = None
        self._buf = b""

    # ---------- transport ----------

    def _connect(self):
        s = socket.create_connection((self.host, self.port), timeout=self.timeout)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if self.tls:
            ctx = ssl.create_default_context(cafile=self.tls_ca)
            if not self.tls_verify:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            s = ctx.wrap_socket(s, server_hostname=self.host)
        self._sock, self._buf = s, b""
        if self.token:
            self._send(f"auth {self.token}")
            reply = self._recv()
            if not reply.get("ok"):
                raise DevDBError(reply)

    def _send(self, line):
        self._sock.sendall(line.encode("utf-8") + b"\n")

    def _recv(self):
        while b"\n" not in self._buf:
            chunk = self._sock.recv(1 << 20)
            if not chunk:
                raise ConnectionError("DevDB closed the connection")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return json.loads(line)

    def command(self, text, check=True):
        """ส่งคำสั่ง DQL หนึ่งคำสั่ง คืนคำตอบ (dict)"""
        with self._lock:
            if self._sock is None:
                self._connect()
            try:
                self._send(text)
                reply = self._recv()
            except (OSError, ConnectionError):
                self.close()
                raise
        if check and not reply.get("ok"):
            raise DevDBError(reply)
        return reply

    def pipeline(self, commands):
        """ส่งหลายคำสั่งรวดเดียว (เร็วกว่าการส่งทีละคำสั่งมาก) คืนรายการคำตอบตามลำดับ"""
        with self._lock:
            if self._sock is None:
                self._connect()
            self._sock.sendall("".join(c + "\n" for c in commands).encode("utf-8"))
            return [self._recv() for _ in commands]

    def close(self):
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------- helpers ----------

    @staticmethod
    def _clauses(where=None, order_by=None, limit=None, offset=None, fields=None):
        parts = []
        if where:
            parts.append("where " + where)
        if order_by:
            parts.append("order by " + order_by)
        if limit is not None:
            parts.append(f"limit {int(limit)}")
        if offset:
            parts.append(f"offset {int(offset)}")
        if fields:
            parts.append("fields " + ",".join(fields))
        return (" " + " ".join(parts)) if parts else ""

    def insert(self, collection, doc):
        """เพิ่มเอกสารหนึ่งตัว (คืน id) หรือ list ของเอกสาร (คืน list ของ id)"""
        r = self.command(f"insert {_name(collection)} {json.dumps(doc, ensure_ascii=False)}")
        if isinstance(doc, list):
            return list(range(r["first_id"], r["last_id"] + 1)) if r["count"] else []
        return r["id"]

    def upsert(self, collection, key, doc):
        r = self.command(f"upsert {_name(collection)} on {key} {json.dumps(doc, ensure_ascii=False)}")
        return r["id"]

    def get(self, collection, *ids, fields=None):
        r = self.command(f"get {_name(collection)} {json.dumps(list(ids))}" + self._clauses(fields=fields))
        return r["docs"]

    def find(self, collection, where=None, order_by=None, limit=None, offset=None, fields=None, join=None):
        q = f"find {_name(collection)}" + self._clauses(where, order_by, limit, offset, fields)
        if join:
            q += " join " + join
        return self.command(q)["docs"]

    def count(self, collection, where=None, by=None):
        r = self.command(f"count {_name(collection)}" + self._clauses(where) + (f" by {by}" if by else ""))
        return r["groups"] if by else r["count"]

    def search(self, collection, text, where=None, limit=None):
        return self.command(f"search {_name(collection)} {quote(text)}" + self._clauses(where, limit=limit))["docs"]

    def update(self, collection, id_or_where, changes):
        target = f"{int(id_or_where)}" if isinstance(id_or_where, int) else f"where {id_or_where} set"
        return self.command(f"update {_name(collection)} {target} {json.dumps(changes, ensure_ascii=False)}")["updated"]

    def delete(self, collection, id_or_where):
        target = f"{int(id_or_where)}" if isinstance(id_or_where, int) else f"where {id_or_where}"
        return self.command(f"delete {_name(collection)} {target}")["deleted"]

    def transaction(self, commands):
        """รันคำสั่งเขียนหลายคำสั่งแบบ atomic คืนผลของแต่ละคำสั่ง"""
        replies = self.pipeline(["begin", *commands, "commit"])
        for r in replies:
            if not r.get("ok"):
                self.command("rollback", check=False)
                raise DevDBError(r)
        return replies[-1]["results"]

    def watch(self, collection, where=None):
        """generator ของ event realtime (ใช้ connection แยกของตัวเอง)"""
        sub = DevDB(self.host, self.port, self.token, timeout=None, tls=self.tls, tls_verify=self.tls_verify, tls_ca=self.tls_ca)
        try:
            sub.command(f"watch {_name(collection)}" + self._clauses(where))
            while True:
                with sub._lock:
                    event = sub._recv()
                yield event
        finally:
            sub.close()
