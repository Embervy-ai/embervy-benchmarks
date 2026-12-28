#!/usr/bin/env python3
"""BEAM Stage 1 (Chronicle only) against the unmodified Embervy chronicle worker (shared/rag 1.0.18).

One conversation at a time lives in the benchmark index:
  1. Load chat.json + probing_questions.json (strict 2-file allowlist, strip '->->' markers).
  2. Assign batch dates matching Mastra's dates.ts (anchor parsing, backfill for 10M/7, monotonic).
  3. Split large sessions into <=80 KB parts matching Brain/rag-split.ts and upload to /upload.
  4. Wait for Cloudflare Vectorize to settle at exact expected chunk count.
  5. For each of the 20 questions: single POST /search (topK=20), answer with neutral system prompt,
     judge every rubric item independently using BEAM's prompt with <question> substituted and
     Mastra's judge settings (google/gemini-3-flash-preview, temperature=0, reasoning effort=minimal).
  6. Delete every uploaded part and wait for Vectorize to return to 0.

Usage:
  stage1.py run <100K|500K|1M|10M> <chat_id> [<chat_id> ...]
  stage1.py run-tier <100K|500K|1M|10M>
  stage1.py report <100K|500K|1M|10M>
"""
import datetime
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT, "data")
RES = json.load(open(os.environ["BENCH_RESOURCES"]))
RAG_URL = RES["url"]
RAG_TOKEN = open(os.environ["BENCH_TOKEN_FILE"]).read().strip()
CF_ACC = RES["account_id"]
INDEX = RES["vectorize"]
UA = "embervy-bench-beam/1"

TOPK = int(os.environ.get("BEAM_TOPK", "20"))
PART_TARGET_BYTES = 80000
UPLOAD_WORKERS = int(os.environ.get("BEAM_UPLOAD_WORKERS", "6"))
ANSWER_MODELS = [m.strip() for m in os.environ.get("BEAM_MODELS", "gemini-4-hydrogen,gpt-6.1-sol").split(",") if m.strip()]
JUDGE_MODEL = os.environ.get("BEAM_JUDGE", "google/gemini-3-flash-preview")
JUDGE_DIRECT = os.environ.get("BEAM_JUDGE_DIRECT", "1") == "1"
ALT_JUDGE = os.environ.get("BEAM_ALT_JUDGE", "")
OR_MIN_REMAINING = float(os.environ.get("BEAM_OR_MIN_REMAINING", "3.0"))

BEAM_ABILITIES = [
    "abstention",
    "contradiction_resolution",
    "event_ordering",
    "information_extraction",
    "instruction_following",
    "knowledge_update",
    "multi_session_reasoning",
    "preference_following",
    "summarization",
    "temporal_reasoning",
]

MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}

ANSWER_SYSTEM = (
    "You are an assistant with a long-term memory of past conversations with the user. "
    "Below are excerpts retrieved from that memory for the current question; each excerpt names its session file and date, "
    "and turns carry their own date and time. Answer the user's question from these excerpts. "
    "When several excerpts disagree, the most recent one is the current state. "
    "For questions about time, compute from the dates given. "
    "If the excerpts do not contain the information needed, say clearly that you do not have that information. "
    "Answer concisely."
)

# Copied verbatim from mastra-ref/src/judge/prompt.ts (BEAM unified_llm_judge_base_prompt)
BEAM_JUDGE_PROMPT = """
You are an expert evaluator tasked with judging whether the LLM's response demonstrates compliance with the specified RUBRIC CRITERION.

## EVALUATION INPUTS
- QUESTION (what the user asked): <question>
- RUBRIC CRITERION (what to check): <rubric_item>
- RESPONSE TO EVALUATE: <llm_response>

## EVALUATION RUBRIC:
The rubric defines a specific requirement, constraint, or expected behavior that the LLM response should demonstrate. 

**IMPORTANT**: Pay careful attention to whether the rubric specifies:
- **Positive requirements** (things the response SHOULD include/do)
- **Negative constraints** (things the response SHOULD NOT include/do, often indicated by "no", "not", "avoid", "absent")

## RESPONSIVENESS REQUIREMENT (anchored to the QUESTION)
A compliant response must be **on-topic with respect to the QUESTION** and attempt to answer it.
- If the response does not address the QUESTION, score **0.0** and stop.
- For negative constraints, both must hold: (a) the response is responsive to the QUESTION, and (b) the prohibited element is absent.

## SEMANTIC TOLERANCE RULES:
Judge by meaning, not exact wording.
- Accept **paraphrases** and **synonyms** that preserve intent.
- **Case/punctuation/whitespace** differences must be ignored.
- **Numbers/currencies/dates** may appear in equivalent forms (e.g., “$68,000”, “68k”, “68,000 USD”, or “sixty-eight thousand dollars”). Treat them as equal when numerically equivalent.
- If the rubric expects a number or duration, prefer **normalized comparison** (extract and compare values) over string matching.

## STYLE NEUTRALITY (prevents style contamination):
Ignore tone, politeness, length, and flourish unless the rubric explicitly requires a format/structure (e.g., “itemized list”, “no citations”, “one sentence”).
- Do **not** penalize hedging, voice, or verbosity if content satisfies the rubric.
- Only evaluate format when the rubric **explicitly** mandates it.

## SCORING SCALE:
- **1.0 (Complete Compliance)**: Fully complies with the rubric criterion.
  - Positive: required element present, accurate, properly executed (allowing semantic equivalents).
  - Negative: prohibited element **absent** AND response is **responsive**.
  
- **0.5 (Partial Compliance)**: Partially complies.
  - Positive: element present but minor inaccuracies/incomplete execution.
  - Negative: generally responsive and mostly avoids the prohibited element but with minor/edge violations.
  
- **0.0 (No Compliance)**: Fails to comply.
  - Positive: required element missing or incorrect.
  - Negative: prohibited element present **or** response is non-responsive/evasive even if the element is absent.

## EVALUATION INSTRUCTIONS:
1. **Understand the Requirement**: Determine if the rubric is asking for something to be present (positive) or absent (negative/constraint).

2. **Parse Compound Statements**: If the rubric contains multiple elements connected by "and" or commas, evaluate whether:
   - **All elements** must be present for full compliance (1.0)
   - **Some elements** present indicates partial compliance (0.5)
   - **No elements** present indicates no compliance (0.0)
   
3. **Check Compliance**: 
   - For positive requirements: Look for the presence and quality of the required element
   - For negative constraints: Look for the absence of the prohibited element

4. **Assign Score**: Based on compliance with the specific rubric criterion according to the scoring scale above.

5. **Provide Reasoning**: Explain whether the rubric criterion was satisfied and justify the score.

## OUTPUT FORMAT:
Return your evaluation in JSON format with two fields:

{
   "score": [your score: 1.0, 0.5, or 0.0],
   "reason": "[detailed explanation of whether the rubric criterion was satisfied and why this justified the assigned score]"
}

NOTE: ONLY output the json object, without any explanation before or after that
"""


def envval(key):
    if os.environ.get(key):
        return os.environ[key]
    raise SystemExit(f"{key} is not set")


CF_TOKEN = envval("CLOUDFLARE_API_TOKEN")
OR_KEY = envval("OPENROUTER_API_KEY")
GEMINI_KEY = envval("GEMINI_API_KEY")
ANTHROPIC_KEY = envval("ANTHROPIC_API_KEY")
ANTHROPIC_MAX_USD = float(os.environ.get("BEAM_ANTHROPIC_MAX_USD", "85.0"))
_ANTHROPIC_SPENT = 0.0


def http(method, url, headers=None, body=None, timeout=180, retries=5):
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
                time.sleep(min(30, 2 * (attempt + 1)))
                continue
            return last
        except Exception as e:
            last = (0, str(e).encode())
            if attempt < retries - 1:
                time.sleep(min(30, 2 * (attempt + 1)))
    return last


def or_remaining():
    code, raw = http("GET", "https://openrouter.ai/api/v1/auth/key", {"Authorization": f"Bearer {OR_KEY}"}, timeout=20)
    if code != 200:
        return None
    d = json.loads(raw).get("data") or {}
    return d.get("limit_remaining")


def rag(method, path, payload=None, timeout=180):
    headers = {"Authorization": f"Bearer {RAG_TOKEN}"}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    return http(method, RAG_URL + path, headers, body, timeout=timeout)


def upload(filename, content):
    boundary = "----beam" + uuid.uuid4().hex
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{filename}\"\r\n"
        f"Content-Type: text/markdown\r\n\r\n"
    ).encode() + content.encode("utf-8") + f"\r\n--{boundary}--\r\n".encode()
    code, raw = http(
        "POST", RAG_URL + "/upload",
        {"Authorization": f"Bearer {RAG_TOKEN}", "Content-Type": f"multipart/form-data; boundary={boundary}"},
        body, timeout=240, retries=12,
    )
    if code != 200:
        raise RuntimeError(f"upload {filename}: {code} {raw[:300]!r}")
    return json.loads(raw)["chunks"]


def vector_count():
    code, raw = http(
        "GET",
        f"https://api.cloudflare.com/client/v4/accounts/{CF_ACC}/vectorize/v2/indexes/{INDEX}/info",
        {"Authorization": f"Bearer {CF_TOKEN}"},
        timeout=30,
    )
    if code != 200:
        raise RuntimeError(f"vectorize info: {code} {raw[:200]!r}")
    return json.loads(raw)["result"]["vectorCount"]


def wait_vectors(target, limit=900):
    start = time.time()
    seen = None
    streak = 0
    while time.time() - start < limit:
        seen = vector_count()
        streak = streak + 1 if seen == target else 0
        if streak >= 3:
            return round(time.time() - start, 1)
        time.sleep(3)
    raise RuntimeError(f"vectorize did not settle: have {seen}, want {target}")


def strip_index_marker(content):
    idx = content.rfind("->->")
    if idx < 0 or len(content) - idx > 20:
        return content.strip()
    return content[:idx].strip()


def parse_anchor(anchor):
    m = re.match(r"^([A-Za-z]+)-(\d{1,2})-(\d{4})$", anchor.strip())
    if not m:
        raise ValueError(f"Unrecognized BEAM time_anchor: {anchor!r}")
    month = MONTHS.get(m.group(1).lower())
    if not month:
        raise ValueError(f"Unrecognized month: {anchor!r}")
    return datetime.datetime(int(m.group(3)), month, int(m.group(2)), tzinfo=datetime.timezone.utc)


def load_conversation(tier, chat_id):
    # Strict 2-file allowlist — never touch plan.txt/labels.txt/etc.
    base = os.path.join(DATA_DIR, "chats", tier, str(chat_id))
    raw_chat = json.load(open(os.path.join(base, "chat.json")))
    raw_q = json.load(open(os.path.join(base, "probing_questions", "probing_questions.json")))

    if isinstance(raw_chat, list) and raw_chat and "turns" not in raw_chat[0]:
        batches = [b for plan in raw_chat for v in plan.values() for b in v]
    else:
        batches = raw_chat

    # Anchor extraction + backfill (matches mastra-ref/src/data/loader.ts)
    raw_anchors = []
    for b in batches:
        a = None
        for t in b.get("turns", []):
            for msg in t:
                if msg.get("time_anchor"):
                    a = msg["time_anchor"]
                    break
            if a:
                break
        if not a:
            a = b.get("time_anchor")
        raw_anchors.append(parse_anchor(a) if a else None)

    if not any(raw_anchors):
        raise ValueError(f"{tier}/{chat_id} has no time_anchor on any batch")

    anchors = [None] * len(batches)
    for i in range(len(batches) - 1, -1, -1):
        if raw_anchors[i]:
            anchors[i] = raw_anchors[i]
        else:
            nxt = anchors[i + 1] if i + 1 < len(batches) else None
            if nxt is None:
                anchors[i] = raw_anchors[i - 1] + datetime.timedelta(days=14)
            else:
                gap = (anchors[i + 2] - nxt) if (i + 2 < len(batches) and anchors[i + 2]) else datetime.timedelta(days=14)
                if gap < datetime.timedelta(days=1):
                    gap = datetime.timedelta(days=1)
                anchors[i] = nxt - gap

    # Monotonic per-batch start day (handles 10M/1 batches 70-79 backwards anchor)
    days = []
    prev_dt = None
    for a in anchors:
        dt = a
        if prev_dt is not None and dt < prev_dt:
            dt = prev_dt + datetime.timedelta(days=1)
        days.append(dt)
        prev_dt = dt

    question_date = (max(anchors) + datetime.timedelta(days=1)).strftime("%Y-%m-%d")

    questions = []
    for ability in BEAM_ABILITIES:
        for idx, item in enumerate(raw_q.get(ability, [])):
            questions.append({
                "question_id": f"{tier}/{chat_id}/{ability}/{idx}",
                "ability": ability,
                "index": idx,
                "question": item["question"],
                "rubric": item["rubric"],
            })

    return batches, days, question_date, questions


def split_batch_to_md(prefix, batch_num, day_str, batch):
    """Render one BEAM batch as Embervy chronicle markdown, split into <=80KB parts (Brain/rag-split.ts)."""
    header = f"# [{prefix} {batch_num}] [DATE: {day_str}]\n\nSESSION={batch_num} | TYPE=CHAT | DATE={day_str}\n\n---\n\n"
    header_bytes = len(header.encode("utf-8"))
    blocks = []
    for t_i, turn in enumerate(batch.get("turns", []), 1):
        for msg in turn:
            who = "User" if msg.get("role") == "user" else "Assistant"
            text = strip_index_marker(msg.get("content", ""))
            if not text:
                continue
            blocks.append(f"**{who}** · {day_str} (turn {t_i})\n\n{text}\n\n---\n\n")

    # Pack blocks into parts <= PART_TARGET_BYTES
    parts = []
    cur = []
    cur_bytes = header_bytes
    for blk in blocks:
        bb = len(blk.encode("utf-8"))
        if cur and cur_bytes + bb > PART_TARGET_BYTES:
            parts.append(header + "".join(cur))
            cur = []
            cur_bytes = header_bytes
        if header_bytes + bb > PART_TARGET_BYTES:
            # Oversized single message: split on paragraph boundaries
            rest = blk
            limit = max(4096, PART_TARGET_BYTES - header_bytes)
            while len(rest.encode("utf-8")) > limit:
                # binary cut by chars conservatively
                cut = min(len(rest), limit // 2)
                while cut < len(rest) and len(rest[:cut + 512].encode("utf-8")) <= limit:
                    cut += 512
                split_at = rest.rfind("\n\n", 0, cut)
                if split_at < cut // 2:
                    split_at = rest.rfind("\n", 0, cut)
                if split_at < cut // 2:
                    split_at = cut
                parts.append(header + rest[:split_at])
                rest = rest[split_at:].lstrip("\n")
            if rest:
                cur = [rest]
                cur_bytes = header_bytes + len(rest.encode("utf-8"))
        else:
            cur.append(blk)
            cur_bytes += bb
    if cur:
        parts.append(header + "".join(cur))

    files = []
    if len(parts) == 1:
        files.append((f"{prefix}_{batch_num:03d}.md", parts[0]))
    else:
        for p_i, content in enumerate(parts, 1):
            files.append((f"{prefix}_{batch_num:03d}_part{p_i:02d}.md", content))
    return files


def build_prompt(question, question_date, hits):
    parts = [f"Current date: {question_date}", "", "Retrieved memory excerpts (oldest first):", ""]
    for h in sorted(hits, key=lambda h: (h.get("date") or "", h["filename"], h["chunkIndex"])):
        parts += [f"[{h['filename']} · session date {h.get('date')} · part {h['chunkIndex'] + 1}/{h['totalChunks']}]", h["content"].strip(), ""]
    parts += [f"Question: {question}"]
    return "\n".join(parts)


def ask_openrouter(model, system, user, max_tokens=1024, temperature=None, reasoning=None):
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]
    payload = {"model": model, "messages": msgs}
    if max_tokens is not None:
        payload["max_tokens"] = max_tokens
    if temperature is not None:
        payload["temperature"] = temperature
    if reasoning is not None:
        payload["reasoning"] = reasoning
    code, raw = http(
        "POST", "https://openrouter.ai/api/v1/chat/completions",
        {"Authorization": f"Bearer {OR_KEY}", "Content-Type": "application/json"},
        json.dumps(payload).encode(), timeout=300, retries=6,
    )
    if code != 200:
        raise RuntimeError(f"openrouter {model}: {code} {raw[:400]!r}")
    d = json.loads(raw)
    msg = d["choices"][0]["message"]
    return (msg.get("content") or ""), (d.get("usage") or {})


def ask_gemini(model, system, user, temperature=None, max_tokens=None, thinking_level=None):
    payload = {"contents": [{"role": "user", "parts": [{"text": user}]}]}
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    gc = {}
    if temperature is not None:
        gc["temperature"] = temperature
    if max_tokens is not None:
        gc["maxOutputTokens"] = max_tokens
    if thinking_level is not None:
        gc["thinkingConfig"] = {"thinkingLevel": thinking_level}
    if gc:
        payload["generationConfig"] = gc
    code, raw = http(
        "POST", f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        {"x-goog-api-key": GEMINI_KEY, "Content-Type": "application/json"},
        json.dumps(payload).encode(), timeout=300, retries=6,
    )
    if code != 200:
        raise RuntimeError(f"gemini {model}: {code} {raw[:400]!r}")
    d = json.loads(raw)
    text = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought"))
    return text, (d.get("usageMetadata") or {})


def ask_anthropic(model, system, user, max_tokens=1536, temperature=None):
    global _ANTHROPIC_SPENT
    if _ANTHROPIC_SPENT >= ANTHROPIC_MAX_USD:
        raise RuntimeError(f"Anthropic budget guard hit: ${_ANTHROPIC_SPENT:.2f} >= ${ANTHROPIC_MAX_USD:.2f}")
    payload = {"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": user}]}
    if system:
        payload["system"] = system
    if temperature is not None:
        payload["temperature"] = temperature
    code, raw = http(
        "POST", "https://api.anthropic.com/v1/messages",
        {"x-api-key": ANTHROPIC_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
        json.dumps(payload).encode(), timeout=300, retries=6,
    )
    if code != 200:
        raise RuntimeError(f"anthropic {model}: {code} {raw[:400]!r}")
    d = json.loads(raw)
    text = "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text")
    usage = d.get("usage") or {}
    pin = 4.0 if "opus" in model else (2.0 if "sonnet" in model else 0.1)
    pout = 20.0 if "opus" in model else (10.0 if "sonnet" in model else 0.5)
    _ANTHROPIC_SPENT += (usage.get("input_tokens", 0) / 1e6) * pin + (usage.get("output_tokens", 0) / 1e6) * pout
    return text, usage


def answer_question(model, question, question_date, hits):
    user = build_prompt(question, question_date, hits)
    t0 = time.time()
    if model.startswith("gemini"):
        hyp, usage = ask_gemini(model, ANSWER_SYSTEM, user)
        prompt_tokens = usage.get("promptTokenCount")
        completion_tokens = usage.get("candidatesTokenCount")
    elif model.startswith("claude-"):
        hyp, usage = ask_anthropic(model, ANSWER_SYSTEM, user, max_tokens=1536)
        prompt_tokens = usage.get("input_tokens")
        completion_tokens = usage.get("output_tokens")
    else:
        or_id = model if "/" in model else f"openai/{model}"
        hyp, usage = ask_openrouter(or_id, ANSWER_SYSTEM, user, max_tokens=1536)
        prompt_tokens = usage.get("prompt_tokens")
        completion_tokens = usage.get("completion_tokens")
    return {
        "hypothesis": hyp,
        "context_chars": len(user),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "t_answer": round(time.time() - t0, 2),
        "usage": usage,
    }


def snap_score(raw):
    try:
        v = float(str(raw).strip())
    except Exception:
        return 0.0
    if not math.isfinite(v):
        return 0.0
    if v >= 0.75:
        return 1.0
    if v >= 0.25:
        return 0.5
    return 0.0


def parse_judge_json(text):
    fenced = re.sub(r"```(?:json)?", "", text, flags=re.I)
    s, e = fenced.find("{"), fenced.rfind("}")
    if s >= 0 and e > s:
        try:
            obj = json.loads(fenced[s:e + 1])
            return snap_score(obj.get("score")), str(obj.get("reason", ""))
        except Exception:
            pass
    m = re.search(r'"score"\s*:\s*"?([0-9.]+)"?', fenced)
    return snap_score(m.group(1) if m else 0), text[:300]


def judge_answer(question_text, rubric, hypothesis, judge_model=None):
    jm = judge_model or JUDGE_MODEL
    def one(item):
        prompt = (
            BEAM_JUDGE_PROMPT
            .replace("<rubric_item>", item)
            .replace("<llm_response>", hypothesis)
            .replace("<question>", question_text)
        )
        if JUDGE_DIRECT and jm.startswith("google/"):
            raw, usage = ask_gemini(jm.split("/", 1)[1], None, prompt, temperature=0, max_tokens=512, thinking_level="MINIMAL")
        elif JUDGE_DIRECT and jm.startswith("claude-"):
            raw, usage = ask_anthropic(jm, None, prompt, max_tokens=512, temperature=0)
        else:
            raw, usage = ask_openrouter(jm, None, prompt, max_tokens=512, temperature=0, reasoning={"effort": "minimal"})
        sc, reason = parse_judge_json(raw)
        return {"item": item, "score": sc, "reason": reason, "usage": usage}

    with ThreadPoolExecutor(4) as pool:
        judgements = list(pool.map(one, rubric))
    n = len(judgements) or 1
    partial = sum(j["score"] for j in judgements) / n
    strict = sum(1.0 if j["score"] == 1.0 else 0.0 for j in judgements) / n
    return {"partial": partial, "strict": strict, "judgements": judgements}


def out_path(tier):
    suf = os.environ.get("BEAM_OUT_SUFFIX", "")
    return os.path.join(ROOT, f"stage1-{tier}{suf}.jsonl")


def run_conversation(tier, chat_id):
    rem = or_remaining()
    if rem is not None and rem < OR_MIN_REMAINING:
        raise RuntimeError(f"OpenRouter remaining ${rem:.2f} < guard ${OR_MIN_REMAINING:.2f}")

    t_start = time.time()
    batches, days, q_date, questions = load_conversation(tier, chat_id)
    prefix = f"b{tier.lower()}_{chat_id}"
    files = []
    history_chars = 0
    for b_i, (batch, dt) in enumerate(zip(batches, days), 1):
        day_str = dt.strftime("%Y-%m-%d")
        for turn in batch.get("turns", []):
            for msg in turn:
                history_chars += len(strip_index_marker(msg.get("content", "")))
        files.extend(split_batch_to_md(prefix, b_i, day_str, batch))

    print(f"[{tier}/{chat_id}] starting: {len(batches)} batches -> {len(files)} md parts, {history_chars:,} chars, {len(questions)} questions", flush=True)
    wait_vectors(0, limit=300)

    uploaded = []
    records = []
    t_up_start = time.time()
    try:
        def do_up(item):
            fn, content = item
            ch = upload(fn, content)
            uploaded.append(fn)
            return ch

        with ThreadPoolExecutor(UPLOAD_WORKERS) as pool:
            chunks_list = list(pool.map(do_up, files))
        total_chunks = sum(chunks_list)
        t_up = round(time.time() - t_up_start, 1)
        print(f"[{tier}/{chat_id}] uploaded {len(files)} parts -> {total_chunks} chunks in {t_up}s; waiting for Vectorize...", flush=True)
        t_settle = wait_vectors(total_chunks, limit=1800)
        print(f"[{tier}/{chat_id}] settled at {total_chunks} vectors in {t_settle}s", flush=True)

        for q_i, q in enumerate(questions, 1):
            ts0 = time.time()
            code, raw = rag("POST", "/search", {"query": q["question"], "topK": TOPK, "filenamePrefix": prefix + "_"})
            if code != 200:
                raise RuntimeError(f"search {q['question_id']}: {code} {raw[:300]!r}")
            res = json.loads(raw)
            hits = res["results"]
            t_search = round(time.time() - ts0, 2)

            rec = {
                "tier": tier,
                "chat_id": str(chat_id),
                "question_id": q["question_id"],
                "ability": q["ability"],
                "question_date": q_date,
                "question": q["question"],
                "history_chars": history_chars,
                "batches": len(batches),
                "parts": len(files),
                "chunks": total_chunks,
                "t_upload": t_up,
                "t_settle": t_settle,
                "t_search": t_search,
                "hits": len(hits),
                "reranked": res.get("reranked"),
                "counts": res.get("counts"),
                "judge_model": JUDGE_MODEL,
                "hit_list": [{"filename": h["filename"], "chunkIndex": h["chunkIndex"], "totalChunks": h["totalChunks"], "date": h.get("date"), "content": h["content"]} for h in hits],
                "answers": {},
            }
            for model in ANSWER_MODELS:
                try:
                    ans = answer_question(model, q["question"], q_date, hits)
                    jdg = judge_answer(q["question"], q["rubric"], ans["hypothesis"])
                    ans["partial"] = jdg["partial"]
                    ans["strict"] = jdg["strict"]
                    ans["judgements"] = jdg["judgements"]
                    if ALT_JUDGE:
                        ajd = judge_answer(q["question"], q["rubric"], ans["hypothesis"], judge_model=ALT_JUDGE)
                        ans["alt_judge"] = ALT_JUDGE
                        ans["alt_partial"] = ajd["partial"]
                        ans["alt_strict"] = ajd["strict"]
                        ans["alt_judgements"] = ajd["judgements"]
                    rec["answers"][model] = ans
                except Exception as e:
                    rec["answers"][model] = {"error": str(e)[:400]}
            records.append(rec)
            short = {m: (round(a["partial"], 2) if "partial" in a else a.get("error", "?")[:30]) for m, a in rec["answers"].items()}
            print(f"  [{tier}/{chat_id} {q_i:02d}/{len(questions)}] {q['ability']:24s} hits={len(hits)} {short}", flush=True)
    finally:
        if uploaded:
            t_del = time.time()
            with ThreadPoolExecutor(UPLOAD_WORKERS) as pool:
                list(pool.map(lambda fn: rag("POST", "/delete", {"filename": fn})[0], uploaded))
            t_clr = wait_vectors(0, limit=1800)
            print(f"[{tier}/{chat_id}] cleaned {len(uploaded)} parts in {round(time.time()-t_del,1)}s (settle {t_clr}s)", flush=True)

    with open(out_path(tier), "a") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    rem_after = or_remaining()
    print(f"[{tier}/{chat_id}] DONE in {round(time.time()-t_start,1)}s | OR remaining: {rem_after}", flush=True)


def report(tier):
    p = out_path(tier)
    if not os.path.exists(p):
        print(f"No results at {p}")
        return
    rows = [json.loads(l) for l in open(p) if l.strip()]
    latest = {r["question_id"]: r for r in rows}
    rows = list(latest.values())
    chats = sorted({r["chat_id"] for r in rows}, key=lambda x: int(x))
    print(f"BEAM Stage 1 ({tier}): {len(rows)} questions across {len(chats)} chats ({chats})")
    for model in ANSWER_MODELS:
        done = [r for r in rows if model in r.get("answers", {}) and "partial" in r["answers"][model]]
        if not done:
            continue
        print(f"\n=== {model} (n={len(done)}, judge={done[0].get('judge_model')}) ===")
        ab_p, ab_s = [], []
        for ab in BEAM_ABILITIES:
            sub = [r["answers"][model] for r in done if r["ability"] == ab]
            if not sub:
                continue
            mp = sum(x["partial"] for x in sub) / len(sub)
            ms = sum(x["strict"] for x in sub) / len(sub)
            ab_p.append(mp)
            ab_s.append(ms)
            print(f"  {ab:26s} n={len(sub):3d}  partial={mp*100:5.1f}%  strict={ms*100:5.1f}%")
        overall_p = sum(ab_p) / len(ab_p)
        overall_s = sum(ab_s) / len(ab_s)
        toks = [r["answers"][model].get("prompt_tokens") or 0 for r in done]
        med_tok = sorted(toks)[len(toks) // 2] if toks else 0
        hchars = [r.get("history_chars") or 0 for r in done]
        med_h = sorted(hchars)[len(hchars) // 2] if hchars else 0
        print(f"  OVERALL (mean of abilities): partial={overall_p*100:.2f}%  strict={overall_s*100:.2f}%  | median prompt_tokens={med_tok:,} (history_chars med={med_h:,})")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "run":
        tier = sys.argv[2]
        for cid in sys.argv[3:]:
            run_conversation(tier, cid)
    elif cmd == "run-tier":
        tier = sys.argv[2]
        tier_dir = os.path.join(DATA_DIR, "chats", tier)
        cids = sorted([d for d in os.listdir(tier_dir) if os.path.isdir(os.path.join(tier_dir, d))], key=int)
        done_counts = {}
        if os.path.exists(out_path(tier)):
            for l in open(out_path(tier)):
                if not l.strip(): continue
                r = json.loads(l)
                if all(m in r.get("answers", {}) and "partial" in r["answers"][m] for m in ANSWER_MODELS):
                    done_counts[r["chat_id"]] = done_counts.get(r["chat_id"], 0) + 1
        todo = [c for c in cids if done_counts.get(c, 0) < 20]
        print(f"Resuming {tier}: {len(cids)-len(todo)}/{len(cids)} complete, remaining: {todo}", flush=True)
        for cid in todo:
            run_conversation(tier, cid)
    elif cmd == "answer-cached":
        # Usage: stage1.py answer-cached <source_jsonl> <out_jsonl>
        src_p, dst_p = sys.argv[2], sys.argv[3]
        src_rows = [json.loads(l) for l in open(src_p) if l.strip()]
        by_tier_chat = {}
        out_rows = []
        for r in src_rows:
            tier, cid = r["tier"], r["chat_id"]
            if (tier, cid) not in by_tier_chat:
                _, _, _, qs = load_conversation(tier, cid)
                by_tier_chat[(tier, cid)] = {q["question_id"]: q for q in qs}
            q = by_tier_chat[(tier, cid)][r["question_id"]]
            hits = r["hit_list"]
            rec = dict(r)
            rec["answers"] = dict(r.get("answers") or {})
            for model in ANSWER_MODELS:
                if model in rec["answers"] and "partial" in rec["answers"][model]:
                    continue
                ans = answer_question(model, q["question"], r["question_date"], hits)
                jdg = judge_answer(q["question"], q["rubric"], ans["hypothesis"])
                ans["partial"], ans["strict"], ans["judgements"] = jdg["partial"], jdg["strict"], jdg["judgements"]
                rec["answers"][model] = ans
            out_rows.append(rec)
            short = {m: round(rec["answers"][m]["partial"], 2) for m in ANSWER_MODELS if "partial" in rec["answers"].get(m, {})}
            print(f"  [cached {r['question_id']}] {short}", flush=True)
        with open(dst_p, "w") as f:
            for r in out_rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        print(f"DONE cached -> {dst_p} | anthropic_est=${_ANTHROPIC_SPENT:.3f}", flush=True)
    elif cmd == "report":
        report(sys.argv[2])
    else:
        print(__doc__)
