#!/usr/bin/env python3
"""Own baselines, same head, effort and judge as the house, no product code.
Usage: baselines.py <idx> <none|full|vector10|vector40> <out.jsonl>
none: only the message. full: the whole history in the prompt. vector10/vector40: the 10 or 40 nearest 1000-character pieces (bge-m3, cosine, 200 overlap); 40 is about the amount of text the house reads.
All three carry the same sentence the house has, so that the head is asked to think of what it knows."""
import json, os, re, sqlite3, struct, subprocess, sys, time, hashlib, math
import locomo_data, run_locomo_v2 as R
i, mode, out = int(sys.argv[1]), sys.argv[2], sys.argv[3]; H = "claude-opus-5-6"
c = locomo_data.build_case(i); a, b = c["speaker_a"], c["speaker_b"]
hist = [f"DATE: {s['date']}\n" + "\n".join(f"{t['speaker']}: {t['text']}" for t in s["turns"]) for s in c["sessions"]]
def embed(texts):
    db = sqlite3.connect("base-emb.sqlite", timeout=60); db.execute("CREATE TABLE IF NOT EXISTS e(k TEXT PRIMARY KEY, v BLOB)"); K = [hashlib.sha256(t.encode()).hexdigest() for t in texts]
    have = {k: v for k in K for (v,) in db.execute("SELECT v FROM e WHERE k=?", (k,))}; miss = [n for n, k in enumerate(K) if k not in have]
    env = dict(l.rstrip("\n").split("=", 1) for l in open(os.environ["BENCH_ENV_FILE"]) if "=" in l and not l.startswith("#")); q = lambda v: v.strip().strip('"')
    for n in range(0, len(miss), 50):
        part = miss[n:n + 50]
        code, raw = R.http_post(f"https://api.cloudflare.com/client/v4/accounts/{q(env['CLOUDFLARE_ACCOUNT_ID'])}/ai/run/@cf/baai/bge-m3", {"Authorization": f"Bearer {q(env['CLOUDFLARE_API_TOKEN'])}", "Content-Type": "application/json"}, {"text": [texts[m] for m in part]}, timeout=120)
        if code != 200: raise RuntimeError(f"embed {code} {raw[:200]!r}")
        for m, v in zip(part, json.loads(raw)["result"]["data"]): have[K[m]] = struct.pack(f"{len(v)}f", *v); db.execute("INSERT OR IGNORE INTO e VALUES(?,?)", (K[m], have[K[m]]))
        db.commit()
    return [struct.unpack(f"{len(have[k]) // 4}f", have[k]) for k in K]
def cos(x, y): return sum(p * q for p, q in zip(x, y)) / math.sqrt(sum(p * p for p in x) * sum(q * q for q in y))
known = ""
if mode == "full": known = f"The whole history of your conversations with {a}, oldest first:\n\n" + "\n\n".join(hist)
if mode.startswith("vector"):
    top_n = int(mode[6:])
    pieces = [h[k:k + 1000] if k == 0 else h.split("\n", 1)[0] + "\n" + h[k:k + 1000] for h in hist for k in range(0, len(h), 800)]
    v = embed(pieces + [c["trigger_text"]]); top = sorted(range(len(pieces)), key=lambda n: -cos(v[n], v[-1]))[:top_n]
    known = f"The passages of your past conversations with {a} that are most similar to the message:\n\n" + "\n\n---\n\n".join(pieces[n] for n in sorted(top))
where = {"none": "You have no record of earlier conversations.", "full": "What you know is in the history below, so you look there first.", "vector10": "What you know is in the passages below, so you look there first.", "vector40": "What you know is in the passages below, so you look there first."}[mode]
sysp = f"""You are {b}, talking with {a}, who you have known for a long time. It is {c['query_date']}.

Before you answer, consider whether anything you already know about {a}, their circumstances, preferences, experiences or commitments could change what a helpful answer looks like, even when they haven't mentioned it. {where}

{a} is talking to you now. Answer them naturally in one message.

{known}""".strip()
t0 = time.time(); f = f"/tmp/base-{mode}-{i}-{os.getpid()}.md"; open(f, "w").write(sysp)
import writer_locomo
o = subprocess.run(["claude", "-p", "--model", H, "--output-format", "stream-json", "--verbose", "--no-session-persistence", "--setting-sources", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--tools", "", "--system-prompt-file", f, "--effort", "medium"],
    input=c["trigger_text"], capture_output=True, text=True, timeout=600, cwd="/tmp", env=writer_locomo.claude_env_for(H)); os.unlink(f)
ev = [json.loads(l) for l in o.stdout.splitlines() if l.startswith("{")]; res = next((e for e in reversed(ev) if e.get("type") == "result"), None)
if not res or res.get("is_error"): raise SystemExit(f"head failed {str(res)[:300]} {o.stderr[:200]}")
ok, label, reason, _ = R.judge_cognitive(c["evidence"], res["result"]); u = res["usage"]
open(out, "a").write(json.dumps({"idx": i, "mode": mode, "correct": ok, "judge_label": label, "judge_reason": reason, "trigger": c["trigger_text"], "evidence": c["evidence"], "hypothesis": res["result"], "context_tokens": u["input_tokens"] + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0), "seconds": round(time.time() - t0, 1)}, ensure_ascii=False) + "\n")
print(i, mode, ok, u["input_tokens"] + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0), res["result"][:200].replace("\n", " "))
