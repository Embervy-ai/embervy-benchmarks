#!/usr/bin/env python3
"""Same answers, other judges. Usage: rejudge.py <answers.jsonl> <judge model>"""
import json, os, sys
os.environ["LOCOMO_JUDGE_MODEL"] = sys.argv[2]
import run_locomo_v2 as r
from concurrent.futures import ThreadPoolExecutor
rows = [json.loads(l) for l in open(sys.argv[1])]
def one(x):
    ok, label, reason, raw = r.judge_cognitive(x["evidence"], x["hypothesis"]); return {"idx": x["idx"], "gpt4o": x["correct"], "ok": ok, "label": label, "raw": raw[:400]}
with ThreadPoolExecutor(8) as p: out = list(p.map(one, rows))
path = sys.argv[1].replace(".jsonl", "") + "--judge-" + sys.argv[2].split("/")[-1] + ".jsonl"
open(path, "w").write("\n".join(json.dumps(o, ensure_ascii=False) for o in out) + "\n")
print(sys.argv[1][:40], sys.argv[2], sum(o["ok"] for o in out), "/", len(out), "gpt-4o:", sum(o["gpt4o"] for o in out), "beide ja", sum(o["ok"] and o["gpt4o"] for o in out))
