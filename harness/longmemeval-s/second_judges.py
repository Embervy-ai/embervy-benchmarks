#!/usr/bin/env python3
"""Second judges for LongMemEval-S: same answers, the official template word for word, two newer models.
  second_judges.py <name> <answers.jsonl>   writes second-judge-<name>.jsonl and resumes what is missing"""
import concurrent.futures as cf, json, os, sys, threading
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.join(os.path.dirname(HERE), "beam"))
import bench, stage1, rejudge_luna
D = {x["question_id"]: x for x in json.load(open(os.path.join(HERE, "data/longmemeval_s_cleaned.json")))}
name, src = sys.argv[1:3]; out = os.path.join(HERE, f"second-judge-{name}.jsonl")
rows = {}
for l in open(src):
    if l.strip(): r = json.loads(l); rows.setdefault(r["question_id"], r)
done = {}
if os.path.exists(out):
    for l in open(out): r = json.loads(l); done[r["question_id"]] = r
lock = threading.Lock()
def one(qid):
    q, r = D[qid], rows[qid]
    p = bench.get_anscheck_prompt(q["question_type"], q["question"], q["answer"], r["hypothesis"], abstention="_abs" in qid)
    g, _ = stage1.ask_gemini("gemini-3-flash-preview", None, p, temperature=0, max_tokens=512, thinking_level="MINIMAL")
    l, _ = rejudge_luna.ask_luna(p)
    if not g.strip() or not l.strip(): raise RuntimeError(f"{qid} empty verdict {g!r} {l!r}")
    z = {"question_id": qid, "type": q["question_type"], "gpt4o": r["correct"] if "correct" in r else r["autoeval_label"]["label"],
         "gemini": "yes" in g.lower(), "luna": "yes" in l.lower(), "gemini_raw": g.strip()[:80], "luna_raw": l.strip()[:80]}
    with lock:
        open(out, "a").write(json.dumps(z, ensure_ascii=False) + "\n"); done[qid] = z
todo = [k for k in rows if k not in done]
with cf.ThreadPoolExecutor(8) as ex: list(ex.map(one, todo))
n = len(done)
print(f"{name}: {n} answers | " + " | ".join(f"{k} {sum(d[k] for d in done.values())}/{n} = {100*sum(d[k] for d in done.values())/n:.2f}%" for k in ("gpt4o", "gemini", "luna")))
