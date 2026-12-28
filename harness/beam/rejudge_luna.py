#!/usr/bin/env python3
"""Re-judge the frozen BEAM-10M Arm A / B / C answers with openai/gpt-5.6-luna via OpenRouter.

Uses the exact same BEAM_JUDGE_PROMPT and rubric items as the primary gemini-3-flash-preview judge
(strict third-party judge since answers are from claude-opus-5-6), zero Claude quota, ~$0.45 total.
"""
import concurrent.futures, json, os, statistics, sys, time, urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import stage1

JUDGE_MODEL = "openai/gpt-5.6-luna"
OR_KEY = stage1.envval("OPENROUTER_API_KEY")


def ask_luna(prompt):
    payload = {
        "model": JUDGE_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": 512,
        "reasoning": {"effort": "none"},
    }
    body = json.dumps(payload).encode("utf-8")
    for attempt in range(6):
        try:
            req = urllib.request.Request(
                "https://openrouter.ai/api/v1/chat/completions",
                data=body,
                headers={"Authorization": f"Bearer {OR_KEY}", "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=90) as r:
                d = json.loads(r.read().decode("utf-8"))
            txt = (d["choices"][0]["message"].get("content") or "").strip()
            cost = float((d.get("usage") or {}).get("cost") or 0.0)
            return txt, cost
        except Exception as e:
            if attempt == 5:
                raise
            time.sleep(2 * (attempt + 1))


def judge_row(row):
    q = row["question"]
    hyp = row["hypothesis"]
    items = [j["item"] for j in row["judgements"]]
    out_j = []
    tot_cost = 0.0
    for item in items:
        prompt = (
            stage1.BEAM_JUDGE_PROMPT
            .replace("<rubric_item>", item)
            .replace("<llm_response>", hyp)
            .replace("<question>", q)
        )
        raw, cost = ask_luna(prompt)
        sc, reason = stage1.parse_judge_json(raw)
        out_j.append({"item": item, "score": sc, "reason": reason})
        tot_cost += cost
    n = len(out_j) or 1
    partial = sum(j["score"] for j in out_j) / n
    strict = sum(1.0 if j["score"] == 1.0 else 0.0 for j in out_j) / n
    return {
        "question_id": row["question_id"],
        "chat_id": row["chat_id"],
        "ability": row["ability"],
        "judge_model": JUDGE_MODEL,
        "partial": partial,
        "strict": strict,
        "orig_partial": row["partial"],
        "orig_strict": row["strict"],
        "judgements": out_j,
        "cost_usd": round(tot_cost, 6),
    }


def run_arm(name, in_path, out_path):
    rows = [json.loads(l) for l in open(in_path) if l.strip()]
    seen = {}
    for r in rows:
        seen.setdefault(r["question_id"], r)
    rows = list(seen.values())
    done = {}
    if os.path.exists(out_path):
        for l in open(out_path):
            if l.strip():
                d = json.loads(l)
                done[d["question_id"]] = d
    todo = [r for r in rows if r["question_id"] not in done]
    print(f"[{name}] {len(todo)} remaining (done={len(done)})...", flush=True)
    if todo:
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            for res in ex.map(judge_row, todo):
                done[res["question_id"]] = res
                with open(out_path, "a") as f:
                    f.write(json.dumps(res, ensure_ascii=False) + "\n")
    all_r = list(done.values())
    p = statistics.mean(r["partial"] for r in all_r) * 100
    st = statistics.mean(r["strict"] for r in all_r) * 100
    op = statistics.mean(r["orig_partial"] for r in all_r) * 100
    ost = statistics.mean(r["orig_strict"] for r in all_r) * 100
    cost = sum(r.get("cost_usd", 0) for r in all_r)
    print(f"=== {name} (n={len(all_r)}, cost=${cost:.3f}) ===")
    print(f"  gemini-3-flash-preview: {op:6.2f}% (strict {ost:6.2f}%)")
    print(f"  openai/gpt-5.6-luna   : {p:6.2f}% (strict {st:6.2f}%) | delta={p-op:+.2f} pp (strict {st-ost:+.2f} pp)")
    return all_r


def main():
    t0 = time.time()
    arms = [
        ("Arm A (Blind)", os.path.join(ROOT, "stage2-10M.jsonl"), os.path.join(ROOT, "stage2-10M-judge-luna.jsonl")),
        ("Arm B (Cat-Only)", os.path.join(ROOT, "stage2-10M-armB.jsonl"), os.path.join(ROOT, "stage2-10M-armB-judge-luna.jsonl")),
        ("Arm C (ExaBase)", os.path.join(ROOT, "stage2-10M-armC.jsonl"), os.path.join(ROOT, "stage2-10M-armC-judge-luna.jsonl")),
    ]
    res = {}
    for name, ip, op in arms:
        res[name] = run_arm(name, ip, op)
    a = statistics.mean(r["partial"] for r in res["Arm A (Blind)"]) * 100
    b = statistics.mean(r["partial"] for r in res["Arm B (Cat-Only)"]) * 100
    c = statistics.mean(r["partial"] for r in res["Arm C (ExaBase)"]) * 100
    print(f"\n=== LUNA 3-ARM DECOMPOSITION ({round(time.time()-t0, 1)}s) ===")
    print(f"  A={a:.2f}% | B={b:.2f}% (B-A={b-a:+.2f}) | C={c:.2f}% (C-B={c-b:+.2f}, C-A={c-a:+.2f})")


if __name__ == "__main__":
    main()
