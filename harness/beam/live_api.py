#!/usr/bin/env python3
"""Parallel API-credit runner for Fullhaus-BEAM live ingestion (e.g. 10M/3).

Does NOT touch the running fullhaus.py / run_stage2_10m.sh process.
Uses identical 1.0.18 protocol, house templates, lab_beam.ts, cuts, bridge and progress.json,
but bills the resident's Claude turns to ANTHROPIC_API_KEY_MAIN up to a hard USD cap (default $82),
leaving a clean checkpoint in houses/<tier>-<cid>/progress.json for the subscription loop to finish.
"""
import argparse, fcntl, json, os, shutil, subprocess, sys, time

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import stage1, fullhaus as F

LOCK_PATH = os.path.join(ROOT, ".anthropic-budget.lock")


def locked_budget_read():
    with open(LOCK_PATH, "a+") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        return F.load_budget()


def locked_budget_add(bucket, usd):
    with open(LOCK_PATH, "a+") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        b = F.load_budget()
        b[bucket] = round(float(b.get(bucket, 0.0)) + float(usd or 0.0), 6)
        b["total_usd"] = round(
            sum(float(b.get(k, 0.0)) for k in ("stage1_usd", "stage2_usd", "stage2_live_api_usd", "vector40_usd")),
            6,
        )
        open(F.BUDGET_PATH + ".tmp", "w").write(json.dumps(b, indent=2))
        os.replace(F.BUDGET_PATH + ".tmp", F.BUDGET_PATH)
        return b


def run_live_api(tier, chat_id, cap_usd, cut_tokens, stop_epoch=0):
    batches, days, s1_qd, _ = stage1.load_conversation(tier, chat_id)
    q_iso, q_day = F.effective_question_iso(days, s1_qd)
    hdir = F.house_dir(tier, chat_id)
    home = os.path.join(hdir, "home")
    state_dir = os.path.join(hdir, "state")
    os.makedirs(os.path.join(home, "notes"), exist_ok=True)
    os.makedirs(state_dir, exist_ok=True)

    start_day = days[0].strftime("%Y-%m-%d")
    emb_path = os.path.join(home, "EMBERVY.md")
    if not os.path.exists(emb_path):
        emb = open(os.path.join(F.HAUS_DIR, "EMBERVY.md")).read().replace("Set up: 2026-12-23.", f"Set up: {start_day}.")
        open(emb_path, "w").write(emb)
    notes_idx = os.path.join(home, "notes", "NOTES.md")
    if not os.path.exists(notes_idx):
        open(notes_idx, "w").write("")

    prog_path = os.path.join(hdir, "progress.json")
    prog = json.load(open(prog_path)) if os.path.exists(prog_path) else {
        "tier": tier, "chat_id": str(chat_id), "model": F.MODEL, "effort": F.EFFORT,
        "product": "1.0.18 (embervy-1.0.18)", "cut_tokens": cut_tokens,
        "next_batch": 0, "cut_num": 0, "frozen": False,
        "start_meter": {"billing": "anthropic_api", "at": time.strftime("%Y-%m-%dT%H:%M:%S")},
        "end_meter": None, "arc_headers": [], "batches": [],
    }
    if prog.get("frozen"):
        print(f"[live-api] {tier}/{chat_id} already frozen.", flush=True)
        return

    api_env = {**F.CLAUDE_ENV, "ANTHROPIC_API_KEY": F.anthropic_api_key()}
    lab, base, _ = F.start_lab(hdir, "live", q_iso)
    claude_proc = None
    session_ctx = 0
    prefix = f"beam{tier}_c{chat_id}"

    def close_claude():
        nonlocal claude_proc, session_ctx
        if claude_proc is not None:
            try:
                claude_proc.stdin.close()
                claude_proc.wait(timeout=60)
            except Exception:
                claude_proc.kill()
            claude_proc = None
            session_ctx = 0

    def open_claude(batch_idx, day_iso):
        nonlocal claude_proc, session_ctx
        close_claude()
        prog["cut_num"] += 1
        bridge = F.build_bridge(batches, days, batch_idx, arc_headers=prog.get("arc_headers"), cut_num=prog["cut_num"])
        sysf = os.path.join(state_dir, f"life-cut-{prog['cut_num']}.md")
        open(sysf, "w").write(F.build_system_prompt(home, F.LIVE_ADDENDUM.format(home=home), bridge))
        claude_proc = subprocess.Popen(
            F.claude_cmd(home, sysf, base, stream=True),
            cwd=home, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, env=api_env,
        )
        session_ctx = 0
        wake = ""
        if batch_idx > 0:
            wake_res = F.lab_post(base, "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "wake", "arguments": {}}})
            wake = wake_res.get("result", {}).get("content", [{}])[0].get("text", "")
        print(f"[live-api cut #{prog['cut_num']}] fresh session before batch {batch_idx + 1}/{len(batches)} (bridge={len(bridge):,}c wake={len(wake):,}c)", flush=True)
        return wake

    try:
        pending_wake = ""
        for bi in range(prog["next_batch"], len(batches)):
            bud = locked_budget_read()
            if float(bud.get("total_usd", 0.0)) >= cap_usd:
                print(f"[live-api] budget ${bud['total_usd']:.2f} >= cap ${cap_usd:.2f} — clean handoff checkpoint at batch {bi}/{len(batches)}.", flush=True)
                return
            if stop_epoch and time.time() >= stop_epoch:
                print(f"[live-api] safety handoff time reached — clean checkpoint at batch {bi}/{len(batches)} (budget ${bud['total_usd']:.2f}).", flush=True)
                return

            b = batches[bi]
            day_str = days[bi].strftime("%Y-%m-%d")
            day_iso = f"{day_str}T09:00:00Z"
            t_b0 = time.time()

            need_cut = claude_proc is None
            F.lab_post(base, "/lab/morning", {"iso": day_iso, "runModelNight": bool(need_cut and bi > 0)})
            if need_cut:
                pending_wake = open_claude(bi, day_iso)

            inlet_block = ""
            if bi > 0:
                first_u = ""
                for turn in b.get("turns", []):
                    for m in turn:
                        if m.get("role") == "user" and m.get("content"):
                            first_u = stage1.strip_index_marker(m["content"])[:2000]
                            break
                    if first_u:
                        break
                if first_u:
                    inlet_block, _ = F.run_inlet(base, os.path.join(state_dir, "inlet"), first_u, day_iso)

            stretch = F.render_batch_for_resident(bi + 1, day_str, b)
            msg = ""
            if pending_wake:
                msg += f"[wake context — current memory snapshot at session start]\n\n{pending_wake}\n\n---\n\n"
                pending_wake = ""
            if inlet_block:
                msg += f"<inlet>\n{inlet_block}\n</inlet>\n\n"
            msg += f"It is {day_str} (UTC).\n\n{stretch}\n\n---\n\nReflect on this stretch and save anything worth keeping to Lore or your notebook, then reply with a single full stop."

            claude_proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": msg}}) + "\n")
            claude_proc.stdin.flush()

            turn_events = []
            turn_cost = 0.0
            prev_session_cost = getattr(open_claude, "_sess_cost", 0.0) if not need_cut else 0.0
            for line in claude_proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("type") in ("assistant", "user"):
                    turn_events.append(ev)
                if ev.get("type") == "result":
                    if ev.get("is_error"):
                        raise RuntimeError(f"batch {bi + 1} error: {str(ev.get('result'))[:300]}")
                    # Note: in stream-json multi-turn mode, total_cost_usd is cumulative for the session!
                    cum_cost = float(ev.get("total_cost_usd") or 0.0)
                    turn_cost = max(0.0, cum_cost - prev_session_cost)
                    open_claude._sess_cost = cum_cost
                    break
            else:
                raise RuntimeError(f"claude exited unexpectedly during batch {bi + 1}")

            toks, calls = F.extract_hop_tokens(turn_events)
            tok_cost = (toks["fresh_input_tokens"] * 5.0 + toks["cache_read_tokens"] * 0.4 + toks["output_tokens"] * 20.0) / 1e6
            turn_cost = max(turn_cost, tok_cost)
            bud = locked_budget_add("stage2_live_api_usd", turn_cost)
            session_ctx = toks["peak_context_tokens"]

            parts, hdr_block = F.split_batch_enriched(prefix, bi + 1, day_str, b)
            if hdr_block:
                prog.setdefault("arc_headers", []).append(hdr_block)
            up = F.lab_post(base, "/lab/evening-parts", {"parts": [{"name": n, "markdown": md} for n, md in parts]}, timeout=900)

            rec = {
                "batch": bi + 1, "day": day_str, "cut_num": prog["cut_num"],
                "billing": "anthropic_api", "cost_usd": round(turn_cost, 6),
                "chars": len(stretch), "parts": len(parts), "added_chunks": up["addedChunks"],
                "inlet_chars": len(inlet_block), "calls": [c["tool"] for c in calls],
                **toks, "seconds": round(time.time() - t_b0, 1),
            }
            prog["batches"].append(rec)
            prog["next_batch"] = bi + 1
            open(prog_path + ".tmp", "w").write(json.dumps(prog, indent=2))
            os.replace(prog_path + ".tmp", prog_path)

            print(
                f"{time.strftime('%H:%M:%S')} [api] {tier}/{chat_id} b{bi + 1:03d}/{len(batches)} cut#{prog['cut_num']} "
                f"ctx={session_ctx:,} calls={len(calls)} chunks=+{up['addedChunks']}({up['totalChunks']}) "
                f"+${turn_cost:.2f} (tot=${bud['total_usd']:.2f}/${cap_usd:.0f}) {rec['seconds']}s",
                flush=True,
            )

            if session_ctx >= cut_tokens and bi + 1 < len(batches):
                close_claude()

        # If all 100 batches fit under cap, freeze cleanly!
        close_claude()
        F.lab_post(base, "/lab/morning", {"iso": q_iso, "runModelNight": True})
        frz = F.lab_post(base, "/lab/freeze", {})
        notes_final = os.path.join(hdir, "notes.final")
        if os.path.exists(notes_final):
            shutil.rmtree(notes_final)
        shutil.copytree(os.path.join(home, "notes"), notes_final)
        shutil.copy2(emb_path, os.path.join(hdir, "EMBERVY.final.md"))
        open(os.path.join(hdir, "bridge.final.md"), "w").write(
            F.build_bridge(batches, days, len(batches), arc_headers=prog.get("arc_headers"), cut_num=prog["cut_num"] + 1)
        )
        st = F.lab_get(base, "/lab/state")
        prog["frozen"] = True
        prog["question_iso"] = q_iso
        prog["question_day"] = q_day
        prog["end_meter"] = {"billing": "anthropic_api", "total_usd": locked_budget_read()["total_usd"], "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        prog["final_state"] = {k: st.get(k) for k in ("nights", "modelNights", "nightCost", "chunks", "ragVectors", "loreVectors", "kinds", "resting", "superseded", "timeLeaks")}
        open(prog_path + ".tmp", "w").write(json.dumps(prog, indent=2))
        os.replace(prog_path + ".tmp", prog_path)
        print(f"[live-api] {tier}/{chat_id} FROZEN completely on API! {frz}", flush=True)
    finally:
        close_claude()
        lab.terminate()
        try: lab.wait(timeout=15)
        except Exception: lab.kill()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("tier")
    ap.add_argument("chat_id")
    ap.add_argument("--cap", type=float, default=82.0)
    ap.add_argument("--cut-tokens", type=int, default=550_000)
    ap.add_argument("--max-minutes", type=int, default=80)
    a = ap.parse_args()
    stop_ep = int(time.time() + a.max_minutes * 60) if a.max_minutes > 0 else 0
    run_live_api(a.tier, a.chat_id, a.cap, a.cut_tokens, stop_ep)
