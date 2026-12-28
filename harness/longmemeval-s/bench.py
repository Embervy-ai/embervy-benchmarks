#!/usr/bin/env python3
"""LongMemEval-S against an unmodified Embervy chronicle worker (shared/rag).

One question at a time lives in the index: upload its sessions, wait until
Vectorize has processed them, search, answer, judge, delete, wait until empty.
The judge prompts are taken unchanged from the upstream evaluate_qa.py.

Usage: bench.py run <question_index> [<question_index> ...]
       bench.py report
"""
import ast, json, os, sys, time, re, uuid, urllib.request, urllib.error, threading
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data", "longmemeval_s_cleaned.json")
OUT = os.path.join(ROOT, "results.jsonl")
UA = "embervy-bench/1"
_RES = json.load(open(os.path.join(ROOT, "bench-resources.json")))
RAG_URL = _RES["url"]
RAG_TOKEN = open(os.path.join(ROOT, "bench-token")).read().strip()
CF_ACC = _RES["account_id"]
INDEX = _RES["vectorize"]
TOPK = 20
JUDGE = "gpt-4o-2024-08-06"
ANSWER_MODELS = os.environ.get("BENCH_MODELS", "gemini-4-hydrogen,gpt-6.1-sol").split(",")


def envval(key):
    if os.environ.get(key):
        return os.environ[key]
    raise SystemExit(f"{key} is not set")


CF_TOKEN = envval("CLOUDFLARE_API_TOKEN")
OPENAI_KEY = envval("OPENROUTER_API_KEY")  # OpenAI models via OpenRouter: the direct key has no credit
GEMINI_KEY = envval("GEMINI_API_KEY")


def http(method, url, headers=None, body=None, timeout=120, retries=4):
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=body, method=method)
        req.add_header("User-Agent", UA)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            payload = e.read()
            last = (e.code, payload)
            if e.code in (408, 409, 429, 500, 502, 503, 504, 520, 522, 524) and attempt < retries - 1:
                time.sleep(2 * (attempt + 1))
                continue
            return last
        except Exception as e:  # network
            last = (0, str(e).encode())
            time.sleep(2 * (attempt + 1))
    return last


def rag(method, path, payload=None, timeout=120):
    headers = {"Authorization": f"Bearer {RAG_TOKEN}"}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    return http(method, RAG_URL + path, headers, body, timeout)


def upload(filename, content):
    boundary = "----bench" + uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
            f"Content-Type: text/markdown\r\n\r\n").encode() + content.encode("utf-8") + f"\r\n--{boundary}--\r\n".encode()
    code, raw = http("POST", RAG_URL + "/upload",
                     {"Authorization": f"Bearer {RAG_TOKEN}", "Content-Type": f"multipart/form-data; boundary={boundary}"},
                     body, timeout=180, retries=12)  # R2 answers 10001 "internal error, please try again" in waves (22.12.2026)
    if code != 200:
        raise RuntimeError(f"upload {filename}: {code} {raw[:300]!r}")
    return json.loads(raw)["chunks"]


def vector_count():
    code, raw = http("GET", f"https://api.cloudflare.com/client/v4/accounts/{CF_ACC}/vectorize/v2/indexes/{INDEX}/info",
                     {"Authorization": f"Bearer {CF_TOKEN}"})
    if code != 200:
        raise RuntimeError(f"vectorize info: {code} {raw[:200]!r}")
    return json.loads(raw)["result"]["vectorCount"]


def wait_vectors(target, limit=600):
    start = time.time()
    seen = None
    streak = 0
    while time.time() - start < limit:
        seen = vector_count()
        streak = streak + 1 if seen == target else 0
        if streak >= 3:  # the count lags behind queued mutations; require it to hold
            return time.time() - start
        time.sleep(3)
    raise RuntimeError(f"vectorize did not settle: have {seen}, want {target}")


def session_md(prefix, n, date_str, turns):
    # date_str like "2023/05/20 (Sat) 02:21"
    m = re.match(r"(\d{4})/(\d{2})/(\d{2}) \((\w+)\) (\d{2}:\d{2})", date_str)
    day = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    clock = m.group(5)
    lines = [f"# [{prefix} {n}] [DATE: {day}]", "", f"SESSION={n} | TYPE=CHAT | DATE={day}", "", "---", ""]
    for t in turns:
        who = "User" if t["role"] == "user" else "Assistant"
        lines += [f"**{who}** · {day} {clock}", "", t["content"].strip(), "", "---", ""]
    return "\n".join(lines)


def load_prompt_fn():
    src = open(os.path.join(ROOT, "upstream", "evaluate_qa.py")).read()
    tree = ast.parse(src)
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "get_anscheck_prompt")
    ns = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "evaluate_qa.py", "exec"), ns)
    return ns["get_anscheck_prompt"]


get_anscheck_prompt = load_prompt_fn()

ANSWER_SYSTEM = (
    "You are an assistant with a long-term memory of past conversations with the user. "
    "Below are excerpts retrieved from that memory for the current question; each excerpt names its session file and date, "
    "and turns carry their own date and time. Answer the user's question from these excerpts. "
    "When several excerpts disagree, the most recent one is the current state. "
    "For questions about time, compute from the dates given. "
    "If the excerpts do not contain the information needed, say clearly that you do not have that information. "
    "Answer concisely."
)


def build_prompt(q, hits):
    parts = [f"Current date and time: {q['question_date']}", "", "Retrieved memory excerpts (oldest first):", ""]
    for h in sorted(hits, key=lambda h: (h.get("date") or "", h["filename"], h["chunkIndex"])):
        parts += [f"[{h['filename']} · session date {h.get('date')} · part {h['chunkIndex'] + 1}/{h['totalChunks']}]", h["content"].strip(), ""]
    parts += [f"Question: {q['question']}"]
    return "\n".join(parts)


def ask_openai(model, system, user, max_tokens=None, temperature=None):
    payload = {"model": "openai/" + model, "messages": ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]}
    if temperature is not None:
        payload["temperature"] = temperature
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    code, raw = http("POST", "https://openrouter.ai/api/v1/chat/completions",
                     {"Authorization": f"Bearer {OPENAI_KEY}", "Content-Type": "application/json"},
                     json.dumps(payload).encode(), timeout=300)
    if code != 200:
        raise RuntimeError(f"openai {model}: {code} {raw[:400]!r}")
    d = json.loads(raw)
    return d["choices"][0]["message"]["content"] or "", d.get("usage", {})


def ask_gemini(model, system, user):
    payload = {"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": [{"text": user}]}]}
    code, raw = http("POST", f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                     {"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"}, json.dumps(payload).encode(), timeout=300)
    if code != 200:
        raise RuntimeError(f"gemini {model}: {code} {raw[:400]!r}")
    d = json.loads(raw)
    text = "".join(p.get("text", "") for p in d["candidates"][0].get("content", {}).get("parts", []) if not p.get("thought"))
    return text, d.get("usageMetadata", {})


def answer(model, q, hits):
    user = build_prompt(q, hits)
    if model.startswith("gemini"):
        return ask_gemini(model, ANSWER_SYSTEM, user)
    return ask_openai(model, ANSWER_SYSTEM, user, max_tokens=1024)


def judge(q, hyp):
    prompt = get_anscheck_prompt(q["question_type"], q["question"], q["answer"], hyp, abstention="_abs" in q["question_id"])
    text, _ = ask_openai(JUDGE, None, prompt, max_tokens=10, temperature=0)
    return "yes" in text.strip().lower(), text.strip()


def run_question(data, idx):
    q = data[idx]
    prefix = f"c{idx:03d}"
    t0 = time.time()
    wait_vectors(0, limit=300)
    files = [(f"{prefix}_{n + 1}.md", session_md(prefix, n + 1, q["haystack_dates"][n], s))
             for n, s in enumerate(q["haystack_sessions"])]
    rec = None
    try:
        with ThreadPoolExecutor(6) as pool:
            chunks = list(pool.map(lambda f: upload(*f), files))
        total = sum(chunks)
        t_up = time.time() - t0
        t_settle = wait_vectors(total)
        code, raw = rag("POST", "/search", {"query": q["question"], "topK": TOPK, "filenamePrefix": prefix + "_"})
        if code != 200:
            raise RuntimeError(f"search: {code} {raw[:300]!r}")
        res = json.loads(raw)
        hits = res["results"]
        sid_of = {f"{prefix}_{n + 1}.md": sid for n, sid in enumerate(q["haystack_session_ids"])}
        hit_sessions = {sid_of.get(h["filename"]) for h in hits}
        evidence = set(q["answer_session_ids"])
        rec = {
            "idx": idx, "question_id": q["question_id"], "type": q["question_type"], "abstention": "_abs" in q["question_id"],
            "sessions": len(files), "chunks": total, "chars": sum(len(c) for _, c in files),
            "t_upload": round(t_up, 1), "t_settle": round(t_settle, 1),
            "hits": len(hits), "reranked": res.get("reranked"), "counts": res.get("counts"),
            "evidence_sessions": len(evidence), "evidence_found": len(evidence & hit_sessions),
            "question": q["question"], "gold": q["answer"], "answers": {},
            # logged only (22.12.2026): lets passage-level retrieval and o200k context size be computed afterwards
            "hit_list": [{"file": h["filename"], "chunk": h["chunkIndex"], "of": h["totalChunks"], "date": h.get("date"), "text": h["content"]} for h in hits],
        }
        for model in ANSWER_MODELS:
            try:
                hyp, usage = answer(model, q, hits)
                ok, raw_label = judge(q, hyp)
                rec["answers"][model] = {"hypothesis": hyp, "correct": ok, "judge": raw_label, "usage": usage}
            except Exception as e:
                rec["answers"][model] = {"error": str(e)[:400]}
    finally:
        t1 = time.time()
        with ThreadPoolExecutor(6) as pool:
            codes = list(pool.map(lambda f: rag("POST", "/delete", {"filename": f[0]})[0], files))
        wait_vectors(0, limit=600)
        if rec is not None:
            rec["delete_codes"] = sorted(set(codes))
            rec["t_delete"] = round(time.time() - t1, 1)
            rec["t_total"] = round(time.time() - t0, 1)
    with open(OUT, "a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def report():
    rows = [json.loads(l) for l in open(OUT)]
    latest = {}
    for r in rows:
        latest[r["idx"]] = r
    rows = list(latest.values())
    print(f"questions: {len(rows)}")
    for model in ANSWER_MODELS:
        done = [r for r in rows if model in r["answers"] and "correct" in r["answers"][model]]
        if not done:
            continue
        acc = sum(r["answers"][model]["correct"] for r in done) / len(done)
        print(f"\n{model}: {acc:.1%} ({sum(r['answers'][model]['correct'] for r in done)}/{len(done)})")
        types = sorted({r["type"] for r in done})
        for t in types:
            sub = [r for r in done if r["type"] == t]
            print(f"  {t}: {sum(r['answers'][model]['correct'] for r in sub)}/{len(sub)}")
    ev = [r for r in rows if not r["abstention"] and r["evidence_sessions"]]
    if ev:
        full = sum(r["evidence_found"] == r["evidence_sessions"] for r in ev)
        print(f"\nretrieval: all evidence sessions in top {TOPK}: {full}/{len(ev)}")
    print(f"avg seconds per question: {sum(r['t_total'] for r in rows) / len(rows):.0f}; avg chunks: {sum(r['chunks'] for r in rows) / len(rows):.0f}")


if __name__ == "__main__":
    if sys.argv[1:2] == ["report"]:
        report()
    elif sys.argv[1:2] in (["run"], ["run-all"]):
        data = json.load(open(DATA))
        if sys.argv[1] == "run-all":
            done_idx = set()
            if os.path.isfile(OUT):
                for line in open(OUT):
                    if not line.strip(): continue
                    row = json.loads(line)
                    if all(m in row.get("answers", {}) and "correct" in row["answers"][m] for m in ANSWER_MODELS):
                        done_idx.add(row["idx"])
            indices = [i for i in range(len(data)) if i not in done_idx]
            print(f"Resuming run-all: {len(done_idx)} already complete, {len(indices)} remaining", flush=True)
        else:
            indices = list(map(int, sys.argv[2:]))
        consec_err = 0
        for i in indices:
            try:
                r = run_question(data, i)
                consec_err = 0
                short = {m: a.get("correct", a.get("error")) for m, a in r["answers"].items()}
                print(f"{i} {r['type']} chunks={r['chunks']} up={r['t_upload']}s settle={r['t_settle']}s evidence={r['evidence_found']}/{r['evidence_sessions']} {short} total={r['t_total']}s", flush=True)
            except Exception as e:
                consec_err += 1
                print(f"{i} FAILED ({consec_err}/3): {e}", flush=True)
                if consec_err >= 3:
                    print("Aborting after 3 consecutive failures.", flush=True)
                    break
                time.sleep(30)
    else:
        print(__doc__)
