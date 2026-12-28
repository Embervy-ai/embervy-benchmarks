/**
 * Persistent 1.0.18 laboratory for Fullhaus-BEAM (Stage 2).
 *
 * Uses the exact frozen 1.0.18 product workers from PRODUCT_TREE (unchanged) with disk-backed
 * SQLite (FTS5, Lore D1, R2, Vectorize) and real Cloudflare Workers AI embeddings cached on disk.
 *
 * Modes:
 *   bun lab_beam.ts <house_dir> live   <query_iso>
 *   bun lab_beam.ts <house_dir> answer <query_iso>
 *
 * Prints {"port": <port>, "mode": "...", ...} once ready on 127.0.0.1.
 */
import { Database } from "bun:sqlite";
import { createHash } from "node:crypto";
import { copyFileSync, existsSync, mkdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const HERE = import.meta.dir;
const CACHE_DIR = import.meta.dir;
const PRODUCT = process.env.PRODUCT_TREE!;
const [houseDir, mode = "live", queryIso = "2026-01-01T00:00:00Z"] = process.argv.slice(2);
if (!houseDir || !["live", "answer"].includes(mode)) {
  console.error("Usage: bun lab_beam.ts <house_dir> <live|answer> <query_iso>");
  process.exit(2);
}
mkdirSync(houseDir, { recursive: true });

const RES = JSON.parse(readFileSync(process.env.BENCH_RESOURCES!, "utf8"));
const ENV_TXT = readFileSync(process.env.BENCH_ENV_FILE!, "utf8"); // KEY=value lines
const CF = ENV_TXT.match(/^CLOUDFLARE_API_TOKEN=(.*)$/m)![1].trim().replace(/^"|"$/g, "");
const OPENROUTER = ENV_TXT.match(/^OPENROUTER_API_KEY=(.*)$/m)![1].trim().replace(/^"|"$/g, "");
const AGENT_NAME = process.env.AGENT_NAME ?? "Assistant";

// ---- The clock of this life (never today's wall clock)
const RealDate = Date;
let clock = RealDate.now();
const setClock = (iso: string) => {
  const ms = RealDate.parse(iso);
  if (!Number.isFinite(ms)) throw new Error(`Invalid ISO clock: ${iso}`);
  clock = ms;
};
const sqlNow = () => new RealDate(clock).toISOString().slice(0, 19).replace("T", " ");
class LabDate extends RealDate {
  constructor(...args: any[]) { args.length ? super(...(args as [any])) : super(clock); }
  static now() { return clock; }
}
(globalThis as any).Date = LabDate;

// ---- Persistent / ephemeral D1 wrapper
function openD1(dbPath: string, schemaPath: string, readonly = false) {
  const fresh = dbPath === ":memory:" || !existsSync(dbPath);
  const db = readonly ? new Database(dbPath, { readonly: true }) : new Database(dbPath);
  if (!readonly) {
    db.exec("PRAGMA busy_timeout=30000; PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;");
    if (fresh) db.exec(readFileSync(schemaPath, "utf8"));
  }
  const real = (d: number) => new RealDate(RealDate.now() + d * 86400_000).toISOString().slice(0, 19).replace("T", " ");
  const settle = () => {
    if (readonly) return;
    const from = real(-1), to = real(1);
    for (const { name } of db.query("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE '%VIRTUAL%' AND name NOT LIKE 'sqlite_%'").all() as any[]) {
      if (/_(data|idx|content|docsize|config)$/.test(name)) continue;
      for (const col of db.query(`PRAGMA table_info(${name})`).all() as any[]) {
        if (/TEXT/i.test(col.type)) {
          db.query(`UPDATE ${name} SET ${col.name} = ? WHERE length(${col.name}) = 19 AND ${col.name} BETWEEN ? AND ?`).run(sqlNow(), from, to);
        }
      }
    }
  };
  const leaks = () => {
    const days = [real(-1), real(0), real(1)].map((d) => d.slice(0, 10)), out: string[] = [];
    for (const { name } of db.query("SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE '%VIRTUAL%' AND name NOT LIKE 'sqlite_%'").all() as any[]) {
      if (/_(data|idx|content|docsize|config)$/.test(name)) continue;
      for (const col of db.query(`PRAGMA table_info(${name})`).all() as any[]) {
        for (const d of days) {
          const n = (db.query(`SELECT COUNT(*) AS n FROM ${name} WHERE CAST(${col.name} AS TEXT) LIKE ?`).get(`%${d}%`) as any).n;
          if (n) out.push(`${name}.${col.name} ${d} x${n}`);
        }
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
  return {
    db, settle, leaks,
    checkpoint() { if (!readonly) db.exec("PRAGMA wal_checkpoint(TRUNCATE);"); },
    close() { db.close(); },
    binding: {
      prepare,
      async batch(stmts: any[]) { return db.transaction(() => stmts.map((s) => s.sync()))(); },
      async exec(sql: string) { db.exec(sql.replaceAll("'now'", `'${sqlNow()}'`)); return { count: 1, duration: 0 }; },
    },
  };
}

// ---- Disk-backed R2 (SQLite kv)
function openR2(db: Database, table: string, readonly = false) {
  if (!readonly) db.exec(`CREATE TABLE IF NOT EXISTS ${table} (k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID`);
  const getQ = db.query(`SELECT v FROM ${table} WHERE k = ?`);
  const putQ = readonly ? null : db.query(`INSERT OR REPLACE INTO ${table} (k, v) VALUES (?, ?)`);
  const delQ = readonly ? null : db.query(`DELETE FROM ${table} WHERE k = ?`);
  const listQ = db.query(`SELECT k, length(v) AS sz FROM ${table} WHERE k LIKE ? ORDER BY k`);
  return {
    async put(k: string, v: any) {
      if (readonly || !putQ) return {};
      const txt = typeof v === "string" ? v : await new Response(v).text();
      putQ.run(k, txt);
      return {};
    },
    async get(k: string, opts?: any) {
      const row = getQ.get(k) as any;
      if (!row) return null;
      const v: string = row.v;
      const s = opts?.range ? Buffer.from(v).subarray(opts.range.offset, opts.range.offset + opts.range.length).toString() : v;
      return {
        key: k,
        size: Buffer.byteLength(v),
        text: async () => s,
        json: async () => JSON.parse(s),
        arrayBuffer: async () => new TextEncoder().encode(s).buffer,
        body: s,
      };
    },
    async head(k: string) {
      const row = getQ.get(k) as any;
      return row ? { key: k, size: Buffer.byteLength(row.v) } : null;
    },
    async delete(k: string | string[]) {
      if (readonly || !delQ) return;
      for (const x of Array.isArray(k) ? k : [k]) delQ.run(x);
    },
    async list(o?: { prefix?: string; cursor?: string; limit?: number }) {
      const p = o?.prefix ?? "";
      const rows = listQ.all(p + "%") as { k: string; sz: number }[];
      const from = o?.cursor ? Number(o.cursor) : 0;
      const to = Math.min(rows.length, from + (o?.limit ?? 1000));
      return {
        objects: rows.slice(from, to).map((r) => ({ key: r.k, size: r.sz, uploaded: new RealDate(clock) })),
        truncated: to < rows.length,
        cursor: to < rows.length ? String(to) : undefined,
      };
    },
  };
}

// ---- Disk-backed + in-memory Vectorize (exact cosine over real bge-m3 unit vectors)
type VecEntry = { values: Float32Array; metadata: Record<string, any> };
function normVec(v: number[]): Float32Array {
  const a = Float32Array.from(v);
  let s = 0;
  for (let i = 0; i < a.length; i++) s += a[i]! * a[i]!;
  const d = Math.sqrt(s) || 1;
  for (let i = 0; i < a.length; i++) a[i]! /= d;
  return a;
}
function openVectorize(db: Database | null, table: string, initial?: Map<string, VecEntry>, readonly = false) {
  const m = new Map<string, VecEntry>();
  if (initial) {
    for (const [k, v] of initial) m.set(k, { values: v.values, metadata: { ...v.metadata } });
  } else if (db) {
    if (!readonly) db.exec(`CREATE TABLE IF NOT EXISTS ${table} (id TEXT PRIMARY KEY, v BLOB, meta TEXT) WITHOUT ROWID`);
    const hasTable = (db.query("SELECT name FROM sqlite_master WHERE type='table' AND name=?").get(table) as any);
    if (hasTable) {
      for (const r of db.query(`SELECT id, v, meta FROM ${table}`).all() as any[]) {
        const buf = new Uint8Array(r.v);
        const copy = new Float32Array(buf.byteLength / 4);
        copy.set(new Float32Array(buf.buffer, buf.byteOffset, buf.byteLength / 4));
        m.set(r.id, { values: copy, metadata: JSON.parse(r.meta || "{}") });
      }
    }
  }
  const writeDb = readonly ? null : db;
  const putQ = writeDb ? writeDb.query(`INSERT OR REPLACE INTO ${table} (id, v, meta) VALUES (?, ?, ?)`) : null;
  const delQ = writeDb ? writeDb.query(`DELETE FROM ${table} WHERE id = ?`) : null;
  return {
    map: m,
    size: () => m.size,
    clone: () => openVectorize(null, table, m),
    async upsert(rows: { id: string; values: number[]; metadata?: Record<string, any> }[]) {
      const prepared = rows.map((r) => ({ id: r.id, vec: normVec(r.values), meta: r.metadata ?? {} }));
      for (const r of prepared) m.set(r.id, { values: r.vec, metadata: r.meta });
      if (writeDb && putQ) {
        writeDb.transaction(() => {
          for (const r of prepared) putQ.run(r.id, Buffer.from(r.vec.buffer, r.vec.byteOffset, r.vec.byteLength), JSON.stringify(r.meta));
        })();
      }
      return { mutationId: "lab" };
    },
    async insert(rows: { id: string; values: number[]; metadata?: Record<string, any> }[]) { return this.upsert(rows); },
    async getByIds(ids: string[]) {
      return ids.flatMap((id) => {
        const r = m.get(id);
        return r ? [{ id, values: [...r.values], metadata: r.metadata }] : [];
      });
    },
    async deleteByIds(ids: string[]) {
      for (const id of ids) m.delete(id);
      if (writeDb && delQ) writeDb.transaction(() => { for (const id of ids) delQ.run(id); })();
      return { mutationId: "lab" };
    },
    async query(vec: number[], o: { topK?: number; filter?: Record<string, any> } = {}) {
      const q = normVec(vec);
      const f = o.filter ?? {};
      const fEntries = Object.entries(f);
      const topK = o.topK ?? 10;
      const hits: { id: string; score: number; metadata: Record<string, any> }[] = [];
      for (const [id, r] of m) {
        if (fEntries.length) {
          let ok = true;
          for (const [k, v] of fEntries) if (r.metadata[k] !== v) { ok = false; break; }
          if (!ok) continue;
        }
        let dot = 0;
        const rv = r.values;
        for (let i = 0; i < q.length; i++) dot += q[i]! * rv[i]!;
        hits.push({ id, score: dot, metadata: r.metadata });
      }
      hits.sort((a, b) => b.score - a.score);
      return { matches: hits.slice(0, topK) };
    },
  };
}

// ---- Shared embedding & daemon caches across BEAM runs
const embCache = new Database(join(CACHE_DIR, "emb-cache.sqlite"));
embCache.exec("PRAGMA busy_timeout=30000; PRAGMA journal_mode=WAL; CREATE TABLE IF NOT EXISTS emb (k BLOB PRIMARY KEY, v BLOB) WITHOUT ROWID");
const embGet = embCache.query("SELECT v FROM emb WHERE k = ?");
const embPut = embCache.query("INSERT OR IGNORE INTO emb VALUES (?, ?)");

async function cf(model: string, body: unknown): Promise<any> {
  for (let attempt = 0; ; attempt++) {
    try {
      const res = await fetch(`https://api.cloudflare.com/client/v4/accounts/${RES.account_id}/ai/run/${model}`, {
        method: "POST",
        headers: { Authorization: `Bearer ${CF}`, "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(90_000),
      });
      const data: any = await res.json();
      if (res.ok && data.success) return data.result;
      throw new Error(`${res.status} ${JSON.stringify(data.errors ?? "").slice(0, 200)}`);
    } catch (error) {
      if (attempt >= 7) throw error;
      await Bun.sleep(1500 * (attempt + 1));
    }
  }
}

const AI = {
  async run(model: string, input: any) {
    if (!Array.isArray(input.text)) return cf(model, input);
    const keys = input.text.map((t: string) => createHash("sha1").update(model + "\0" + t).digest());
    const out: number[][] = new Array(keys.length);
    const missing: number[] = [];
    keys.forEach((k: Buffer, i: number) => {
      const row = embGet.get(k) as any;
      if (row) {
        const u = new Uint8Array(row.v);
        out[i] = [...new Float32Array(u.buffer, u.byteOffset, u.byteLength / 4)];
      } else {
        missing.push(i);
      }
    });
    if (missing.length) {
      // Chunk missing into groups of 100 to respect Workers AI limits
      for (let off = 0; off < missing.length; off += 100) {
        const slice = missing.slice(off, off + 100);
        const { data } = await cf(model, { text: slice.map((i) => input.text[i]) });
        embCache.transaction(() => {
          slice.forEach((i, n) => {
            out[i] = data[n];
            const f32 = Float32Array.from(data[n]);
            embPut.run(keys[i], Buffer.from(f32.buffer, f32.byteOffset, f32.byteLength));
          });
        })();
      }
    }
    return { data: out, shape: [out.length, out[0]?.length ?? 0] };
  },
};

// ---- Load frozen 1.0.18 workers
const TOKEN = "lab-token";
const auth = { Authorization: `Bearer ${TOKEN}` };
const rag = (await import(join(PRODUCT, "shared/rag/src/index.ts"))).default;
const lore = (await import(join(PRODUCT, "shared/memory/src/index.ts"))).default;
const { runMechanicalDecay } = await import(join(PRODUCT, "shared/memory/src/daemon.ts"));

const ftsSchema = join(PRODUCT, "shared/rag/fts-init.sql");
const hotSchema = join(PRODUCT, "shared/memory/schema.sql");
const isAnswer = mode === "answer";

const fts = openD1(join(houseDir, "fts.sqlite"), ftsSchema, isAnswer);
const r2Db = new Database(join(houseDir, "r2.sqlite"), isAnswer ? { readonly: true } : undefined);
if (!isAnswer) r2Db.exec("PRAGMA busy_timeout=30000; PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;");
const ragR2 = openR2(r2Db, "rag_r2", isAnswer);
const loreR2 = openR2(r2Db, "lore_r2", isAnswer);

const vecDb = new Database(join(houseDir, "vectors.sqlite"), isAnswer ? { readonly: true } : undefined);
if (!isAnswer) vecDb.exec("PRAGMA busy_timeout=30000; PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;");
const ragVectors = openVectorize(vecDb, "rag_vec", undefined, isAnswer);
const loreBaseVec = openVectorize(vecDb, "lore_vec", undefined, isAnswer);
if (isAnswer) vecDb.close(); // ragVectors & loreBaseVec are now fully loaded in RAM

let hot = isAnswer
  ? openD1(":memory:", hotSchema, false)
  : openD1(join(houseDir, "hot.sqlite"), hotSchema, false);
let loreVectors = isAnswer ? loreBaseVec.clone() : loreBaseVec;
let tmpHotPath: string | null = null;

function resetQuestionHot(iso: string) {
  if (!isAnswer) throw new Error("reset-question only allowed in answer mode");
  try { hot.close(); } catch {}
  if (tmpHotPath && existsSync(tmpHotPath)) {
    for (const suf of ["", "-wal", "-shm"]) {
      if (existsSync(tmpHotPath + suf)) try { unlinkSync(tmpHotPath + suf); } catch {}
    }
  }
  const src = existsSync(join(houseDir, "hot.final.sqlite")) ? join(houseDir, "hot.final.sqlite") : join(houseDir, "hot.sqlite");
  tmpHotPath = `/tmp/beam-hot-q-${process.pid}-${RealDate.now()}.sqlite`;
  copyFileSync(src, tmpHotPath);
  hot = openD1(tmpHotPath, hotSchema, false);
  loreVectors = loreBaseVec.clone();
  loreEnv.DB = hot.binding;
  loreEnv.VECTORS = loreVectors;
  setClock(iso);
  calls = [];
}

const ctx = {
  waitUntil(p: Promise<unknown>) { void Promise.resolve(p).catch(() => {}); },
  passThroughOnException() {},
};
const ragEnv: any = { FTS: fts.binding, R2: ragR2, VECTORIZE: ragVectors, AI, RAG_AUTH_TOKEN: TOKEN };
const loreEnv: any = {
  DB: hot.binding,
  VECTORS: loreVectors,
  AI,
  ARCHIVE: loreR2,
  EMBERVY_API_KEY: TOKEN,
  RAG_AUTH_TOKEN: TOKEN,
  TIMEZONE: "UTC",
  OPENROUTER_API_KEY: OPENROUTER,
  AGENT_NAME,
  ...(process.env.DAEMON_LLM_MODEL ? { DAEMON_LLM_MODEL: process.env.DAEMON_LLM_MODEL } : {}),
  RAG: { fetch: (input: any, init?: any) => rag.fetch(input instanceof Request ? input : new Request(input, init), ragEnv, ctx) },
};

// ---- OpenRouter daemon cache
const llmCache = new Database(join(CACHE_DIR, "daemon-cache.sqlite"));
llmCache.exec("PRAGMA busy_timeout=30000; PRAGMA journal_mode=WAL; CREATE TABLE IF NOT EXISTS ans (k TEXT PRIMARY KEY, v TEXT)");
const realFetch = globalThis.fetch;

// ---- Persistent lab meta
const metaPath = join(houseDir, "lab-meta.json");
const meta = existsSync(metaPath)
  ? JSON.parse(readFileSync(metaPath, "utf8"))
  : { clock: null as number | null, lastNight: null as number | null, nights: 0, modelNights: 0, nightCalls: 0, nightCost: 0, nightErrors: [] as string[], chunks: 0 };
if (meta.clock) clock = meta.clock;
function saveMeta() {
  if (isAnswer) return;
  meta.clock = clock;
  const tmp = metaPath + ".tmp";
  writeFileSync(tmp, JSON.stringify(meta, null, 2));
  renameSync(tmp, metaPath);
}

(globalThis as any).fetch = async (input: any, init?: any) => {
  if (!String(input?.url ?? input).startsWith("https://openrouter.ai/")) return realFetch(input, init);
  const k = createHash("sha1").update(String(init?.body)).digest("hex");
  const row = llmCache.query("SELECT v FROM ans WHERE k = ?").get(k) as any;
  if (row) return new Response(row.v, { status: 200, headers: { "Content-Type": "application/json" } });
  const res = await realFetch(input, init);
  const text = await res.text();
  meta.nightCalls++;
  if (res.ok) {
    try { meta.nightCost += Number(JSON.parse(text).usage?.cost ?? 0); } catch {}
    llmCache.query("INSERT OR IGNORE INTO ans VALUES (?, ?)").run(k, text);
  }
  return new Response(text, { status: res.status, headers: { "Content-Type": "application/json" } });
};

async function runModelNightAt(ms: number) {
  setClock(new RealDate(ms).toISOString());
  const log = console.log, err = console.error;
  console.log = () => {};
  console.error = (...a: any[]) => { meta.nightErrors.push(a.map(String).join(" ").slice(0, 200)); };
  try {
    await lore.scheduled({} as any, loreEnv, ctx as any);
  } finally {
    console.log = log;
    console.error = err;
  }
  meta.modelNights++;
  hot.settle();
}

async function sleepUntil(iso: string, runModelNight = false) {
  const DAY = 86400_000;
  const end = RealDate.parse(iso);
  if (meta.lastNight === null) {
    const first = Math.floor(end / DAY) * DAY + 3600_000;
    meta.lastNight = first <= end ? first : first - DAY;
    return;
  }
  const dueNights: number[] = [];
  for (let n = meta.lastNight + DAY; n <= end; n += DAY) dueNights.push(n);
  for (let i = 0; i < dueNights.length; i++) {
    const n = dueNights[i]!;
    const isLast = i === dueNights.length - 1;
    setClock(new RealDate(n).toISOString());
    if (runModelNight && isLast) {
      await runModelNightAt(n);
    } else {
      await runMechanicalDecay(loreEnv);
      hot.settle();
    }
    meta.lastNight = n;
    meta.nights++;
  }
  // If runModelNight was explicitly requested on the same day (no new day crossed), still run one pass.
  if (runModelNight && dueNights.length === 0) {
    await runModelNightAt(end);
  }
}

let calls: { tool: string; chars: number; at: string }[] = [];

const server = Bun.serve({
  hostname: "127.0.0.1",
  port: 0,
  idleTimeout: 255,
  async fetch(req) {
    const url = new URL(req.url);
    try {
      if (url.pathname === "/lab/morning") {
        const { iso, runModelNight, forceDaemon } = await req.json() as any;
        const beforeModel = meta.modelNights;
        await sleepUntil(iso, Boolean(runModelNight));
        setClock(iso);
        if (forceDaemon && meta.modelNights === beforeModel) {
          const log = console.log, err = console.error;
          console.log = () => {};
          console.error = (...a: any[]) => { meta.nightErrors.push(a.map(String).join(" ").slice(0, 200)); };
          try { await lore.scheduled({} as any, loreEnv, ctx as any); }
          finally { console.log = log; console.error = err; }
          meta.modelNights++;
        }
        hot.settle();
        saveMeta();
        return Response.json({ now: sqlNow(), nights: meta.nights, modelNights: meta.modelNights, nightCost: meta.nightCost, nightErrors: meta.nightErrors.slice(-5) });
      }
      if (url.pathname === "/lab/evening-parts") {
        if (isAnswer) return Response.json({ error: "readonly in answer mode" }, { status: 400 });
        const { parts } = await req.json() as { parts: { name: string; markdown: string }[] };
        let added = 0;
        for (const p of parts) {
          const form = new FormData();
          form.append("file", new File([p.markdown], p.name, { type: "text/markdown" }));
          const up: any = await (await rag.fetch(new Request("http://lab/upload", { method: "POST", headers: auth, body: form }), ragEnv, ctx)).json();
          if (!up.success) throw new Error(`upload ${p.name}: ${JSON.stringify(up).slice(0, 200)}`);
          added += Number(up.chunks ?? 0);
        }
        meta.chunks += added;
        fts.settle();
        hot.settle();
        saveMeta();
        return Response.json({ addedChunks: added, totalChunks: meta.chunks, ragVectors: ragVectors.size() });
      }
      if (url.pathname === "/lab/freeze") {
        if (isAnswer) return Response.json({ ok: true });
        fts.checkpoint();
        hot.checkpoint();
        r2Db.exec("PRAGMA wal_checkpoint(TRUNCATE);");
        vecDb.exec("PRAGMA wal_checkpoint(TRUNCATE);");
        copyFileSync(join(houseDir, "hot.sqlite"), join(houseDir, "hot.final.sqlite"));
        saveMeta();
        return Response.json({ ok: true, ragVectors: ragVectors.size(), loreVectors: loreVectors.size(), chunks: meta.chunks });
      }
      if (url.pathname === "/lab/reset-question") {
        const { iso } = await req.json() as any;
        resetQuestionHot(iso ?? queryIso);
        const loreEvents = (hot.db.query("SELECT COUNT(*) AS n FROM events_hot").get() as any).n;
        return Response.json({ ok: true, now: sqlNow(), loreEvents, loreVectors: loreVectors.size(), ragVectors: ragVectors.size() });
      }
      if (url.pathname === "/lab/vector-search") {
        // Pure bge-m3 cosine search (no BM25, no reranker, no Lore) for the plain vector baseline (top 40).
        const { query, topK = 40 } = await req.json() as any;
        const emb = await AI.run("@cf/baai/bge-m3", { text: [query] });
        const res = await ragVectors.query(emb.data[0], { topK });
        const chunkQ = fts.db.query("SELECT filename, chunk_id, content FROM chunks WHERE chunk_id = ?");
        const dateQ = fts.db.query("SELECT date FROM files WHERE filename = ?");
        const hits = res.matches.map((m: any) => {
          const row = chunkQ.get(m.id) as any;
          const fn = row?.filename ?? m.metadata?.filename ?? "";
          const frow = fn ? (dateQ.get(fn) as any) : null;
          return {
            id: m.id,
            score: m.score,
            filename: fn,
            chunkIndex: Number(m.metadata?.chunkIndex ?? 0),
            totalChunks: Number(m.metadata?.totalChunks ?? 1),
            date: frow?.date ?? "",
            content: row?.content ?? "",
          };
        });
        return Response.json({ hits });
      }
      if (url.pathname === "/lab/state") {
        const row = (q: string) => (hot.db.query(q).get() as any);
        return Response.json({
          mode, now: sqlNow(),
          nights: meta.nights, modelNights: meta.modelNights, nightCalls: meta.nightCalls, nightCost: meta.nightCost, nightErrors: meta.nightErrors,
          chunks: meta.chunks, ragVectors: ragVectors.size(), loreVectors: loreVectors.size(), calls,
          timeLeaks: [...hot.leaks()],
          kinds: hot.db.query("SELECT kind, COUNT(*) AS n FROM events_hot GROUP BY kind").all(),
          resting: row("SELECT COUNT(*) AS n FROM events_hot WHERE resting_since IS NOT NULL").n,
          superseded: row("SELECT COUNT(*) AS n FROM events_hot WHERE superseded_by IS NOT NULL").n,
          searched: row("SELECT COUNT(*) AS n FROM events_hot WHERE last_searched_at IS NOT NULL").n,
          injected: row("SELECT COUNT(*) AS n FROM events_hot WHERE last_injected_at IS NOT NULL").n,
        });
      }
      if (url.pathname === "/lab/lore") {
        return Response.json(hot.db.query("SELECT id, ts, kind, content, entity_name, tags, weight, resting_since, superseded_by FROM events_hot ORDER BY id").all());
      }
      if (url.pathname.startsWith("/rag/")) {
        url.pathname = url.pathname.slice(4);
        return await rag.fetch(new Request(url, req), ragEnv, ctx);
      }
      const body = req.method === "POST" ? await req.text() : undefined;
      const res = await lore.fetch(new Request(url, { method: req.method, headers: req.headers, body }), loreEnv, ctx);
      hot.settle();
      if (url.pathname === "/mcp" && body?.includes('"tools/call"')) {
        const out = await res.clone().text();
        try { calls.push({ tool: JSON.parse(body).params.name, chars: out.length, at: sqlNow() }); } catch {}
      }
      return res;
    } catch (error) {
      return Response.json({ error: String(error).slice(0, 500) }, { status: 500 });
    }
  },
});

process.on("SIGTERM", () => {
  if (tmpHotPath) {
    for (const suf of ["", "-wal", "-shm"]) if (existsSync(tmpHotPath + suf)) try { unlinkSync(tmpHotPath + suf); } catch {}
  }
  process.exit(0);
});

console.log(JSON.stringify({ port: server.port, mode, ragVectors: ragVectors.size(), loreVectors: loreVectors.size(), chunks: meta.chunks }));
