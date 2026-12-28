#!/usr/bin/env python3
"""Recomputes our scores in this repository from the published answers and verdicts.
Figures other projects report about themselves, token use and costs are not checked here.
No API keys, no network, no dependencies. Python 3.9 or newer.

  python3 verify.py            print all tables and check them against the README figures
  python3 verify.py --items    also recompute each BEAM question from its single rubric verdicts
"""
import collections, gzip, json, math, os, random, sys

HERE = os.path.dirname(os.path.abspath(__file__))
R = os.path.join(HERE, "results")
FAILED = []


def rows(path):
    p = os.path.join(R, path)
    with (gzip.open(p, "rt", encoding="utf-8") if p.endswith(".gz") else open(p, encoding="utf-8")) as f:
        return [json.loads(l) for l in f if l.strip()]


def mean(x):
    x = list(x)
    return 100 * sum(x) / len(x)


def wilson(k, n, z=1.959964):
    p = k / n
    c = (p + z * z / (2 * n)) / (1 + z * z / n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return 100 * (c - h), 100 * (c + h)


def check(label, got, want, digits=2):
    ok = round(got, digits) == want
    if not ok:
        FAILED.append(f"{label}: computed {got:.{digits}f}, README says {want}")
    return "ok" if ok else "MISMATCH"


def bootstrap(data, key):
    """95% interval over chats, not questions: the 20 questions of one chat share one memory."""
    chats = collections.defaultdict(list)
    for r in data:
        chats[r["chat_id"]].append(r[key])
    c = list(chats.values())
    rng = random.Random(1)
    s = sorted(mean(v for x in rng.choices(c, k=len(c)) for v in x) for _ in range(5000))
    return s[125], s[4874]


T975 = {9: 2.262, 19: 2.093, 34: 2.032}


def t_interval(diffs):
    n = len(diffs)
    m = sum(diffs) / n
    h = T975[n - 1] * math.sqrt(sum((d - m) ** 2 for d in diffs) / (n - 1) / n)
    return m, m - h, m + h


def by_chat(data, value):
    chats = collections.defaultdict(list)
    for r in data:
        chats[r["chat_id"]].append(value(r))
    return {c: mean(v) for c, v in chats.items()}


def beam(name, chats, want, luna):
    a = rows(f"beam/{name}.jsonl")
    j = {r["question_id"]: r for r in rows(f"beam/second-judge/{name}.jsonl")}
    ids = [r["question_id"] for r in a]
    per_chat = collections.Counter(r["chat_id"] for r in a)
    assert len(set(ids)) == len(ids) == 20 * chats and set(ids) == set(j), f"{name}: wrong set of questions"
    assert len(per_chat) == chats and set(per_chat.values()) == {20}, f"{name}: not 20 questions per chat"
    if "--items" in sys.argv:
        for r in a + list(j.values()):
            s = [x["score"] for x in r["judgements"]]
            assert abs(sum(s) / len(s) - r["partial"]) < 1e-9 and abs(sum(x == 1.0 for x in s) / len(s) - r["strict"]) < 1e-9, r["question_id"]
    p, s = mean(r["partial"] for r in a), mean(r["strict"] for r in a)
    lp, ls = mean(r["partial"] for r in j.values()), mean(r["strict"] for r in j.values())
    lo, hi = bootstrap(a, "partial")
    marks = {check(f"BEAM {name} Gemini", p, want[0]), check(f"BEAM {name} Gemini strict", s, want[1]), check(f"BEAM {name} Luna", lp, luna[0]), check(f"BEAM {name} Luna strict", ls, luna[1])}
    print(f"  {name:26s} n={len(a):3d}  Gemini {p:5.2f} (strict {s:5.2f}, 95% {lo:4.1f}-{hi:4.1f})   Luna {lp:5.2f} (strict {ls:5.2f})   {'ok' if marks == {'ok'} else 'MISMATCH'}")
    return a


print("BEAM, full house (answers: Claude Opus 5.6)")
data = {
    "100K": beam("100K-blind", 20, (81.94, 79.56), (78.38, 74.64)),
    "1M": beam("1M-blind", 35, (79.80, 77.63), (77.70, 73.33)),
    "10M": beam("10M-blind", 10, (74.20, 71.72), (70.73, 66.69)),
    "10M cat": beam("10M-category-instructions", 10, (79.52, 77.87), (78.82, 75.80)),
    "10M exa": beam("10M-exabase-protocol", 10, (89.57, 88.76), (87.08, 85.86)),
}

print("\nBEAM by ability (Gemini, partial)")
print("  " + " " * 26 + "".join(f"{k:>10s}" for k in data))
for ab in sorted({r["ability"] for r in data["10M"]}):
    print(f"  {ab:26s}" + "".join(f"{mean(r['partial'] for r in d if r['ability'] == ab):10.1f}" for d in data.values()))

ANNOTATED = {"abstention", "event_ordering", "instruction_following", "preference_following", "summarization", "temporal_reasoning"}
print("\nBEAM-10M, same ten memories, three prompts")
for label, inside, want in (("6 abilities with dataset annotations", True, (72.12, 82.75, 97.34)), ("4 abilities without", False, (77.31, 74.69, 77.91))):
    v = [mean(r["partial"] for r in data[k] if (r["ability"] in ANNOTATED) == inside) for k in ("10M", "10M cat", "10M exa")]
    print(f"  {label:38s} " + "  ".join(f"{x:5.2f}" for x in v), " ".join(check(f"{label} {i}", x, w) for i, (x, w) in enumerate(zip(v, want))))
for k, want in (("10M", 16), ("10M cat", 11), ("10M exa", 56)):
    n = sum(1 for r in data[k] if r["ability"] in ANNOTATED and not r["calls"] and r["partial"] == 1.0)
    check(f"zero lookups {k}", n, want, 0)
    print(f"  {k:8s} hinted questions with full marks and no lookup by the agent: {n} of 120")

A, B, C = (by_chat(data[k], lambda r: r["partial"]) for k in ("10M", "10M cat", "10M exa"))
for label, x, y in (("category instructions minus blind", B, A), ("hints added to those instructions", C, B), ("ExaBase prompts minus blind", C, A)):
    print("  %-38s %+5.2f (t interval over ten chats %+.1f to %+.1f), higher in %d of 10" % ((label,) + t_interval([x[c] - y[c] for c in A]) + (sum(x[c] > y[c] for c in A),)))

print("\nBEAM, archive only (one search, no resident, no working memory)")
for t, want in (("100K", (77.55, 74.48)), ("10M", (63.14, 59.99))):
    a = rows(f"beam/archive-only/{t}.jsonl")
    p, s = mean(r["partial"] for r in a), mean(r["strict"] for r in a)
    print(f"  {t:5s} n={len(a)}  {p:.2f} (strict {s:.2f})  {check(f'archive {t}', p, want[0])} {check(f'archive {t} strict', s, want[1])}")
    h, z = by_chat(data[t], lambda r: r["partial"]), by_chat(a, lambda r: r["partial"])
    print("        full house minus archive %+5.2f (t interval over chats %+.1f to %+.1f)" % t_interval([h[c] - z[c] for c in h]))

print("\nBEAM, question by question against Graphon (their published answers, same two judges)")
for t, want in (("100K", (83.30, 80.91)), ("1M", (80.73, 79.85)), ("10M", (72.95, 68.68))):
    g = {r["question_id"]: r for r in rows(f"beam/other-systems/graphon-{t}.jsonl")}
    l = {r["question_id"]: r["partial"] for r in rows(f"beam/second-judge/{t}-blind.jsonl")}
    assert set(g) == {r["question_id"] for r in data[t]} == set(l)
    gm, gl = mean(r["gemini_partial_published_by_graphon"] for r in g.values()), mean(r["luna_partial"] for r in g.values())
    out = []
    h, z = by_chat(data[t], lambda r: r["partial"]), by_chat(data[t], lambda r: g[r["question_id"]]["gemini_partial_published_by_graphon"])
    out_t = "t interval over chats %+.2f (%+.1f to %+.1f), ahead in %d of %d" % (t_interval([h[c] - z[c] for c in h]) + (sum(h[c] > z[c] for c in h), len(h)))
    for ours, key in ((lambda r: r["partial"], "gemini_partial_published_by_graphon"), (lambda r: l[r["question_id"]], "luna_partial")):
        d = [{"chat_id": r["chat_id"], "d": ours(r) - g[r["question_id"]][key]} for r in data[t]]
        lo, hi = bootstrap(d, "d")
        out.append(f"{mean(x['d'] for x in d):+5.2f} (95% {lo:+.1f} to {hi:+.1f})")
    print(f"  {t:5s} Graphon Gemini {gm:.2f}, Luna {gl:.2f}   Embervy minus Graphon: Gemini {out[0]}, Luna {out[1]}  {check(f'Graphon {t} Gemini', gm, want[0])} {check(f'Graphon {t} Luna', gl, want[1])}")
    print(f"        Gemini, {out_t}")

print("\nLongMemEval-S, full house (answers: Claude Opus 5.6)")
a = rows("longmemeval-s/full-house.jsonl")
assert len(a) == len({r["question_id"] for r in a}) == 500
k = sum(r["correct"] for r in a)
lo, hi = wilson(k, 500)
print(f"  official judge gpt-4o-2024-08-06: {k}/500 = {k / 5:.2f}%  (Wilson 95% {lo:.1f}-{hi:.1f})  {check('LongMemEval-S', k / 5, 96.8)}")
types = collections.defaultdict(list)
for r in a:
    types[r["type"]].append(r["correct"])
for t in sorted(types):
    print(f"    {t:28s} {sum(types[t]):3d}/{len(types[t])}")
print(f"    {'(abstention questions)':28s} {sum(r['correct'] for r in a if r['abstention']):3d}/{sum(r['abstention'] for r in a)}")
seen = set(json.load(open(os.path.join(R, "longmemeval-s/seen-in-earlier-attempt.json"))))
new = [r for r in a if r["question_id"] not in seen]
k = sum(r["correct"] for r in new)
print(f"    on the {len(new)} questions the discarded attempt never reached: {k} = {100 * k / len(new):.1f}%  {check('unseen 356', k, 345, 0)}")
print(f"    answered without a lookup by the agent: {sum(not r['calls'] for r in a)}")
print("  same answers, three judges           gpt-4o   Gemini 3 Flash   GPT-5.6 Luna")
for n, want in (("embervy", (484, 491, 487)), ("basira", (493, 495, 495)), ("augmem", (490, 492, 491))):
    z = rows(f"longmemeval-s/second-judges/{n}.jsonl")
    assert len({r["question_id"] for r in z}) == 500
    v = [sum(r[x] for r in z) for x in ("gpt4o", "gemini", "luna")]
    for x, g, w in zip(("gpt-4o", "Gemini", "Luna"), v, want):
        check(f"{n} {x}", g, w, 0)
    print(f"    {n:32s} {v[0] / 5:6.1f} {v[1] / 5:16.1f} {v[2] / 5:14.1f}      on the 356: {sum(r['gpt4o'] for r in z if r['question_id'] not in seen)}")
z = rows("longmemeval-s/archive-only.jsonl")
for m, want in (("gpt-6.1-sol", 436), ("gemini-4-hydrogen", 433)):
    n = sum(r["answers"][m]["correct"] for r in z)
    print(f"  archive only, {m}: {n}/500 = {n / 5:.1f}%  {check(f'archive only {m}', n, want, 0)}")
q = [r for r in z if r["evidence_sessions"] and not r["abstention"]]
print(f"  archive only, all evidence sessions in the top 20: {sum(r['evidence_found'] == r['evidence_sessions'] for r in q)}/{len(q)}")

print("\nLoCoMo-Plus, cognitive (401 cases; the two cases without an answer count as wrong)")
a = rows("locomo-plus/full-house.jsonl")
assert len({r["idx"] for r in a}) == len(a) == 399
for j, want in (("gpt4o", 282), ("gpt4o_mini", 295)):
    k = sum(r[j] for r in a)
    lo, hi = wilson(k, 401)
    print(f"  full house, {j:10s}: {k}/401 = {100 * k / 401:.2f}%  (Wilson 95% {lo:.1f}-{hi:.1f})  {check(f'LoCoMo-Plus {j}', k, want, 0)}")
b = rows("locomo-plus/baselines.jsonl")
for mode, n, want in (("full", 401, 361), ("none", 401, 75), ("vector40", 300, 208), ("vector10", 300, 134)):
    v = [r for r in b if r["mode"] == mode]
    k = sum(r["correct"] for r in v)
    print(f"  baseline {mode:9s}: {k}/{n} = {100 * k / n:.1f}%  {check(f'baseline {mode}', k, want, 0)}")
unread = set(json.load(open(os.path.join(R, "locomo-plus/splits.json")))["never_read_300"])
k = sum(r["gpt4o"] for r in a if r["idx"] in unread)
print(f"  full house on the 300 cases the vector baselines ran on: {k}/300 = {k / 3:.1f}%  {check('LoCoMo-Plus 300', k, 197, 0)}")
c = {}
for r in rows("locomo-plus/counter-check.jsonl"):
    c.setdefault((r["life"], r["kind"], r["sentence"]), r)
for s, want in (("with", (7, 14)), ("without", (9, 17))):
    v = [r for key, r in c.items() if key[2] == s]
    f = sum(r["label"] == "forced" for r in v)
    g = sum(r["label"] == "forced" or (r["label"] != "none" and r["supported"] is False) for r in v)
    print(f"  counter-check {s:7s} the look-first sentence: forced {f}, forced or unsupported {g} of {len(v)}  {check(f'forced {s}', f, want[0], 0)} {check(f'unsupported {s}', g, want[1], 0)}")

print()
if FAILED:
    print("\n".join(FAILED))
    sys.exit(1)
print("All figures match the README.")
