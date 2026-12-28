#!/usr/bin/env python3
"""Fullhaus LongMemEval-S (500 questions) on unmodified Embervy 1.0.18 (8b22ef6).

Exact same architecture and audit trail as Fullhaus-BEAM-10M:
  - Unmodified 1.0.18 product tree (PRODUCT_TREE): shared/rag, shared/memory,
    daemon.ts (mistralai/mistral-large-2512), inlet-worker.ts, HANDBOOK.md, EMBERVY.md, NOTES.md
  - Resident (claude-opus-5-6) lives through the user's ~48 sessions chronologically in one continuous
    conversation (8 sessions per batch), writing to Lore & notebook with real MCP + file tools
  - Sessions are uploaded after each batch in the exact stage-1 markdown format so the 609 MB
    emb-cache.sqlite (130,111 bge-m3 vectors) hits cleanly with near-zero embedding latency
  - Daily mechanical decay + 1 real mistral-large-2512 daemon night before freeze
  - Fresh answer session with wake + 40-turn bridge + unmodified product inlet + Lore & notes tools
  - Official unmodified gpt-4o-2024-08-06 judge (bench.judge) + full calls/tool_result + 3 token metrics

Usage:
  fullhaus_lme.py smoke [idx]              # single-life smoke test (default idx=70)
  fullhaus_lme.py run [--workers 4] [--stopweek 0.90] [--only 0,1,2]
  fullhaus_lme.py report
"""
import argparse, concurrent.futures, datetime, fcntl, json, os, re, shutil, statistics, subprocess, sys, time, urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
BEAM_DIR = os.path.join(os.path.dirname(ROOT), "beam")
sys.path.insert(0, ROOT)
sys.path.insert(0, BEAM_DIR)

import bench
import fullhaus

PRODUCT = os.environ["PRODUCT_TREE"]
HAUS_DIR = os.path.join(BEAM_DIR, "house")
HOUSES_DIR = os.path.join(ROOT, "houses-1018")
OUT_PATH = os.path.join(ROOT, "fullhaus-1018-opus56.jsonl")
DATA_PATH = os.path.join(ROOT, "data", "longmemeval_s_cleaned.json")

MODEL = "claude-opus-5-6"
EFFORT = "medium"
SESSIONS_PER_BATCH = 8
BRIDGE_TURNS = 40
BRIDGE_MAX_BYTES = 500_000
AUTH = {"Authorization": "Bearer lab-token", "Content-Type": "application/json"}

_DATA_CACHE = None


def load_data():
    global _DATA_CACHE
    if _DATA_CACHE is None:
        _DATA_CACHE = json.load(open(DATA_PATH))
    return _DATA_CACHE


def parse_lme_iso(date_str):
    m = re.match(r"(\d{4})/(\d{2})/(\d{2})\s*\([^)]+\)\s*(\d{2}):(\d{2})", date_str.strip())
    if not m:
        raise ValueError(f"Bad LME date: {date_str}")
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}T{m.group(4)}:{m.group(5)}:00Z", f"{m.group(1)}-{m.group(2)}-{m.group(3)}"


def session_markdown(n, date_str, turns):
    """Exact stage-1 / lab_h.ts markdown format so emb-cache.sqlite (130,111 bge-m3 vectors) hits."""
    m = re.match(r"(\d{4})/(\d{2})/(\d{2})\s*\(\w+\)\s*(\d{2}:\d{2})", date_str.strip())
    day, hm = f"{m.group(1)}-{m.group(2)}-{m.group(3)}", m.group(4)
    lines = [f"# [Session {n}] [DATE: {day}]", "", f"SESSION={n} | TYPE=CHAT | DATE={day}", "", "---", ""]
    for t in turns:
        who = "User" if t["role"] == "user" else "Assistant"
        lines.extend([f"**{who}** · {day} {hm}", "", t["content"].strip(), "", "---", ""])
    return "\n".join(lines)


def build_bridge_from_sessions(sessions, total_sessions, last_day):
    """40-turn bridge matching Brain/wake-bridge.ts (last 40 turns, 500KB UTF-8 cap)."""
    turns = []
    for s in sessions:
        _, day = parse_lme_iso(s["date"])
        for t in s["turns"]:
            who = "User" if t["role"] == "user" else "Assistant"
            turns.append((day, who, t["content"].strip()))
    selected = turns[-BRIDGE_TURNS:]
    blocks = [f"**{who}** · {day}\n\n{txt}\n\n---\n" for day, who, txt in selected]
    capsule = (
        "# Wake Capsule\n\n"
        "## CAPSULE: FACTS\n"
        f"- Continuing life after {total_sessions} prior sessions (latest day: {last_day}).\n\n"
        "## CAPSULE: TURNS\n"
    )
    while len(blocks) > 2 and len((capsule + "\n".join(blocks)).encode("utf-8")) > BRIDGE_MAX_BYTES:
        blocks.pop(0)
    return capsule + "\n".join(blocks)


def start_lab_lme(hdir, mode, query_iso):
    os.makedirs(hdir, exist_ok=True)
    err_path = os.path.join(hdir, f"lab-{mode}.err")
    proc = subprocess.Popen(
        ["bun", os.path.join(ROOT, "lab_lme.ts"), hdir, mode, query_iso],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=open(err_path, "a"),
        text=True,
        env={
            **fullhaus.BASE_ENV,
            "PRODUCT_TREE": PRODUCT,
            "AGENT_NAME": "Assistant",
            "DAEMON_LLM_MODEL": os.environ.get("DAEMON_LLM_MODEL", "mistralai/mistral-large-2512"),
        },
    )
    line = proc.stdout.readline()
    if not line:
        err = open(err_path).read()[-600:] if os.path.exists(err_path) else ""
        raise RuntimeError(f"lab_lme failed to start ({mode}): {err}")
    info = json.loads(line)
    return proc, f"http://127.0.0.1:{info['port']}", info


def run_one(idx, out_p=OUT_PATH, stopweek=0.90, keep_vectors=False):
    q = load_data()[idx]
    # Strictly chronological sessions; ONLY turns + dates enter the house (never question/gold/type/marks)
    sessions = [
        {"date": q["haystack_dates"][i], "turns": [{"role": t["role"], "content": t["content"]} for t in s], "at": i}
        for i, s in enumerate(q["haystack_sessions"])
    ]
    sessions.sort(key=lambda s: (s["date"], s["at"]))
    q_iso, q_day = parse_lme_iso(q["question_date"])
    first_iso, first_day = parse_lme_iso(sessions[0]["date"])
    last_iso, last_day = parse_lme_iso(sessions[-1]["date"])
    history_chars = sum(len(t["content"]) for s in sessions for t in s["turns"])
    history_tok_est = history_chars / 4.0

    hdir = os.path.join(HOUSES_DIR, f"idx-{idx}")
    if os.path.exists(hdir):
        shutil.rmtree(hdir)
    home = os.path.join(hdir, "home")
    state_dir = os.path.join(hdir, "state")
    os.makedirs(os.path.join(home, "notes"), exist_ok=True)
    os.makedirs(state_dir, exist_ok=True)

    # Unmodified 1.0.18 EMBERVY.md + empty NOTES.md
    emb = open(os.path.join(HAUS_DIR, "EMBERVY.md")).read().replace("Set up: 2026-12-23.", f"Set up: {first_day}.")
    open(os.path.join(home, "EMBERVY.md"), "w").write(emb)
    open(os.path.join(home, "notes", "NOTES.md"), "w").write("")

    # ---- PHASE 1: LIVE THROUGH THE LIFE (real Lore & notebook tools, continuous session) ----
    t_live0 = time.time()
    lab, base, _ = start_lab_lme(hdir, "live", first_iso)
    claude_proc = None
    last_lim = None
    total_live_calls = 0
    total_chunks = 0
    try:
        sysf = os.path.join(state_dir, "live-sys.md")
        open(sysf, "w").write(fullhaus.build_system_prompt(home, fullhaus.LIVE_ADDENDUM, ""))
        claude_proc = subprocess.Popen(
            fullhaus.claude_cmd(home, sysf, base, stream=True),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(os.path.join(hdir, "claude-live.err"), "a"),
            text=True, bufsize=1, cwd=home, env=fullhaus.CLAUDE_ENV,
        )

        # Group sessions into batches of SESSIONS_PER_BATCH
        batches = [sessions[i:i + SESSIONS_PER_BATCH] for i in range(0, len(sessions), SESSIONS_PER_BATCH)]
        sess_num = 0
        for bi, batch in enumerate(batches):
            end_iso, end_day = parse_lme_iso(batch[-1]["date"])
            fullhaus.lab_post(base, "/lab/morning", {"iso": end_iso, "runModelNight": False})

            parts_txt = []
            for s in batch:
                sess_num += 1
                _, sday = parse_lme_iso(s["date"])
                lines = [f"### Session {sess_num} ({s['date']})"]
                for t in s["turns"]:
                    who = "User" if t["role"] == "user" else "Assistant"
                    lines.append(f"**{who}:** {t['content'].strip()}")
                parts_txt.append("\n\n".join(lines))

            msg = (
                f"[Life segment {bi + 1}/{len(batches)} — through {end_day}. "
                f"Read these conversations with User and record in your Lore and notebook whatever is worth keeping. "
                f"Reply with 'ok' when done.]\n\n"
                + "\n\n---\n\n".join(parts_txt)
            )
            claude_proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": msg}}) + "\n")
            claude_proc.stdin.flush()

            evs = []
            while True:
                line = claude_proc.stdout.readline()
                if not line:
                    raise RuntimeError(f"idx={idx} claude live EOF at batch {bi + 1}")
                if not line.startswith("{"):
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                evs.append(ev)
                if ev.get("type") == "rate_limit_event":
                    uw = (ev.get("rate_limit_info") or {}).get("unifiedWindows")
                    if uw:
                        last_lim = uw
                if ev.get("type") == "result":
                    break
            res = evs[-1]
            if res.get("is_error"):
                raise RuntimeError(f"idx={idx} live batch {bi + 1} failed: {str(res)[:300]}")
            _, calls = fullhaus.extract_hop_tokens(evs)
            total_live_calls += len(calls)

            # Upload all sessions of this batch in exact stage-1 markdown format (emb-cache hit!)
            base_num = sess_num - len(batch)
            parts = []
            for offset, s in enumerate(batch, 1):
                sn = base_num + offset
                parts.append({"name": f"Session_{sn}.md", "markdown": session_markdown(sn, s["date"], s["turns"])})
            up = fullhaus.lab_post(base, "/lab/evening-parts", {"parts": parts})
            total_chunks += int(up.get("addedChunks", 0))

        # Close live claude cleanly
        try:
            claude_proc.stdin.close()
            claude_proc.wait(timeout=15)
        except Exception:
            claude_proc.kill()
        claude_proc = None

        # Advance to question_date + run 1 real mistral-large-2512 daemon night + freeze
        fullhaus.lab_post(base, "/lab/morning", {"iso": q_iso, "runModelNight": True, "forceDaemon": True})
        frz = fullhaus.lab_post(base, "/lab/freeze", {})
        st = fullhaus.lab_get(base, "/lab/state")
        shutil.copytree(os.path.join(home, "notes"), os.path.join(hdir, "notes.final"), dirs_exist_ok=True)
        shutil.copy2(os.path.join(home, "EMBERVY.md"), os.path.join(hdir, "EMBERVY.final.md"))
        bridge_txt = build_bridge_from_sessions(sessions, len(sessions), last_day)
        open(os.path.join(hdir, "bridge.final.md"), "w").write(bridge_txt)
        house_state = {
            k: st.get(k) for k in ("nights", "modelNights", "nightCost", "chunks", "ragVectors", "loreVectors", "kinds", "resting", "superseded", "timeLeaks")
        }
        house_state["live_calls"] = total_live_calls
        house_state["sessions"] = len(sessions)
        open(os.path.join(hdir, "progress.json"), "w").write(json.dumps({
            "idx": idx, "question_id": q["question_id"], "q_iso": q_iso, "q_day": q_day, "house_state": house_state,
        }, indent=2))
    finally:
        if claude_proc is not None:
            try: claude_proc.kill()
            except Exception: pass
        lab.terminate()
        try: lab.wait(timeout=15)
        except Exception: lab.kill()
    live_sec = round(time.time() - t_live0, 1)

    # ---- PHASE 2: FRESH ANSWER SESSION (wake + bridge + unmodified 1.0.18 inlet + Lore tools) ----
    t_ans0 = time.time()
    lab, base, _ = start_lab_lme(hdir, "answer", q_iso)
    qhome = f"/tmp/lme-qhome-{idx}-{os.getpid()}"
    if os.path.exists(qhome):
        shutil.rmtree(qhome)
    os.makedirs(qhome, exist_ok=True)
    shutil.copytree(os.path.join(hdir, "notes.final"), os.path.join(qhome, "notes"))
    shutil.copy2(os.path.join(hdir, "EMBERVY.final.md"), os.path.join(qhome, "EMBERVY.md"))
    qstate = os.path.join(qhome, "state")
    os.makedirs(qstate, exist_ok=True)
    try:
        fullhaus.lab_post(base, "/lab/reset-question", {"iso": q_iso})
        inlet_block, _ = fullhaus.run_inlet(base, qstate, q["question"], q_iso)
        wake_res = fullhaus.lab_post(base, "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "wake", "arguments": {}}})
        wake = wake_res.get("result", {}).get("content", [{}])[0].get("text", "")
        sysf = os.path.join(qstate, "answer-sys.md")
        open(sysf, "w").write(fullhaus.build_system_prompt(qhome, fullhaus.ANSWER_ADDENDUM.format(now=q_iso.replace("T", " ")[:16]), bridge_txt))
        user_in = (
            (f"[wake context — current memory snapshot at session start]\n\n{wake}\n\n---\n\n" if wake else "")
            + (f"<inlet>\n{inlet_block}\n</inlet>\n\n" if inlet_block else "")
            + q["question"]
        )
        p = subprocess.run(
            fullhaus.claude_cmd(qhome, sysf, base, stream=False, max_turns=40),
            input=user_in, capture_output=True, text=True, timeout=900, cwd=qhome, env=fullhaus.CLAUDE_ENV,
        )
        evs = []
        for l in p.stdout.splitlines():
            if not l.startswith("{"):
                continue
            try: ev = json.loads(l)
            except ValueError: continue
            evs.append(ev)
            if ev.get("type") == "rate_limit_event":
                uw = (ev.get("rate_limit_info") or {}).get("unifiedWindows")
                if uw: last_lim = uw
        res = next((e for e in reversed(evs) if e.get("type") == "result"), None)
        if not res or res.get("is_error"):
            raise RuntimeError(f"idx={idx} answer failed: {str(res)[:300]}")
        hyp = (res.get("result") or "").strip()
        toks, calls = fullhaus.extract_hop_tokens(evs)
        ok, label = bench.judge(q, hyp)
    finally:
        shutil.rmtree(qhome, ignore_errors=True)
        lab.terminate()
        try: lab.wait(timeout=15)
        except Exception: lab.kill()
    ans_sec = round(time.time() - t_ans0, 1)

    # Clean heavy vector/fts files while preserving hot.final.sqlite + notes.final + bridge.final.md + progress.json
    if not keep_vectors:
        for fn in ("fts.sqlite", "fts.sqlite-wal", "fts.sqlite-shm", "vectors.sqlite", "vectors.sqlite-wal", "vectors.sqlite-shm",
                   "r2.sqlite", "r2.sqlite-wal", "r2.sqlite-shm", "hot.sqlite", "hot.sqlite-wal", "hot.sqlite-shm"):
            fp = os.path.join(hdir, fn)
            if os.path.exists(fp):
                try: os.remove(fp)
                except Exception: pass
        shutil.rmtree(os.path.join(hdir, "home"), ignore_errors=True)
        shutil.rmtree(os.path.join(hdir, "state"), ignore_errors=True)

    row = {
        "idx": idx,
        "question_id": q["question_id"],
        "type": q["question_type"],
        "abstention": "_abs" in q["question_id"],
        "question_date": q["question_date"],
        "q_iso": q_iso,
        "question": q["question"],
        "gold": q["answer"],
        "hypothesis": hyp,
        "correct": bool(ok),
        "judge": label,
        "judge_model": bench.JUDGE,
        "model": MODEL,
        "effort": EFFORT,
        "product": "1.0.18 (8b22ef6 / embervy-1.0.18)",
        "context_ratio": round(toks["peak_context_tokens"] / history_tok_est, 6) if history_tok_est else 0,
        "wake_chars": len(wake),
        "inlet_chars": len(inlet_block),
        "bridge_chars": len(bridge_txt),
        "calls": calls,
        "num_calls": len(calls),
        "house_state": house_state,
        **toks,
        "live_seconds": live_sec,
        "answer_seconds": ans_sec,
    }
    fullhaus.append_jsonl(out_p, row)
    w7s = f"{last_lim['seven_day']['utilization']:.2f}" if isinstance(last_lim, dict) and "seven_day" in last_lim else "?"
    print(
        f"{time.strftime('%H:%M:%S')} [lme] idx={idx:03d} {q['question_type']:26s} ok={int(ok)} "
        f"peak={toks['peak_context_tokens']:,} calls={len(calls)} lore={house_state.get('loreVectors')} "
        f"leaks={len(house_state.get('timeLeaks') or [])} w7={w7s} live={live_sec}s ans={ans_sec}s",
        flush=True,
    )
    return row, last_lim


def print_report(path=OUT_PATH):
    if not os.path.exists(path):
        print(f"No rows at {path}")
        return
    rows_raw = [json.loads(l) for l in open(path) if l.strip()]
    seen = {}
    for r in rows_raw:
        seen.setdefault(r["idx"], r)
    rows = list(seen.values())
    ok = sum(1 for r in rows if r["correct"])
    leaks = sum(len((r.get("house_state") or {}).get("timeLeaks") or []) for r in rows)
    cost = sum(float((r.get("house_state") or {}).get("nightCost") or 0) for r in rows)
    print(f"=== Fullhaus LongMemEval-S (1.0.18, {len(rows)}/500, judge={bench.JUDGE}) ===")
    print(f"  Accuracy:   {ok}/{len(rows)} = {ok / len(rows) * 100:.2f}% | timeLeaks={leaks} | daemonCost=${cost:.2f}")
    print(f"  Tokens med: peak={statistics.median(r['peak_context_tokens'] for r in rows):,.0f} "
          f"| cum={statistics.median(r['cumulative_input_tokens'] for r in rows):,.0f} "
          f"| fresh={statistics.median(r['fresh_input_tokens'] for r in rows):,.0f} "
          f"| calls={statistics.median(r['num_calls'] for r in rows):.1f}")
    by_t = {}
    for r in rows:
        by_t.setdefault(r["type"], []).append(r)
    for t in sorted(by_t):
        rs = by_t[t]
        c = sum(1 for r in rs if r["correct"])
        print(f"    {t:28s}: {c:3d}/{len(rs):3d} = {c / len(rs) * 100:5.1f}%")
    abs_r = [r for r in rows if r["abstention"]]
    if abs_r:
        ca = sum(1 for r in abs_r if r["correct"])
        print(f"    {'abstention (subset)':28s}: {ca:3d}/{len(abs_r):3d} = {ca / len(abs_r) * 100:5.1f}%")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sm = sub.add_parser("smoke")
    sm.add_argument("idx", type=int, nargs="?", default=70)
    rn = sub.add_parser("run")
    rn.add_argument("--workers", type=int, default=4)
    rn.add_argument("--stopweek", type=float, default=0.90)
    rn.add_argument("--only", default="")
    sub.add_parser("report")
    a = ap.parse_args()

    if a.cmd == "report":
        print_report()
    elif a.cmd == "smoke":
        smoke_p = os.path.join(ROOT, "smoke-fullhaus-1018.jsonl")
        if os.path.exists(smoke_p):
            os.remove(smoke_p)
        row, _ = run_one(a.idx, out_p=smoke_p, stopweek=0.95, keep_vectors=False)
        print("SMOKE RESULT:", json.dumps({k: row[k] for k in ("idx", "question_id", "type", "correct", "judge", "peak_context_tokens", "cumulative_input_tokens", "fresh_input_tokens", "num_calls", "house_state", "live_seconds", "answer_seconds")}, indent=2))
        print("HYP:", row["hypothesis"][:400])
        print("GOLD:", str(row["gold"])[:200])
    elif a.cmd == "run":
        done = set()
        if os.path.exists(OUT_PATH):
            for l in open(OUT_PATH):
                if l.strip():
                    done.add(json.loads(l)["idx"])
        indices = [int(x) for x in a.only.split(",") if x.strip()] if a.only else list(range(500))
        todo = [i for i in indices if i not in done]
        print(f"=== START Fullhaus LongMemEval-S: {len(todo)} remaining (done={len(done)}), workers={a.workers}, stopweek={a.stopweek} ===", flush=True)
        stop_flag = [False]

        def worker_fn(idx):
            if stop_flag[0]:
                return "skipped"
            for attempt in range(3):
                try:
                    _, lim = run_one(idx, out_p=OUT_PATH, stopweek=a.stopweek)
                    if isinstance(lim, dict) and "seven_day" in lim and float(lim["seven_day"].get("utilization", 0)) >= a.stopweek:
                        print(f"[limit] seven_day >= {a.stopweek} — halting new lives cleanly.", flush=True)
                        stop_flag[0] = True
                    return "ok"
                except Exception as e:
                    print(f"[err] idx={idx} attempt={attempt + 1}: {str(e)[:240]}", flush=True)
                    if attempt < 2:
                        time.sleep(15 * (attempt + 1))
            return "failed"

        # Check meter before starting
        _, _, u7 = fullhaus.meter()
        print(f"[meter] start w7={u7:.2f}", flush=True)
        if u7 >= a.stopweek:
            print("[limit] already at weekly cap.", flush=True)
            sys.exit(75)

        with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
            futs = [ex.submit(worker_fn, idx) for idx in todo]
            for fut in concurrent.futures.as_completed(futs):
                _ = fut.result()
        print_report()
        if stop_flag[0]:
            sys.exit(75)


if __name__ == "__main__":
    main()
