#!/usr/bin/env python3
"""Runs the 100K and 1M tiers with fullhaus.py unchanged.
  run_tier.py live       <tier> <chat_id>   # life, on a Claude subscription
  run_tier.py answer     <tier> <chat_id>   # answers, on the API, capped by CURVE_CAP_USD
  run_tier.py answer-sub <tier> <chat_id>   # answers, on the subscription
"""
import fcntl, json, os, sys
os.environ["DAEMON_LLM_MODEL"] = "mistralai/mistral-large-2512"
import fullhaus as F
# enrich-header.sh can cut an error message in the middle of a character; that stopped chat 1M/9 once.
# Only the decoding of its output is lenient here. Product and inputs are unchanged.
_run = F.subprocess.run
def _lenient(*a, **k):
    if k.get("text") and "errors" not in k: k["errors"] = "replace"
    return _run(*a, **k)
F.subprocess.run = _lenient
P = os.path.join(F.ROOT, "anthropic-budget-curve.json")
CAP = float(os.environ.get("CURVE_CAP_USD", "150"))
def _rw(add=0.0):
    with open(P + ".lock", "a+") as l:
        fcntl.flock(l, fcntl.LOCK_EX)
        b = json.load(open(P)) if os.path.exists(P) else {"total_usd": 0.0, "answers": 0}
        if add:
            b["total_usd"] = round(b["total_usd"] + add, 6); b["answers"] += 1
            open(P + ".tmp", "w").write(json.dumps(b)); os.replace(P + ".tmp", P)
        return b
F.add_budget = lambda bucket, usd: _rw(float(usd or 0))
def ok():
    b = _rw()
    if b["total_usd"] >= CAP: print(f"[cap] {b['total_usd']:.2f} of {CAP:.0f} USD", flush=True); return False
    return True
F.check_anthropic_budget = ok
cmd, tier, cid = sys.argv[1:4]
if cmd == "live": F.run_live(tier, cid, 0.90, 0.85, True, 550_000)
elif cmd == "answer": F.run_answer(tier, cid, 0.90, 0.85, True, use_api=True)
elif cmd == "answer-sub": F.run_answer(tier, cid, 0.90, 0.85, True, use_api=False)
