// DevDB client สำหรับ Node.js (ไม่มี dependency)
//
//   import { DevDB } from "./devdb.mjs";
//   const db = await DevDB.connect({ host: "127.0.0.1", port: 7070, token: undefined });
//   TLS: { tls: true }  (cert ทดสอบ: { tls: true, rejectUnauthorized: false })
//   const id = await db.insert("users", { name: "Ann", age: 31 });
//   const docs = await db.find("users", { where: "age > 30", orderBy: "age desc", limit: 10 });
//   const stop = await db.watch("users", { where: 'city = "BKK"' }, ev => console.log(ev.event, ev.id));
//   db.close();
//
// คำสั่งส่งแบบ pipeline ได้ตามธรรมชาติ: เรียกหลายคำสั่งพร้อมกัน คำตอบกลับตามลำดับ
import net from "node:net";
import tls from "node:tls";

export class DevDBError extends Error {
  constructor(reply) {
    super(reply.error + (reply.detail ? `: ${reply.detail}` : "") + (reply.hint ? ` (hint: ${reply.hint})` : ""));
    this.reply = reply;
  }
}

export const quote = (v) => JSON.stringify(v);
const name = (n) => "`" + String(n).replaceAll("`", "") + "`";

function clauses({ where, orderBy, limit, offset, fields } = {}) {
  const p = [];
  if (where) p.push(`where ${where}`);
  if (orderBy) p.push(`order by ${orderBy}`);
  if (limit != null) p.push(`limit ${Number(limit)}`);
  if (offset) p.push(`offset ${Number(offset)}`);
  if (fields) p.push(`fields ${fields.join(",")}`);
  return p.length ? " " + p.join(" ") : "";
}

export class DevDB {
  #sock; #buf = ""; #waiting = []; #onEvent = null; #opts;

  static async connect(opts = {}) {
    const db = new DevDB(opts);
    await db.#open();
    return db;
  }

  constructor(opts) { this.#opts = { host: "127.0.0.1", port: 7070, ...opts }; }

  #open() {
    return new Promise((resolve, reject) => {
      const o = this.#opts;
      const connect = o.tls
        ? (cb) => tls.connect({ host: o.host, port: o.port, servername: o.host, rejectUnauthorized: o.rejectUnauthorized ?? true, ca: o.ca }, cb)
        : (cb) => net.createConnection({ host: o.host, port: o.port }, cb);
      this.#sock = connect(async () => {
        this.#sock.setNoDelay(true);
        try {
          if (this.#opts.token) await this.command(`auth ${this.#opts.token}`);
          resolve();
        } catch (e) { reject(e); }
      });
      this.#sock.setEncoding("utf8");
      this.#sock.on("error", (e) => { reject(e); for (const w of this.#waiting.splice(0)) w.reject(e); });
      this.#sock.on("data", (chunk) => this.#data(chunk));
    });
  }

  #data(chunk) {
    this.#buf += chunk;
    let i;
    while ((i = this.#buf.indexOf("\n")) >= 0) {
      const msg = JSON.parse(this.#buf.slice(0, i));
      this.#buf = this.#buf.slice(i + 1);
      if (msg.event && this.#onEvent) { this.#onEvent(msg); continue; }
      const w = this.#waiting.shift();
      if (!w) continue;
      if (msg.ok || !w.check) w.resolve(msg); else w.reject(new DevDBError(msg));
    }
  }

  /** ส่งคำสั่ง DQL หนึ่งคำสั่ง */
  command(text, check = true) {
    return new Promise((resolve, reject) => {
      this.#waiting.push({ resolve, reject, check });
      this.#sock.write(text.replaceAll("\n", " ") + "\n");
    });
  }

  async insert(coll, doc) {
    const r = await this.command(`insert ${name(coll)} ${JSON.stringify(doc)}`);
    if (!Array.isArray(doc)) return r.id;
    return r.count ? Array.from({ length: r.count }, (_, k) => r.first_id + k) : [];
  }
  async upsert(coll, key, doc) { return (await this.command(`upsert ${name(coll)} on ${key} ${JSON.stringify(doc)}`)).id; }
  async get(coll, ...ids) { return (await this.command(`get ${name(coll)} ${JSON.stringify(ids)}`)).docs; }
  async find(coll, opts = {}) {
    return (await this.command(`find ${name(coll)}${clauses(opts)}${opts.join ? " join " + opts.join : ""}`)).docs;
  }
  async count(coll, opts = {}) {
    const r = await this.command(`count ${name(coll)}${clauses({ where: opts.where })}${opts.by ? " by " + opts.by : ""}`);
    return opts.by ? r.groups : r.count;
  }
  async search(coll, text, opts = {}) { return (await this.command(`search ${name(coll)} ${quote(text)}${clauses(opts)}`)).docs; }
  async update(coll, target, changes) {
    const t = typeof target === "number" ? String(target) : `where ${target} set`;
    return (await this.command(`update ${name(coll)} ${t} ${JSON.stringify(changes)}`)).updated;
  }
  async delete(coll, target) {
    const t = typeof target === "number" ? String(target) : `where ${target}`;
    return (await this.command(`delete ${name(coll)} ${t}`)).deleted;
  }
  /** คำสั่งเขียนหลายคำสั่งแบบ atomic */
  async transaction(commands) {
    const all = ["begin", ...commands, "commit"].map((c) => this.command(c, false));
    const replies = await Promise.all(all);
    const bad = replies.find((r) => !r.ok);
    if (bad) { await this.command("rollback", false); throw new DevDBError(bad); }
    return replies.at(-1).results;
  }
  /** รับ event realtime บน connection แยก คืนฟังก์ชันสำหรับหยุด */
  async watch(coll, opts, onEvent) {
    const sub = await DevDB.connect(this.#opts);
    sub.#onEvent = onEvent;
    await sub.command(`watch ${name(coll)}${clauses({ where: opts?.where })}`);
    return () => sub.close();
  }
  close() { this.#sock?.end(); }
}
