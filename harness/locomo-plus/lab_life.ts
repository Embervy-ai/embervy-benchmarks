/**
 * Isolated 1.0.18 laboratory for LoCoMo-Plus Cognitive.
 * Uses the exact frozen product workers from PRODUCT_TREE (unchanged) with local SQLite/R2/Vectorize
 * and the real Cloudflare Workers AI embeddings cached on disk.
 *
 * Usage: bun lab_locomo.ts <case_json_path> <lore_json_path | none>
 */
import { Database } from "bun:sqlite";
import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

const HERE = import.meta.dir;
const PRODUCT = process.env.PRODUCT_TREE!;
const [caseFile, loreFile] = [process.argv[2], process.argv[3] ?? "none"];
const RES = JSON.parse(readFileSync(process.env.BENCH_RESOURCES!, "utf8"));
const CF = readFileSync(process.env.BENCH_ENV_FILE!, "utf8").match(/^CLOUDFLARE_API_TOKEN=(.*)$/m)![1].trim().replace(/^"|"$/g, "");

const RealDate = Date;
let clock = RealDate.now();
const setClock = (iso: string) => { clock = RealDate.parse(iso); };
const sqlNow = () => new RealDate(clock).toISOString().slice(0, 19).replace("T", " ");
class LabDate extends RealDate {
  constructor(...args: any[]) { args.length ? super(...(args as [any])) : super(clock); }
  static now() { return clock; }
}
(globalThis as any).Date = LabDate;
const today = new RealDate(RealDate.now()).toISOString().slice(0, 10);

function d1(schemaPath: string) {
  const db = new Database(":memory:");
  db.exec(readFileSync(schemaPath, "utf8"));
  // Defaults like CURRENT_TIMESTAMP come from SQLite's own (real) clock: every value within a day of the real now becomes the life's now.
  const real = (d: number) => new RealDate(RealDate.now() + d * 86400_000).toISOString().slice(0, 19).replace("T", " ");
  const settle = () => {
    const from = real(-1), to = real(1);
    for (const { name } of db.query("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE '%VIRTUAL%' AND name NOT LIKE 'sqlite_%'").all() as any[]) {
      if (/_(data|idx|content|docsize|config)$/.test(name)) continue;
      for (const col of db.query(`PRAGMA table_info(${name})`).all() as any[]) {
        if (/TEXT/i.test(col.type)) db.query(`UPDATE ${name} SET ${col.name} = ? WHERE length(${col.name}) = 19 AND ${col.name} BETWEEN ? AND ?`).run(sqlNow(), from, to);
      }
    }
  };
  // Every place where the real day still shows up in the life's database.
  const leaks = () => {
    const days = [real(-1), real(0), real(1)].map((d) => d.slice(0, 10)), out: string[] = [];
    for (const { name } of db.query("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE '%VIRTUAL%' AND name NOT LIKE 'sqlite_%'").all() as any[]) {
      if (/_(data|idx|content|docsize|config)$/.test(name)) continue;
      for (const col of db.query(`PRAGMA table_info(${name})`).all() as any[]) for (const d of days) {
        const n = (db.query(`SELECT COUNT(*) AS n FROM ${name} WHERE CAST(${col.name} AS TEXT) LIKE ?`).get(`%${d}%`) as any).n;
        if (n) out.push(`${name}.${col.name} ${d} x${n}`);
      }
    }
    return out;
  };
  const prepare = (sql: string) => {
    let binds: any[] = [];
    const text = () => sql.replaceAll("'now'", `'${sqlNow()}'`);
    const api = {
      bind(...args: any[]) { binds = args.map((a) => (a === undefined ? null : typeof a === "boolean" ? Number(a) : a)); return api; },
      async first(col?: string) { const row = db.query(text()).get(...binds) as any; return row ? (col ? row[col] : row) : null; },
      async all() { return { results: db.query(text()).all(...binds), success: true, meta: {} }; },
      async raw() { return db.query(text()).values(...binds); },
      async run() { return api.sync(); },
      sync() {
        const q = db.query(text());
        if (/\breturning\b/i.test(sql) || /^\s*(select|pragma|with)\b/i.test(sql)) return { results: q.all(...binds), success: true, meta: { changes: 0 } };
        const r = q.run(...binds);
        return { results: [], success: true, meta: { changes: r.changes, last_row_id: Number(r.lastInsertRowid) } };
      },
    };
    return api;
  };
  return { db, settle, leaks, binding: {
    prepare,
    async batch(stmts: any[]) { return db.transaction(() => stmts.map((s) => s.sync()))(); },
    async exec(sql: string) { db.exec(sql); return { count: 1, duration: 0 }; },
  } };
}

function r2() {
  const m = new Map<string, string>();
  return {
    async put(k: string, v: any) { m.set(k, typeof v === "string" ? v : await new Response(v).text()); },
    async get(k: string) { const v = m.get(k); return v === undefined ? null : { text: async () => v, arrayBuffer: async () => new TextEncoder().encode(v).buffer }; },
    async delete(k: string | string[]) { for (const x of Array.isArray(k) ? k : [k]) m.delete(x); },
    async list(o?: { prefix?: string; cursor?: string }) {
      const p = o?.prefix ?? "";
      return { objects: [...m.keys()].filter((k) => k.startsWith(p)).map((key) => ({ key, size: m.get(key)!.length })), truncated: false };
    },
  };
}

function vectorize() {
  const m = new Map<string, { values: Float32Array; metadata: Record<string, any> }>();
  const norm = (v: number[]) => {
    const a = Float32Array.from(v); let s = 0; for (let i = 0; i < a.length; i++) s += a[i] * a[i];
    const d = Math.sqrt(s) || 1; for (let i = 0; i < a.length; i++) a[i] /= d; return a;
  };
  return {
    size: () => m.size,
    async upsert(rows: { id: string; values: number[]; metadata?: Record<string, any> }[]) {
      for (const r of rows) m.set(r.id, { values: norm(r.values), metadata: r.metadata ?? {} });
      return { mutationId: "lab" };
    },
    async deleteByIds(ids: string[]) { for (const id of ids) m.delete(id); return { mutationId: "lab" }; },
    async query(vec: number[], o: { topK?: number; filter?: Record<string, any> } = {}) {
      const q = norm(vec), f = o.filter ?? {}, hits: { id: string; score: number; metadata: Record<string, any> }[] = [];
      for (const [id, r] of m) {
        let ok = true;
        for (const [k, v] of Object.entries(f)) if (r.metadata[k] !== v) { ok = false; break; }
        if (!ok) continue;
        let dot = 0; for (let i = 0; i < q.length; i++) dot += q[i] * r.values[i];
        hits.push({ id, score: dot, metadata: r.metadata });
      }
      hits.sort((a, b) => b.score - a.score);
      return { matches: hits.slice(0, o.topK ?? 10) };
    },
  };
}

const cache = new Database(join(HERE, "emb-cache.sqlite"));
cache.exec("PRAGMA busy_timeout=30000; PRAGMA journal_mode=WAL; CREATE TABLE IF NOT EXISTS emb (k BLOB PRIMARY KEY, v BLOB) WITHOUT ROWID");
async function cf(model: string, body: unknown): Promise<any> {
  for (let attempt = 0; ; attempt++) {
    try {
      const res = await fetch(`https://api.cloudflare.com/client/v4/accounts/${RES.account_id}/ai/run/${model}`, {
        method: "POST", headers: { Authorization: `Bearer ${CF}`, "Content-Type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout(90_000) });
      const data: any = await res.json();
      if (res.ok && data.success) return data.result;
      throw new Error(`${res.status} ${JSON.stringify(data.errors ?? "").slice(0, 200)}`);
    } catch (error) { if (attempt >= 7) throw error; await Bun.sleep(1500 * (attempt + 1)); }
  }
}
const AI = { async run(model: string, input: any) {
  if (!Array.isArray(input.text)) return cf(model, input);
  const keys = input.text.map((t: string) => createHash("sha1").update(model + "\0" + t).digest());
  const out: number[][] = new Array(keys.length), missing: number[] = [];
  keys.forEach((k: Buffer, i: number) => {
    const row = cache.query("SELECT v FROM emb WHERE k = ?").get(k) as any;
    if (row) out[i] = [...new Float32Array(new Uint8Array(row.v).buffer)]; else missing.push(i);
  });
  if (missing.length) {
    const { data } = await cf(model, { text: missing.map((i) => input.text[i]) });
    cache.transaction(() => missing.forEach((i, n) => { out[i] = data[n]; cache.query("INSERT OR IGNORE INTO emb VALUES (?, ?)").run(keys[i], Buffer.from(Float32Array.from(data[n]).buffer)); }))();
  }
  return { data: out, shape: [out.length, out[0]?.length ?? 0] };
} };

const c0 = JSON.parse(readFileSync(caseFile, "utf8"));
const TOKEN = "lab-token";
const rag = (await import(join(PRODUCT, "shared/rag/src/index.ts"))).default;
const lore = (await import(join(PRODUCT, "shared/memory/src/index.ts"))).default;
const fts = d1(join(PRODUCT, "shared/rag/fts-init.sql")), hot = d1(join(PRODUCT, "shared/memory/schema.sql"));
const ragVectors = vectorize(), loreVectors = vectorize();
const ctx = { waitUntil(p: Promise<unknown>) { void Promise.resolve(p).catch(() => {}); }, passThroughOnException() {} };
const ragEnv: any = { FTS: fts.binding, R2: r2(), VECTORIZE: ragVectors, AI, RAG_AUTH_TOKEN: TOKEN };
const loreEnv: any = { DB: hot.binding, VECTORS: loreVectors, AI, ARCHIVE: r2(), EMBERVY_API_KEY: TOKEN, RAG_AUTH_TOKEN: TOKEN, TIMEZONE: "UTC",
  RAG: { fetch: (input: any, init?: any) => rag.fetch(input instanceof Request ? input : new Request(input, init), ragEnv, ctx) } };
const auth = { Authorization: `Bearer ${TOKEN}` };

// Nights. The product's own scheduled() and runMechanicalDecay(); only the clock is ours.
// Decay runs every night of the life at 01:00 UTC; the model pass runs in the last NIGHTS nights before the question.
const NIGHTS = Number(process.env.NIGHTS ?? 1);
const { runMechanicalDecay } = await import(join(PRODUCT, "shared/memory/src/daemon.ts"));
loreEnv.OPENROUTER_API_KEY = readFileSync(process.env.BENCH_ENV_FILE!, "utf8").match(/^OPENROUTER_API_KEY=(.*)$/m)![1].trim().replace(/^"|"$/g, "");
if (c0.speaker_b) loreEnv.AGENT_NAME = c0.speaker_b;
const llm = new Database(join(HERE, "daemon-cache.sqlite"));
llm.exec("PRAGMA busy_timeout=30000; PRAGMA journal_mode=WAL; CREATE TABLE IF NOT EXISTS ans (k TEXT PRIMARY KEY, v TEXT)");
const realFetch = globalThis.fetch; let nightCalls = 0, nightCost = 0;
(globalThis as any).fetch = async (input: any, init?: any) => {
  if (!String(input?.url ?? input).startsWith("https://openrouter.ai/")) return realFetch(input, init);
  const k = createHash("sha1").update(String(init?.body)).digest("hex"), row = llm.query("SELECT v FROM ans WHERE k = ?").get(k) as any;
  if (row) return new Response(row.v, { status: 200, headers: { "Content-Type": "application/json" } });
  const res = await realFetch(input, init), text = await res.text(); nightCalls++;
  if (res.ok) { nightCost += Number(JSON.parse(text).usage?.cost ?? 0); llm.query("INSERT OR IGNORE INTO ans VALUES (?, ?)").run(k, text); }
  return new Response(text, { status: res.status, headers: { "Content-Type": "application/json" } });
};
let lastNight: number | null = null, nights = 0, modelNights = 0; const nightErrors: string[] = [];
async function sleepUntil(iso: string) {
  const DAY = 86400_000, end = RealDate.parse(iso), query = RealDate.parse(c0.query_iso);
  let n = lastNight === null ? (Math.floor(end / DAY)) * DAY + 3600_000 : lastNight + DAY;
  if (lastNight === null) { lastNight = n <= end ? n : n - DAY; return; }
  for (; n <= end; n += DAY) {
    setClock(new RealDate(n).toISOString());
    const model = query - n < NIGHTS * DAY;
    if (model) {
      const log = console.log, err = console.error; console.log = () => {}; console.error = (...a: any[]) => { nightErrors.push(a.map(String).join(" ").slice(0, 200)); };
      try { await lore.scheduled({} as any, loreEnv, ctx as any); } finally { console.log = log; console.error = err; }
      modelNights++;
    } else await runMechanicalDecay(loreEnv);
    hot.settle(); lastNight = n; nights++;
  }
}

function sessionMarkdown(n: number, dateStr: string, turns: any[]): string {
  const day = dateStr.slice(0, 10);
  const lines = [`# [Session ${n}] [DATE: ${day}]`, "", `SESSION=${n} | TYPE=CHAT | DATE=${day}`, "", "---", ""];
  for (const t of turns) lines.push(`**${t.speaker}** · ${dateStr}`, "", t.text.trim(), "", "---", "");
  return lines.join("\n");
}

const c = JSON.parse(readFileSync(caseFile, "utf8"));
const entries: any[] = loreFile !== "none" && existsSync(loreFile) ? JSON.parse(readFileSync(loreFile, "utf8")).entries : [];
const t0 = RealDate.now();
let chunks = 0, wrote = 0; const refused: string[] = [], ids = new Map<number, number>();
let rpcId = 0;
async function tool(name: string, args: any): Promise<any> {
  const res = await lore.fetch(new Request("http://lab/mcp", { method: "POST", headers: { ...auth, "Content-Type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: ++rpcId, method: "tools/call", params: { name, arguments: args } }) }), loreEnv, ctx);
  return res.json();
}

// The life is driven from outside, session by session. Nothing later than the current session exists in this process's stores,
// and the clock never runs ahead: /lab/morning sleeps up to a session, /lab/evening files that session in the chronicle.
const calls: { tool: string; chars: number; at: string }[] = [];
const server = Bun.serve({ hostname: "127.0.0.1", port: 0, idleTimeout: 250, async fetch(req) {
  const url = new URL(req.url);
  try {
    if (url.pathname === "/lab/morning") {
      const { iso } = await req.json() as any; await sleepUntil(iso); setClock(iso); fts.settle(); hot.settle();
      return Response.json({ now: sqlNow(), nights, modelNights, nightCost, nightErrors });
    }
    if (url.pathname === "/lab/evening") {
      const { n, markdown } = await req.json() as any;
      const form = new FormData(); form.append("file", new File([markdown], `Session_${n}.md`, { type: "text/markdown" }));
      const up: any = await (await rag.fetch(new Request("http://lab/upload", { method: "POST", headers: auth, body: form }), ragEnv, ctx)).json();
      if (!up.success) throw new Error(`upload ${n}: ${JSON.stringify(up).slice(0, 200)}`);
      chunks += up.chunks; fts.settle(); hot.settle(); return Response.json({ chunks });
    }
    if (url.pathname === "/lab/state") {
      const row = (q: string) => (hot.db.query(q).get() as any);
      return Response.json({ nights, modelNights, nightCalls, nightCost, nightErrors, chunks, calls, timeLeaks: [...fts.leaks(), ...hot.leaks()],
        kinds: hot.db.query("SELECT kind, COUNT(*) AS n FROM events_hot GROUP BY kind").all(), resting: row("SELECT COUNT(*) AS n FROM events_hot WHERE resting_since IS NOT NULL").n,
        superseded: row("SELECT COUNT(*) AS n FROM events_hot WHERE superseded_by IS NOT NULL").n, searched: row("SELECT COUNT(*) AS n FROM events_hot WHERE last_searched_at IS NOT NULL").n,
        injected: row("SELECT COUNT(*) AS n FROM events_hot WHERE last_injected_at IS NOT NULL").n });
    }
    if (url.pathname === "/lab/lore") return Response.json(hot.db.query("SELECT id, ts, kind, content, entity_name, tags, weight, resting_since, superseded_by FROM events_hot ORDER BY id").all());
    if (url.pathname.startsWith("/rag/")) { url.pathname = url.pathname.slice(4); return await rag.fetch(new Request(url, req), ragEnv, ctx); }
    const body = req.method === "POST" ? await req.text() : undefined;
    const res = await lore.fetch(new Request(url, { method: req.method, headers: req.headers, body }), loreEnv, ctx);
    hot.settle();
    if (url.pathname === "/mcp" && body?.includes('"tools/call"')) {
      const out = await res.clone().text(); try { calls.push({ tool: JSON.parse(body).params.name, chars: out.length, at: sqlNow() }); } catch {}
    }
    return res;
  } catch (error) { return Response.json({ error: String(error).slice(0, 400) }, { status: 500 }); }
} });
console.log(JSON.stringify({ port: server.port }));
