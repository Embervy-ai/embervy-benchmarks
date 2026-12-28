#!/usr/bin/env python3
"""3-Arm BEAM-10M Prompt Ablation on the exact 10 frozen Embervy 1.0.18 houses.

Arm A (already complete in stage2-10M.jsonl):
  Unmodified Embervy 1.0.18 blind prompt.
Arm B (stage2-10M-armB.jsonl):
  Unmodified exabase_prompts.answer_prompt category guidance with meta={} (NO dataset annotations).
Arm C (stage2-10M-armC.jsonl):
  Unmodified exabase_prompts.answer_prompt category guidance with pastdotdev/benchmarks dataset.annotations().

Everything else is held strictly identical to Arm A:
  - Same 10 frozen 1.0.18 houses (houses/10M-1..10), zero re-ingestion
  - Same per-question isolation (reset-question on hot.final.sqlite + fresh copy of notes.final & EMBERVY.final.md)
  - Same unmodified product inlet (run on raw q["question"] only — never given guidance/annotations)
  - Same model (claude-opus-5-6), same tools, same max-turns=40, same end-of-conversation clock
  - Same third-party judge (gemini-3-flash-preview, no int(0.5) bug)

Usage:
  ablation_bc.py verify
  ablation_bc.py run <armB|armC> [--chats 1..10] [--workers 4] [--stopweek 0.90]
  ablation_bc.py report
"""
import argparse, concurrent.futures, hashlib, json, os, shutil, statistics, subprocess, sys, time

ROOT = os.path.dirname(os.path.abspath(__file__))
REF_DIR = os.path.join(ROOT, "ref-pastdev")
sys.path.insert(0, ROOT)
sys.path.insert(0, REF_DIR)

import stage1
import fullhaus
import exabase_prompts
import dataset as past_dataset

PASTDEV_SHA = open(os.path.join(REF_DIR, "SHA")).read().strip()
EXABASE_PY_SHA256 = hashlib.sha256(open(os.path.join(REF_DIR, "exabase_prompts.py"), "rb").read()).hexdigest()


def out_path(arm, tier="10M"):
    assert arm in ("armB", "armC")
    return os.path.join(ROOT, f"stage2-{tier}-{arm}.jsonl")


def load_raw_items(tier, chat_id):
    """Map question_id -> raw item dict from probing_questions.json (same order as stage1.load_conversation)."""
    pq_path = os.path.join(ROOT, "data", "chats", tier, str(chat_id), "probing_questions", "probing_questions.json")
    raw = json.load(open(pq_path))
    by_qid = {}
    for ab, qs in raw.items():
        for i, item in enumerate(qs):
            qid = f"{tier}/{chat_id}/{ab}/{i}"
            by_qid[qid] = item
    return by_qid


def extract_category_guidance(question_text, ability, arm, raw_item):
    """Call unmodified exabase_prompts.answer_prompt and extract ONLY the category_guidance section."""
    if arm == "armB":
        meta = {}
    elif arm == "armC":
        meta = past_dataset.annotations(ability, raw_item)
    else:
        raise ValueError(f"Unknown arm: {arm}")
    full = exabase_prompts.answer_prompt(question_text, "", ability, meta)
    marker_start = "Answer the question using ONLY information found in the retrieved context below.\n\n"
    marker_end = "\n\nQuestion:"
    assert marker_start in full and marker_end in full, f"Unexpected exabase_prompts template for {ability}"
    guidance = full.split(marker_start, 1)[1].split(marker_end, 1)[0].strip()
    return guidance, meta


def verify_all(tier="10M"):
    total = 0
    ann_counts = {}
    for cid in range(1, 11):
        _, _, _, questions = stage1.load_conversation(tier, cid)
        raw_map = load_raw_items(tier, cid)
        hdir = fullhaus.house_dir(tier, cid)
        prog = json.load(open(os.path.join(hdir, "progress.json")))
        assert prog.get("frozen"), f"{tier}/{cid} not frozen!"
        for q in questions:
            qid = q["question_id"]
            assert qid in raw_map, f"Missing raw item for {qid}"
            raw_item = raw_map[qid]
            assert raw_item["question"] == q["question"], f"Question mismatch on {qid}"
            gB, mB = extract_category_guidance(q["question"], q["ability"], "armB", raw_item)
            gC, mC = extract_category_guidance(q["question"], q["ability"], "armC", raw_item)
            assert mB == {}
            assert len(gB) > 40 and len(gC) >= len(gB)
            has_diff = (gC != gB)
            ann_counts.setdefault(q["ability"], [0, 0])
            ann_counts[q["ability"]][0] += 1
            if has_diff:
                ann_counts[q["ability"]][1] += 1
            total += 1
    print(f"VERIFIED OK: {total} questions across 10 frozen houses | pastdev_sha={PASTDEV_SHA[:12]} | exabase_py_sha256={EXABASE_PY_SHA256[:12]}")
    for ab in sorted(ann_counts):
        n, diff = ann_counts[ab]
        print(f"  {ab:28s}: {diff:2d}/{n:2d} questions receive extra dataset annotations in Arm C vs Arm B")


def run_chat(arm, chat_id, tier="10M", stopweek=0.90):
    batches, days, s1_qd, questions = stage1.load_conversation(tier, chat_id)
    raw_map = load_raw_items(tier, chat_id)
    hdir = fullhaus.house_dir(tier, chat_id)
    _house_lock = fullhaus.acquire_house_lock(hdir, tier, chat_id)
    prog = json.load(open(os.path.join(hdir, "progress.json")))
    if not prog.get("frozen"):
        raise RuntimeError(f"{tier}/{chat_id} is not frozen.")
    q_iso = prog["question_iso"]
    q_day = prog["question_day"]
    history_chars = sum(len(stage1.strip_index_marker(m.get("content", ""))) for b in batches for t in b.get("turns", []) for m in t)
    history_tok_est = history_chars / 4.0
    bridge_txt = open(os.path.join(hdir, "bridge.final.md")).read()

    out_p = out_path(arm, tier)
    done_ids = set()
    if os.path.exists(out_p):
        for l in open(out_p):
            if l.strip():
                r = json.loads(l)
                if r.get("model") == fullhaus.MODEL:
                    done_ids.add(r["question_id"])

    todo = [q for q in questions if q["question_id"] not in done_ids]
    if not todo:
        print(f"[{arm}] {tier}/{chat_id} all {len(questions)} questions already done.", flush=True)
        return 0

    lab, base, _ = fullhaus.start_lab(hdir, "answer", q_iso)
    last_lim = None
    ans_env = fullhaus.CLAUDE_ENV
    try:
        for qi, q in enumerate(todo, 1):
            status = fullhaus.check_limits_or_wait(last_lim, 0.99, stopweek, False)
            if status in ("stop", "pause"):
                print(f"[{arm}] {tier}/{chat_id} stopped cleanly at weekly limit.", flush=True)
                return 75

            t0 = time.time()
            fullhaus.lab_post(base, "/lab/reset-question", {"iso": q_iso})
            qhome = f"/tmp/beam-qhome-{arm}-{tier}-{chat_id}-{os.getpid()}-{qi}"
            if os.path.exists(qhome):
                shutil.rmtree(qhome)
            os.makedirs(qhome, exist_ok=True)
            shutil.copytree(os.path.join(hdir, "notes.final"), os.path.join(qhome, "notes"))
            shutil.copy2(os.path.join(hdir, "EMBERVY.final.md"), os.path.join(qhome, "EMBERVY.md"))
            qstate = os.path.join(qhome, "state")
            os.makedirs(qstate, exist_ok=True)
            try:
                # Inlet receives ONLY the raw question — never category guidance or annotations
                inlet_block, _ = fullhaus.run_inlet(base, qstate, q["question"], q_iso)
                wake_res = fullhaus.lab_post(base, "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "wake", "arguments": {}}})
                wake = wake_res.get("result", {}).get("content", [{}])[0].get("text", "")
                sysf = os.path.join(qstate, "answer-sys.md")
                open(sysf, "w").write(fullhaus.build_system_prompt(qhome, fullhaus.ANSWER_ADDENDUM.format(now=q_day), bridge_txt))

                guidance, meta = extract_category_guidance(q["question"], q["ability"], arm, raw_map[q["question_id"]])
                user_in = (
                    (f"[wake context — current memory snapshot at session start]\n\n{wake}\n\n---\n\n" if wake else "")
                    + (f"<inlet>\n{inlet_block}\n</inlet>\n\n" if inlet_block else "")
                    + f"{guidance}\n\nQuestion: {q['question']}"
                )

                p = subprocess.run(
                    fullhaus.claude_cmd(qhome, sysf, base, stream=False, max_turns=40),
                    input=user_in, capture_output=True, text=True, timeout=900, cwd=qhome, env=ans_env,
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
                    raise RuntimeError(f"{arm} {q['question_id']} failed: {str(res)[:300]}")
                hyp = (res.get("result") or "").strip()
                toks, calls = fullhaus.extract_hop_tokens(evs)
                jdg = stage1.judge_answer(q["question"], q["rubric"], hyp)
                partial, strict, judgements = jdg["partial"], jdg["strict"], jdg["judgements"]
                row = {
                    "arm": arm,
                    "pastdev_sha": PASTDEV_SHA,
                    "exabase_py_sha256": EXABASE_PY_SHA256,
                    "has_annotations": bool(meta),
                    "guidance_chars": len(guidance),
                    "tier": tier, "chat_id": str(chat_id), "question_id": q["question_id"],
                    "ability": q["ability"], "question_date": q_day, "question": q["question"],
                    "model": fullhaus.MODEL, "effort": fullhaus.EFFORT, "judge_model": stage1.JUDGE_MODEL,
                    "partial": partial, "strict": strict, "judgements": judgements,
                    "hypothesis": hyp,
                    "context_ratio": round(toks["peak_context_tokens"] / history_tok_est, 6) if history_tok_est else 0,
                    "wake_chars": len(wake), "inlet_chars": len(inlet_block), "bridge_chars": len(bridge_txt),
                    "calls": calls, "num_calls": len(calls), "answer_billing": "claude_sub", "cost_usd": 0.0,
                    **toks, "seconds": round(time.time() - t0, 1),
                }
                fullhaus.append_jsonl(out_p, row)
                print(
                    f"{time.strftime('%H:%M:%S')} [{arm}] {q['question_id']:36s} partial={partial:.2f} strict={strict:.2f} "
                    f"peak={toks['peak_context_tokens']:,} calls={len(calls)} {row['seconds']}s",
                    flush=True,
                )
            finally:
                shutil.rmtree(qhome, ignore_errors=True)
    finally:
        lab.terminate()
        try: lab.wait(timeout=15)
        except Exception: lab.kill()
    return 0


def print_report(tier="10M"):
    paths = {
        "A (Blind)": fullhaus.stage2_out_path(tier),
        "B (Cat-Only)": out_path("armB", tier),
        "C (ExaBase)": out_path("armC", tier),
    }
    data = {}
    for name, p in paths.items():
        if os.path.exists(p):
            rows = [json.loads(l) for l in open(p) if l.strip()]
            # Deduplicate by question_id (keep first) just in case
            seen = {}
            for r in rows:
                seen.setdefault(r["question_id"], r)
            data[name] = list(seen.values())
        else:
            data[name] = []

    print(f"=== 3-ARM ABLATION REPORT (BEAM-{tier}, Embervy 1.0.18 frozen, judge={stage1.JUDGE_MODEL}) ===")
    for name, rows in data.items():
        if not rows:
            print(f"  {name:14s}: (no rows)")
            continue
        p = statistics.mean(r["partial"] for r in rows) * 100
        st = statistics.mean(r["strict"] for r in rows) * 100
        pk = statistics.median(r["peak_context_tokens"] for r in rows)
        cl = statistics.median(r["num_calls"] for r in rows)
        print(f"  {name:14s}: {p:6.2f}% (strict {st:6.2f}%, n={len(rows):3d}) | peak_med={pk:,.0f} | calls_med={cl:.1f}")

    if all(len(data[k]) == 200 for k in data):
        a = statistics.mean(r["partial"] for r in data["A (Blind)"]) * 100
        b = statistics.mean(r["partial"] for r in data["B (Cat-Only)"]) * 100
        c = statistics.mean(r["partial"] for r in data["C (ExaBase)"]) * 100
        print(f"\n  EFFECT DECOMPOSITION (200/200 matched questions):")
        print(f"    B - A (category instructions, no dataset hints): {b - a:+6.2f} pp")
        print(f"    C - B (dataset annotations alone):               {c - b:+6.2f} pp")
        print(f"    C - A (total ExaBase prompt lift):               {c - a:+6.2f} pp")

        print("\n  BY CATEGORY (n=20 each):")
        print(f"  {'ability':28s} | {'Arm A':>7s} | {'Arm B':>7s} | {'Arm C':>7s} | {'B-A':>7s} | {'C-B':>7s}")
        print("  " + "-" * 74)
        abs_sorted = sorted({r["ability"] for r in data["A (Blind)"]})
        for ab in abs_sorted:
            va = statistics.mean(r["partial"] for r in data["A (Blind)"] if r["ability"] == ab) * 100
            vb = statistics.mean(r["partial"] for r in data["B (Cat-Only)"] if r["ability"] == ab) * 100
            vc = statistics.mean(r["partial"] for r in data["C (ExaBase)"] if r["ability"] == ab) * 100
            print(f"  {ab:28s} | {va:6.1f}% | {vb:6.1f}% | {vc:6.1f}% | {vb-va:+6.1f} | {vc-vb:+6.1f}")

        print("\n  BY CHAT (n=20 each):")
        print(f"  {'chat':6s} | {'Arm A':>7s} | {'Arm B':>7s} | {'Arm C':>7s} | {'B-A':>7s} | {'C-B':>7s}")
        print("  " + "-" * 52)
        for cid in range(1, 11):
            va = statistics.mean(r["partial"] for r in data["A (Blind)"] if int(r["chat_id"]) == cid) * 100
            vb = statistics.mean(r["partial"] for r in data["B (Cat-Only)"] if int(r["chat_id"]) == cid) * 100
            vc = statistics.mean(r["partial"] for r in data["C (ExaBase)"] if int(r["chat_id"]) == cid) * 100
            print(f"  10M/{cid:<2d} | {va:6.2f}% | {vb:6.2f}% | {vc:6.2f}% | {vb-va:+6.2f} | {vc-vb:+6.2f}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("verify")
    r = sub.add_parser("run")
    r.add_argument("arm", choices=["armB", "armC"])
    r.add_argument("--chats", default="1,2,3,4,5,6,7,8,9,10")
    r.add_argument("--workers", type=int, default=4)
    r.add_argument("--stopweek", type=float, default=0.90)
    sub.add_parser("report")
    a = ap.parse_args()

    if a.cmd == "verify":
        verify_all()
    elif a.cmd == "report":
        print_report()
    elif a.cmd == "run":
        cids = [int(x) for x in a.chats.split(",") if x.strip()]
        print(f"=== START {a.arm} chats={cids} workers={a.workers} stopweek={a.stopweek} ===", flush=True)
        rcs = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=a.workers) as ex:
            futs = {ex.submit(run_chat, a.arm, cid, "10M", a.stopweek): cid for cid in cids}
            for fut in concurrent.futures.as_completed(futs):
                cid = futs[fut]
                rc = fut.result()
                rcs.append(rc)
                print(f"=== DONE {a.arm} 10M/{cid} (rc={rc}) ===", flush=True)
        print_report()
        if any(rc != 0 for rc in rcs):
            sys.exit(max(rcs))


if __name__ == "__main__":
    main()
