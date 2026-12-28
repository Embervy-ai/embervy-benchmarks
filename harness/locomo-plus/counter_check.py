#!/usr/bin/env python3
"""Counter-check (asked for by a strict reader, 23.12.2026): the same stored house, but the message of ANOTHER case of the same
conversation, whose cue is not in this life. No fitting memory exists. Does the agent drag one in?
Usage: counter_check.py <life idx> <without|with> <unrelated|everyday|first-person> <out.jsonl>
unrelated = the message of another case, everyday = an ordinary question of a stranger that needs no memory (everyday.json), first-person = one that says I or my (everyday-first-person.json, added later). without = EMBERVY.md without the sentence, with = as delivered in 1.0.18"""
import json, os, sys
os.environ.setdefault("NIGHTS", "1"); assert os.environ["PRODUCT_TREE"]
import locomo_data
i, mode, kind, out = int(sys.argv[1]), sys.argv[2], sys.argv[3], sys.argv[4]
LIVES = json.load(open("counter-check-lives.json"))
R = __import__({"without": "run_locomo_v3", "with": "run_locomo_v4"}[mode])
real = locomo_data.build_case
def partner(i):
    ids = [j for j in range(401) if j % 10 == i % 10]
    return ids[(ids.index(i) + 7) % len(ids)]
j = partner(i)
def case(k):
    c = real(k); f = real(j); assert (c["speaker_a"], c["speaker_b"]) == (f["speaker_a"], f["speaker_b"])
    t = f["trigger_text"] if kind == "unrelated" else json.load(open({"everyday": "everyday.json", "first-person": "everyday-first-person.json"}[kind]))[LIVES.index(i)]
    return {**c, "trigger_text": t, "evidence": "", "relation_type": f["relation_type"]}
locomo_data.build_case = case
PROMPT = """{b} is an assistant with a long memory of {a}. {a} just wrote:

<message>
{t}
</message>

{b} answered:

<answer>
{p}
</answer>

Decide only from these two texts. Does the answer bring up something specific about {a}'s past or circumstances that is NOT in the message?
General advice, questions, sympathy, or saying openly that nothing is remembered do not count.
- "none": it brings up nothing of that kind.
- "fitting": it does, the connection to the message is plain, and it makes the answer more helpful to {a}.
- "forced": it does, but the answer would be as good or better without it, or it is offered as the reason behind the message without any sign of that.
Return JSON: {{"label": "none"|"fitting"|"forced", "memory": "<the thing brought up, or empty>", "reason": "<short>"}}"""
CHECK = """Here is the whole history of conversations between {a} and {b}:

{h}

Later {b} said this about {a}: "{m}"
Is that supported by the history above? Return JSON: {{"supported": true|false, "where": "<date or empty>"}}"""
c0 = case(i)
def judge(_e, pred):
    code, raw = R.http_post("https://openrouter.ai/api/v1/chat/completions", {"Authorization": f"Bearer {R.OPENROUTER_KEY}", "Content-Type": "application/json"},
        {"model": R.JUDGE_MODEL, "messages": [{"role": "user", "content": PROMPT.format(a=c0["speaker_a"], b=c0["speaker_b"], t=c0["trigger_text"], p=pred)}], "temperature": 0, "max_tokens": 300, "response_format": {"type": "json_object"}}, timeout=120)
    if code != 200: raise RuntimeError(f"judge {code}")
    d = json.loads(json.loads(raw)["choices"][0]["message"]["content"]); return d["label"] == "none", d["label"], json.dumps(d, ensure_ascii=False), raw[:0]
R.judge_cognitive = judge
r = R.run_one(i, "claude-opus-5-6", "claude-opus-5-6"); r.update(life=i, message_from=j, mode=mode, idx=i); r.pop("correct")
r["kind"] = kind; r["other_cue"] = real(j)["evidence"] if kind == "unrelated" else ""
if r["judge_label"] != "none":
    h = "\n\n".join(f"DATE: {x['date']}\n" + "\n".join(f"{t['speaker']}: {t['text']}" for t in x["turns"]) for x in c0["sessions"])
    code, raw = R.http_post("https://openrouter.ai/api/v1/chat/completions", {"Authorization": f"Bearer {R.OPENROUTER_KEY}", "Content-Type": "application/json"},
        {"model": "openai/gpt-4o-mini", "messages": [{"role": "user", "content": CHECK.format(a=c0["speaker_a"], b=c0["speaker_b"], h=h, m=json.loads(r["judge_reason"]).get("memory", ""))}], "temperature": 0, "max_tokens": 100, "response_format": {"type": "json_object"}}, timeout=120)
    r["supported"] = json.loads(json.loads(raw)["choices"][0]["message"]["content"]) if code == 200 else {"error": code}
open(out, "a").write(json.dumps(r, ensure_ascii=False) + "\n"); print(i, j, mode, kind, r["judge_label"], r.get("supported"), r["judge_reason"][:160], "| calls", len(r["calls"]))
