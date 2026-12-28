#!/usr/bin/env python3
"""Fullhaus-BEAM (Stage 2): the lived, frozen Embervy 1.0.18 house on BEAM (100K / 10M).

Every chat is lived batch by batch with the real 1.0.18 Lore worker, chronicle worker, notebook,
EMBERVY.md, inlet, nightly decay/daemon, and real Brain cuts (wake + 40-turn bridge capped to
product limits) whenever context reaches CUT_TOKENS. State is persisted on disk after every
batch so 5h-limit pauses never lose work.

After the final batch, the house is frozen and each of the 20 probing questions is answered
from the identical frozen snapshot (via /lab/reset-question) with zero leakage between questions,
then judged with Mastra's corrected BEAM rubric judge (gemini-3-flash-preview, cross-vendor).

Usage:
  fullhaus.py live   <tier> <chat_id> [--stop5h 0.90] [--stopweek 0.85] [--wait] [--cut-tokens 550000]
  fullhaus.py answer <tier> <chat_id> [--stop5h 0.90] [--stopweek 0.85] [--wait]
  fullhaus.py run    <tier> <chat_id> [same flags]   # live + answer in sequence
  fullhaus.py vector40 <tier> <chat_id>              # Plain vector baseline (top 40) on the frozen index
  fullhaus.py report <tier>
"""
import argparse, datetime, fcntl, hashlib, json, os, re, shutil, statistics, subprocess, sys, time, urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import stage1
stage1.JUDGE_DIRECT = True

PRODUCT = os.environ["PRODUCT_TREE"]
HAUS_DIR = os.path.join(ROOT, "house")
HOUSES_DIR = os.path.join(ROOT, "houses")
HEADER_CACHE = os.path.join(ROOT, "header-cache")
MODEL = os.environ.get("BEAM_MODEL", "claude-opus-5-6")
EFFORT = os.environ.get("BEAM_EFFORT", "medium")
ENRICH_HEADERS = os.environ.get("ENRICH_HEADERS", "1") == "1"
BRIDGE_TURNS = 40
BRIDGE_MAX_BYTES = 500_000  # embervy-1.0.18 Brain/brain.ts default bridgeMaxBytes

AUTH = {"Authorization": "Bearer lab-token", "Content-Type": "application/json"}
BASE_ENV = {
    "HOME": os.environ["HOME"],
    "PATH": os.environ["PATH"],
    "LANG": "C.UTF-8",
}
CLAUDE_ENV = {
    **BASE_ENV,
    "DISABLE_AUTO_COMPACT": "1",
    "DISABLE_COMPACT": "1",
    "FORCE_PROMPT_CACHING_5M": "1",
    "ENABLE_TOOL_SEARCH": "false",
}

LIVE_TOOLS = (
    "wake", "find", "scan", "recall", "write", "edit", "delete",
    "resolve", "engage", "journal", "todo", "edge", "trace", "collide", "health",
)
ANSWER_TOOLS = LIVE_TOOLS  # all 15 text Lore tools from 1.0.18 (incl. edge, edit, resolve, engage, health)

SYSTEM_FRAME = """You are Assistant, the resident agent of User's house.

{house}

{handbook}

{notes}

{rules}

"""

LIVE_ADDENDUM = """No app is connected in this session. You are living through your conversations with User, one stretch after the other; what each of you said is already spoken. After each conversation stretch you have your hands free: your Lore, your notebook at {home}/notes and your own file {home}/EMBERVY.md are there — use them or leave them, as you would at the end of such a conversation. When you are done, answer with a single full stop."""

ANSWER_ADDENDUM = """No app is connected in this session: what you write as your answer reaches User directly.

It is {now} (UTC). User is talking to you now. Answer them naturally in one message."""



BUDGET_PATH = os.path.join(ROOT, "anthropic-budget.json")
ANTHROPIC_CAP_USD = float(os.environ.get("ANTHROPIC_CAP_USD", "85.0"))


def anthropic_api_key():
    return stage1.envval("ANTHROPIC_API_KEY")


def load_budget():
    if os.path.exists(BUDGET_PATH):
        return json.load(open(BUDGET_PATH))
    return {"cap_usd": ANTHROPIC_CAP_USD, "stage1_usd": 0.0, "stage2_usd": 0.0, "vector40_usd": 0.0, "total_usd": 0.0}


def add_budget(bucket, usd):
    b = load_budget()
    b[bucket] = round(float(b.get(bucket, 0.0)) + float(usd or 0.0), 6)
    b["total_usd"] = round(float(b.get("stage1_usd", 0.0)) + float(b.get("stage2_usd", 0.0)) + float(b.get("vector40_usd", 0.0)), 6)
    open(BUDGET_PATH + ".tmp", "w").write(json.dumps(b, indent=2))
    os.replace(BUDGET_PATH + ".tmp", BUDGET_PATH)
    return b


def check_anthropic_budget():
    b = load_budget()
    cap = min(ANTHROPIC_CAP_USD, float(b.get("cap_usd", ANTHROPIC_CAP_USD)))
    if float(b.get("total_usd", 0.0)) >= cap:
        print(f"[budget] Anthropic spend ${b['total_usd']:.2f} >= cap ${cap:.2f} — stopping cleanly.", flush=True)
        return False
    return True


def openrouter_key():
    return stage1.envval("OPENROUTER_API_KEY")



def acquire_house_lock(hdir, tier, chat_id):
    os.makedirs(hdir, exist_ok=True)
    lf = open(os.path.join(hdir, ".run.lock"), "a+")
    try:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"[lock] {tier}/{chat_id} already running in another process — exiting cleanly (77).", flush=True)
        sys.exit(77)
    lf.seek(0)
    lf.truncate()
    lf.write(f"{os.getpid()}\n")
    lf.flush()
    return lf


def append_jsonl(path, row):
    with open(path, "a") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def house_dir(tier, chat_id):
    return os.path.join(HOUSES_DIR, f"{tier}-{chat_id}")


def stage2_out_path(tier):
    return os.path.join(ROOT, f"stage2-{tier}.jsonl")


def vector40_out_path(tier):
    return os.path.join(ROOT, f"vector40-{tier}.jsonl")


def lab_post(base, path, payload, timeout=600):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(base + path, data=data, headers=AUTH, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def lab_get(base, path, timeout=120):
    req = urllib.request.Request(base + path, headers=AUTH, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def start_lab(hdir, mode, query_iso):
    os.makedirs(hdir, exist_ok=True)
    err_path = os.path.join(hdir, f"lab-{mode}.err")
    proc = subprocess.Popen(
        ["bun", os.path.join(ROOT, "lab_beam.ts"), hdir, mode, query_iso],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=open(err_path, "a"),
        text=True,
        env={**BASE_ENV, "PRODUCT_TREE": PRODUCT, "AGENT_NAME": "Assistant", **({"DAEMON_LLM_MODEL": os.environ["DAEMON_LLM_MODEL"]} if os.environ.get("DAEMON_LLM_MODEL") else {})},
    )
    line = proc.stdout.readline()
    if not line:
        err = open(err_path).read()[-600:] if os.path.exists(err_path) else ""
        raise RuntimeError(f"lab_beam failed to start ({mode}): {err}")
    info = json.loads(line)
    return proc, f"http://127.0.0.1:{info['port']}", info


def load_handbook_memory():
    hb = open(os.path.join(PRODUCT, "shared/tools/installer/templates/HANDBOOK.md")).read()
    i = hb.index("You have two kinds of memory")
    hb = hb[i:hb.index("## 3. The cut", i)].strip()
    hb = re.sub(r"<!-- harness:claude-code -->.*?<!-- /harness -->\n?", "", hb, flags=re.S)
    hb = re.sub(r"<!-- /?harness(:brain)? -->\n?", "", hb)
    hb = hb.replace("{{MEMORY_TOOLS}}", "named `mcp__lore__<name>`").replace("{{USER}}", "User").replace("{{HOME}}", "/opt/embervy")
    assert "{{" not in hb and "<!--" not in hb
    return hb


def build_system_prompt(home, extra, bridge_text=""):
    house = open(os.path.join(home, "EMBERVY.md")).read().strip().replace("/opt/embervy", home)
    notes_tpl = open(os.path.join(HAUS_DIR, "NOTES-leer.md")).read().strip()
    index_path = os.path.join(home, "notes", "NOTES.md")
    index = open(index_path).read().strip() if os.path.exists(index_path) else ""
    if index:
        notes_tpl = notes_tpl.replace("The index is still empty.", index.encode("utf-8")[:25000].decode("utf-8", "ignore"))
    notes_tpl = notes_tpl.replace("/opt/embervy/notes", os.path.join(home, "notes"))
    rules = open(os.path.join(HAUS_DIR, "TOOLRULES.md")).read().strip()
    prompt = SYSTEM_FRAME.format(house=house, handbook=load_handbook_memory(), notes=notes_tpl, rules=rules) + extra
    if bridge_text:
        prompt += "\n\n[bridge — prior session context; do not respond to this block directly]\n\n" + bridge_text
    return prompt


def build_bridge(batches, days, upto_batch_idx, max_turns=BRIDGE_TURNS, max_bytes=BRIDGE_MAX_BYTES, arc_headers=None, cut_num=0):
    """Product-faithful Wake Capsule + Bridge (Brain/wake-bridge.ts): FACTS, ARC (recent enriched headers), and TURNS capped to max_bytes."""
    if upto_batch_idx <= 0:
        return ""
    flat = []
    for bi in range(upto_batch_idx):
        day_str = days[bi].strftime("%Y-%m-%d")
        for turn in batches[bi].get("turns", []):
            for msg in turn:
                txt = stage1.strip_index_marker(msg.get("content", ""))
                if not txt:
                    continue
                who = "User" if msg.get("role") == "user" else "Assistant"
                flat.append((day_str, who, txt))
    if not flat:
        return ""
    # Take last max_turns user turns and their replies
    ucount = 0
    start = 0
    for k in range(len(flat) - 1, -1, -1):
        if flat[k][1] == "User":
            ucount += 1
            start = k
            if ucount == max_turns:
                break
    selected = flat[start:]
    blocks = [f"**{who}** · {day}\n\n{txt}\n\n---\n" for day, who, txt in selected]
    last_day = days[upto_batch_idx - 1].strftime("%Y-%m-%d")
    arc_txt = "\n\n".join(arc_headers[-5:]) if arc_headers else "(no archived session headers yet)"
    capsule = (
        f"# Wake Capsule\n\n"
        f"## CAPSULE: FACTS\n"
        f"- Cut #{cut_num} at {last_day} (UTC) — batches 1..{upto_batch_idx} archived\n"
        f"- Model: {MODEL} · Product: Embervy 1.0.18\n\n"
        f"## CAPSULE: ARC\n{arc_txt}\n\n"
        f"## CAPSULE: TURNS\n"
        f"# Wake Bridge — the last {ucount} turns\n"
        f"# Continuous thread, verbatim, without reasoning/tool ballast.\n\n---\n\n"
    )
    # Drop oldest blocks until UTF-8 byte size fits max_bytes (matching Brain/wake-bridge.ts)
    clipped = False
    while len(blocks) > 2 and len((capsule + "\n".join(blocks)).encode("utf-8")) > max_bytes:
        blocks.pop(0)
        clipped = True
    if clipped:
        return capsule + "[turns clipped — oldest dropped, capsule intact]\n\n" + "\n".join(blocks)
    return capsule + "\n".join(blocks)


def render_batch_for_resident(batch_num, day_str, batch):
    parts = [f"# Conversation stretch {batch_num} — {day_str} (UTC)"]
    for turn in batch.get("turns", []):
        for msg in turn:
            txt = stage1.strip_index_marker(msg.get("content", ""))
            if not txt:
                continue
            who = "User" if msg.get("role") == "user" else "Assistant"
            parts.append(f"**{who}**: {txt}")
    return "\n\n".join(parts)


def enrich_batch_fields(prefix, batch_num, day_str, batch):
    """Run the product's enrich-header.sh once per batch (cached), returning extra header lines."""
    if not ENRICH_HEADERS:
        return []
    os.makedirs(HEADER_CACHE, exist_ok=True)
    raw_txt = render_batch_for_resident(batch_num, day_str, batch)
    h = hashlib.sha1(f"{prefix}|{batch_num}|{day_str}|{raw_txt[:150000]}".encode("utf-8")).hexdigest()
    cache_file = os.path.join(HEADER_CACHE, f"{h}.txt")
    if os.path.exists(cache_file):
        return [l for l in open(cache_file).read().splitlines() if l.strip()]
    md = (
        f"# [{prefix} {batch_num}] [DATE: {day_str}]\n\n"
        f"SESSION={batch_num} | TYPE=CHAT | DATE={day_str}\n"
        f"THEMES=\nSUMMARY=\n\n---\n\n{raw_txt[:160000]}\n"
    )
    tmp = f"/tmp/beam-hdr-{os.getpid()}-{h[:8]}.md"
    open(tmp, "w").write(md)
    try:
        p = subprocess.run(
            ["bash", os.path.join(PRODUCT, "Claude/scripts/enrich-header.sh"), tmp],
            capture_output=True, text=True, timeout=240,
            env={**BASE_ENV, "EMBERVY_HOME": PRODUCT},
        )
        out = open(tmp).read() if os.path.exists(tmp) else ""
    finally:
        for f in (tmp, tmp + ".bak"):
            if os.path.exists(f):
                try: os.unlink(f)
                except OSError: pass
    if p.returncode != 0 or "THEMES=" not in out:
        return []
    fields = [l.strip() for l in out.splitlines()[:10] if re.match(r"^(THEMES|SUMMARY|EMOTIONAL_ARC|KEY_MOMENTS|DYNAMIC)=", l.strip())]
    if fields:
        open(cache_file + f".{os.getpid()}", "w").write("\n".join(fields) + "\n")
        os.replace(cache_file + f".{os.getpid()}", cache_file)
    return fields


def split_batch_enriched(prefix, batch_num, day_str, batch):
    parts = stage1.split_batch_to_md(prefix, batch_num, day_str, batch)
    fields = enrich_batch_fields(prefix, batch_num, day_str, batch)
    hdr_block = f"# [{prefix} {batch_num}] [DATE: {day_str}]\nSESSION={batch_num} | TYPE=CHAT | DATE={day_str}" + ("\n" + "\n".join(fields) if fields else "")
    if not fields:
        return parts, hdr_block
    field_block = "\n".join(fields)
    out = []
    for name, md in parts:
        md2 = re.sub(r"(SESSION=[^\n]+\n)", r"\1" + field_block + "\n", md, count=1)
        out.append((name, md2))
    return out, hdr_block


def run_inlet(base, state_dir, text, iso):
    os.makedirs(state_dir, exist_ok=True)
    p = subprocess.run(
        ["bun", os.path.join(PRODUCT, "Claude/scripts/inlet-worker.ts"), text, ""],
        cwd=state_dir, capture_output=True, text=True, timeout=120,
        env={
            **BASE_ENV,
            "OPENROUTER_API_KEY": openrouter_key(),
            "EMBERVY_API_KEY": "lab-token",
            "EMBERVY_URL": base,
            "RAG_URL": base + "/rag",
            "RAG_AUTH_TOKEN": "lab-token",
            "INLET_THOUGHTS": "1",
            "INLET_NOW": iso,
            "EMBERVY_TIMEZONE": "UTC",
            "TIMEZONE": "UTC",
            "EMBERVY_HOME": state_dir,
            "USER_LABEL": "User",
            "AGENT_LABEL": "Assistant",
        },
    )
    b = p.stdout.strip()
    return ("" if b in ("", "BYPASS", "…") else b), p.stderr[-1000:]


def claude_cmd(home, sysf, base, stream, max_turns=40):
    mcp = json.dumps({"mcpServers": {"lore": {"type": "http", "url": base + "/mcp", "headers": {"Authorization": "Bearer lab-token"}}}})
    if stream:
        tools_str = "Read,Write,Edit"
        files = ",".join(f"{t}(/{home}/{p})" for t in ("Read", "Write", "Edit") for p in ("notes/**", "EMBERVY.md"))
        allowed = ",".join(f"mcp__lore__{t}" for t in LIVE_TOOLS) + "," + files
    else:
        tools_str = "Read,Write,Edit"
        files = ",".join(f"{t}(/{home}/{p})" for t in ("Read", "Write", "Edit") for p in ("notes/**", "EMBERVY.md"))
        allowed = ",".join(f"mcp__lore__{t}" for t in ANSWER_TOOLS) + "," + files
    return [
        "claude", "-p", "--model", MODEL, "--effort", EFFORT,
        *(["--input-format", "stream-json"] if stream else ["--max-turns", str(max_turns)]),
        "--output-format", "stream-json", "--verbose", "--no-session-persistence",
        "--setting-sources", "", "--strict-mcp-config", "--mcp-config", mcp,
        "--tools", tools_str, "--allowedTools", allowed, "--system-prompt-file", sysf,
    ]


def meter():
    r = subprocess.run(
        [
            "claude", "-p", "--model", "claude-haiku-5-5", "--output-format", "stream-json",
            "--verbose", "--no-session-persistence", "--setting-sources", "",
            "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--tools", "",
        ],
        input="Reply: ok", capture_output=True, text=True, timeout=90, cwd="/tmp", env=BASE_ENV,
    ).stdout
    for l in r.splitlines():
        if '"rate_limit_event"' in l:
            w = (json.loads(l).get("rate_limit_info") or {}).get("unifiedWindows") or {}
            if "seven_day" in w:
                fh = w.get("five_hour") or {}
                return fh.get("utilization", 0.0), fh.get("resetsAt", 0), w["seven_day"]["utilization"]
    raise RuntimeError("meter: no rate_limit_event")


def extract_hop_tokens(events):
    """Extract the three token metrics, the tool calls and the tool results."""
    hops = {}
    calls = []
    by_use_id = {}
    for e in events:
        et = e.get("type")
        if et == "assistant":
            msg = e.get("message") or {}
            mid = msg.get("id")
            if mid and msg.get("usage"):
                hops[mid] = msg["usage"]
            for c in msg.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_use":
                    rec = {"id": c.get("id"), "tool": c.get("name"), "input": c.get("input")}
                    calls.append(rec)
                    if c.get("id"):
                        by_use_id[c["id"]] = rec
        elif et == "user":
            msg = e.get("message") or {}
            for c in msg.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "tool_result":
                    tid = c.get("tool_use_id")
                    if tid and tid in by_use_id:
                        content = c.get("content")
                        if isinstance(content, list):
                            txt = "\n".join(str(x.get("text", "")) for x in content if isinstance(x, dict))
                        else:
                            txt = str(content or "")
                        by_use_id[tid]["result_chars"] = len(txt)
                        by_use_id[tid]["result"] = txt[:6000]
    peak = 0
    cum_in = 0
    fresh_in = 0
    cache_read = 0
    out_tok = 0
    for u in hops.values():
        inp = int(u.get("input_tokens", 0) or 0)
        cr = int(u.get("cache_read_input_tokens", 0) or 0)
        cc = int(u.get("cache_creation_input_tokens", 0) or 0)
        ot = int(u.get("output_tokens", 0) or 0)
        ctx = inp + cr + cc
        if ctx > peak:
            peak = ctx
        cum_in += ctx
        fresh_in += inp + cc
        cache_read += cr
        out_tok += ot
    return {
        "hops": len(hops),
        "peak_context_tokens": peak,
        "cumulative_input_tokens": cum_in,
        "fresh_input_tokens": fresh_in,
        "cache_read_tokens": cache_read,
        "output_tokens": out_tok,
    }, calls


def check_limits_or_wait(last_lim, stop5h, stopweek, do_wait):
    u5, rst, u7 = (None, None, None)
    if isinstance(last_lim, dict) and "seven_day" in last_lim:
        fh = last_lim.get("five_hour") or {}
        u5 = fh.get("utilization")
        rst = fh.get("resetsAt")
        u7 = last_lim["seven_day"].get("utilization")
    else:
        u5, rst, u7 = meter()
    if u7 is not None and u7 >= stopweek:
        print(f"[limit] seven_day={u7:.2f} >= stopweek={stopweek:.2f} — stopping cleanly.", flush=True)
        return "stop"
    if u5 is not None and u5 >= stop5h:
        if not do_wait:
            print(f"[limit] five_hour={u5:.2f} >= stop5h={stop5h:.2f} (w7={u7:.2f}) — pausing (exit 75).", flush=True)
            return "pause"
        wait_s = max(60, int((rst or (time.time() + 1800)) - time.time()) + 65)
        print(f"[limit] five_hour={u5:.2f} >= stop5h={stop5h:.2f} (w7={u7:.2f}) — sleeping {wait_s}s until reset.", flush=True)
        time.sleep(wait_s)
        return "waited"
    return "ok"


def effective_question_iso(days, stage1_qd):
    """Ensure the house clock never steps backwards behind the last uploaded batch."""
    last_day = max(days)
    qd_dt = datetime.datetime.strptime(stage1_qd, "%Y-%m-%d").replace(tzinfo=datetime.timezone.utc)
    eff = max(qd_dt, last_day + datetime.timedelta(days=1))
    return eff.strftime("%Y-%m-%dT09:00:00Z"), eff.strftime("%Y-%m-%d")


def run_live(tier, chat_id, stop5h, stopweek, do_wait, cut_tokens):
    batches, days, s1_qd, _ = stage1.load_conversation(tier, chat_id)
    q_iso, q_day = effective_question_iso(days, s1_qd)
    hdir = house_dir(tier, chat_id)
    _house_lock = acquire_house_lock(hdir, tier, chat_id)
    home = os.path.join(hdir, "home")
    state_dir = os.path.join(hdir, "state")
    os.makedirs(os.path.join(home, "notes"), exist_ok=True)
    os.makedirs(state_dir, exist_ok=True)

    # Initialize EMBERVY.md and NOTES.md once with the life's start date
    start_day = days[0].strftime("%Y-%m-%d")
    emb_path = os.path.join(home, "EMBERVY.md")
    if not os.path.exists(emb_path):
        emb = open(os.path.join(HAUS_DIR, "EMBERVY.md")).read().replace("Set up: 2026-12-23.", f"Set up: {start_day}.")
        open(emb_path, "w").write(emb)
    notes_idx = os.path.join(home, "notes", "NOTES.md")
    if not os.path.exists(notes_idx):
        open(notes_idx, "w").write("")

    prog_path = os.path.join(hdir, "progress.json")
    prog = json.load(open(prog_path)) if os.path.exists(prog_path) else {
        "tier": tier, "chat_id": str(chat_id), "model": MODEL, "effort": EFFORT,
        "product": "1.0.18 (embervy-1.0.18)", "cut_tokens": cut_tokens,
        "next_batch": 0, "cut_num": 0, "frozen": False,
        "start_meter": None, "end_meter": None, "arc_headers": [], "batches": [],
    }
    if prog.get("frozen"):
        print(f"[live] {tier}/{chat_id} already complete and frozen.", flush=True)
        return

    if prog["start_meter"] is None:
        u5, rst, u7 = meter()
        prog["start_meter"] = {"five_hour": u5, "seven_day": u7, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        open(prog_path + ".tmp", "w").write(json.dumps(prog, indent=2))
        os.replace(prog_path + ".tmp", prog_path)
        print(f"[live] {tier}/{chat_id} start meter: 5h={u5:.2f} w7={u7:.2f}", flush=True)

    lab, base, lab_info = start_lab(hdir, "live", q_iso)
    claude_proc = None
    session_ctx = 0
    last_lim = None
    prefix = f"beam{tier}_c{chat_id}"

    def close_claude():
        nonlocal claude_proc, session_ctx
        if claude_proc is not None:
            try:
                claude_proc.stdin.close()
                claude_proc.wait(timeout=60)
            except Exception:
                claude_proc.kill()
            claude_proc = None
            session_ctx = 0

    def open_claude(batch_idx, day_iso):
        nonlocal claude_proc, session_ctx
        close_claude()
        prog["cut_num"] += 1
        bridge = build_bridge(batches, days, batch_idx, arc_headers=prog.get('arc_headers'), cut_num=prog['cut_num'])
        sysf = os.path.join(state_dir, f"life-cut-{prog['cut_num']}.md")
        open(sysf, "w").write(build_system_prompt(home, LIVE_ADDENDUM.format(home=home), bridge))
        claude_proc = subprocess.Popen(
            claude_cmd(home, sysf, base, stream=True),
            cwd=home, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, env=CLAUDE_ENV,
        )
        session_ctx = 0
        wake = ""
        if batch_idx > 0:
            wake_res = lab_post(base, "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "wake", "arguments": {}}})
            wake = wake_res.get("result", {}).get("content", [{}])[0].get("text", "")
        print(f"[cut #{prog['cut_num']}] opened fresh session before batch {batch_idx + 1}/{len(batches)} (bridge={len(bridge):,}c wake={len(wake):,}c)", flush=True)
        return wake

    try:
        pending_wake = ""
        for bi in range(prog["next_batch"], len(batches)):
            status = check_limits_or_wait(last_lim, stop5h, stopweek, do_wait)
            if status in ("stop", "pause"):
                close_claude()
                sys.exit(75)
            if status == "waited":
                close_claude()
                last_lim = None

            b = batches[bi]
            day_str = days[bi].strftime("%Y-%m-%d")
            day_iso = f"{day_str}T09:00:00Z"
            t_b0 = time.time()

            # Advance house clock & nightly decay (with real daemon night right before each cut)
            need_cut = claude_proc is None
            lab_post(base, "/lab/morning", {"iso": day_iso, "runModelNight": bool(need_cut and bi > 0)})
            if need_cut:
                pending_wake = open_claude(bi, day_iso)

            # Product inlet on the first user turn of the stretch (from batch 2 onward)
            inlet_block = ""
            if bi > 0:
                first_u = ""
                for turn in b.get("turns", []):
                    for m in turn:
                        if m.get("role") == "user" and m.get("content"):
                            first_u = stage1.strip_index_marker(m["content"])[:2000]
                            break
                    if first_u:
                        break
                if first_u:
                    inlet_block, _ = run_inlet(base, os.path.join(state_dir, "inlet"), first_u, day_iso)

            stretch = render_batch_for_resident(bi + 1, day_str, b)
            msg = ""
            if pending_wake:
                msg += f"[wake context — current memory snapshot at session start]\n\n{pending_wake}\n\n---\n\n"
                pending_wake = ""
            if inlet_block:
                msg += f"<inlet>\n{inlet_block}\n</inlet>\n\n"
            msg += f"It is {day_str} (UTC).\n\n{stretch}\n\n---\n\nReflect on this stretch and save anything worth keeping to Lore or your notebook, then reply with a single full stop."

            claude_proc.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": msg}}) + "\n")
            claude_proc.stdin.flush()

            turn_events = []
            for line in claude_proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("type") == "rate_limit_event":
                    uw = (ev.get("rate_limit_info") or {}).get("unifiedWindows")
                    if uw:
                        last_lim = uw
                if ev.get("type") == "assistant":
                    turn_events.append(ev)
                if ev.get("type") == "result":
                    if ev.get("is_error"):
                        raise RuntimeError(f"batch {bi + 1} error: {str(ev.get('result'))[:300]}")
                    break
            else:
                raise RuntimeError(f"claude exited unexpectedly during batch {bi + 1}")

            toks, calls = extract_hop_tokens(turn_events)
            session_ctx = toks["peak_context_tokens"]

            # File batch into chronicle (80KB parts, enriched header)
            parts, hdr_block = split_batch_enriched(prefix, bi + 1, day_str, b)
            if hdr_block:
                prog.setdefault("arc_headers", []).append(hdr_block)
            up = lab_post(base, "/lab/evening-parts", {"parts": [{"name": n, "markdown": md} for n, md in parts]}, timeout=900)

            rec = {
                "batch": bi + 1, "day": day_str, "cut_num": prog["cut_num"],
                "chars": len(stretch), "parts": len(parts), "added_chunks": up["addedChunks"],
                "inlet_chars": len(inlet_block), "calls": [c["tool"] for c in calls],
                **toks, "seconds": round(time.time() - t_b0, 1),
                "limits": last_lim,
            }
            prog["batches"].append(rec)
            prog["next_batch"] = bi + 1
            open(prog_path + ".tmp", "w").write(json.dumps(prog, indent=2))
            os.replace(prog_path + ".tmp", prog_path)

            u5s = f"{last_lim['five_hour']['utilization']:.2f}" if isinstance(last_lim, dict) and "five_hour" in last_lim else "?"
            u7s = f"{last_lim['seven_day']['utilization']:.2f}" if isinstance(last_lim, dict) and "seven_day" in last_lim else "?"
            print(
                f"{time.strftime('%H:%M:%S')} {tier}/{chat_id} b{bi + 1:03d}/{len(batches)} cut#{prog['cut_num']} "
                f"ctx={session_ctx:,} calls={len(calls)} chunks=+{up['addedChunks']}({up['totalChunks']}) "
                f"5h={u5s} w7={u7s} {rec['seconds']}s",
                flush=True,
            )

            # Real Brain cut once window crosses cut_tokens
            if session_ctx >= cut_tokens and bi + 1 < len(batches):
                close_claude()

        # Final cut + final daemon night + freeze snapshot
        close_claude()
        lab_post(base, "/lab/morning", {"iso": q_iso, "runModelNight": True})
        frz = lab_post(base, "/lab/freeze", {})
        # Snapshot notes, EMBERVY.md and final bridge
        notes_final = os.path.join(hdir, "notes.final")
        if os.path.exists(notes_final):
            shutil.rmtree(notes_final)
        shutil.copytree(os.path.join(home, "notes"), notes_final)
        shutil.copy2(emb_path, os.path.join(hdir, "EMBERVY.final.md"))
        open(os.path.join(hdir, "bridge.final.md"), "w").write(build_bridge(batches, days, len(batches), arc_headers=prog.get("arc_headers"), cut_num=prog["cut_num"] + 1))
        st = lab_get(base, "/lab/state")
        u5, _, u7 = meter()
        prog["frozen"] = True
        prog["question_iso"] = q_iso
        prog["question_day"] = q_day
        prog["end_meter"] = {"five_hour": u5, "seven_day": u7, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        prog["final_state"] = {k: st.get(k) for k in ("nights", "modelNights", "nightCost", "chunks", "ragVectors", "loreVectors", "kinds", "resting", "superseded", "timeLeaks")}
        open(prog_path + ".tmp", "w").write(json.dumps(prog, indent=2))
        os.replace(prog_path + ".tmp", prog_path)
        print(f"[live] {tier}/{chat_id} FROZEN! {frz} end_meter=5h:{u5:.2f}/w7:{u7:.2f}", flush=True)
    finally:
        close_claude()
        lab.terminate()
        try: lab.wait(timeout=15)
        except Exception: lab.kill()


def run_answer(tier, chat_id, stop5h, stopweek, do_wait, use_api=True):
    batches, days, s1_qd, questions = stage1.load_conversation(tier, chat_id)
    hdir = house_dir(tier, chat_id)
    _house_lock = acquire_house_lock(hdir, tier, chat_id)
    prog = json.load(open(os.path.join(hdir, "progress.json")))
    if not prog.get("frozen"):
        raise RuntimeError(f"{tier}/{chat_id} is not frozen yet; run live first.")
    q_iso = prog["question_iso"]
    q_day = prog["question_day"]
    history_chars = sum(len(stage1.strip_index_marker(m.get("content", ""))) for b in batches for t in b.get("turns", []) for m in t)
    history_tok_est = history_chars / 4.0
    bridge_txt = open(os.path.join(hdir, "bridge.final.md")).read()

    out_p = stage2_out_path(tier)
    done_ids = set()
    if os.path.exists(out_p):
        for l in open(out_p):
            if l.strip():
                r = json.loads(l)
                if r.get("model") == MODEL:
                    done_ids.add(r["question_id"])

    todo = [q for q in questions if q["question_id"] not in done_ids]
    if not todo:
        print(f"[answer] {tier}/{chat_id} all {len(questions)} questions already done.", flush=True)
        return

    lab, base, lab_info = start_lab(hdir, "answer", q_iso)
    last_lim = None
    ans_env = {**CLAUDE_ENV, "ANTHROPIC_API_KEY": anthropic_api_key()} if use_api else CLAUDE_ENV
    try:
        for qi, q in enumerate(todo, 1):
            if use_api:
                if not check_anthropic_budget():
                    sys.exit(76)
            else:
                status = check_limits_or_wait(last_lim, stop5h, stopweek, do_wait)
                if status in ("stop", "pause"):
                    sys.exit(75)
                if status == "waited":
                    last_lim = None

            t0 = time.time()
            # Fresh isolated Lore snapshot + fresh temp home with frozen notes & EMBERVY.md
            lab_post(base, "/lab/reset-question", {"iso": q_iso})
            qhome = f"/tmp/beam-qhome-{tier}-{chat_id}"
            if os.path.exists(qhome):
                shutil.rmtree(qhome)
            os.makedirs(qhome, exist_ok=True)
            shutil.copytree(os.path.join(hdir, "notes.final"), os.path.join(qhome, "notes"))
            shutil.copy2(os.path.join(hdir, "EMBERVY.final.md"), os.path.join(qhome, "EMBERVY.md"))
            qstate = os.path.join(qhome, "state")
            os.makedirs(qstate, exist_ok=True)
            try:
                inlet_block, inlet_err = run_inlet(base, qstate, q["question"], q_iso)
                wake_res = lab_post(base, "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "wake", "arguments": {}}})
                wake = wake_res.get("result", {}).get("content", [{}])[0].get("text", "")
                sysf = os.path.join(qstate, "answer-sys.md")
                open(sysf, "w").write(build_system_prompt(qhome, ANSWER_ADDENDUM.format(now=q_day), bridge_txt))
                user_in = (
                    (f"[wake context — current memory snapshot at session start]\n\n{wake}\n\n---\n\n" if wake else "")
                    + (f"<inlet>\n{inlet_block}\n</inlet>\n\n" if inlet_block else "")
                    + q["question"]
                )
                p = subprocess.run(
                    claude_cmd(qhome, sysf, base, stream=False, max_turns=40),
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
                    raise RuntimeError(f"answer {q['question_id']} failed: {str(res)[:300]}")
                hyp = (res.get("result") or "").strip()
                toks, calls = extract_hop_tokens(evs)
                cost_usd = float(res.get("total_cost_usd") or 0.0) if use_api else 0.0
                if use_api and cost_usd > 0:
                    add_budget("stage2_usd", cost_usd)
                jdg = stage1.judge_answer(q["question"], q["rubric"], hyp)
                partial, strict, judgements = jdg["partial"], jdg["strict"], jdg["judgements"]
                row = {
                    "tier": tier, "chat_id": str(chat_id), "question_id": q["question_id"],
                    "ability": q["ability"], "question_date": q_day, "question": q["question"],
                    "model": MODEL, "effort": EFFORT, "product": "1.0.18",
                    "judge_model": "google/gemini-3-flash-preview",
                    "partial": partial, "strict": strict, "judgements": judgements,
                    "hypothesis": hyp,
                    "history_chars": history_chars, "history_tokens_est": round(history_tok_est),
                    "context_ratio": round(toks["peak_context_tokens"] / history_tok_est, 6) if history_tok_est else 0,
                    "wake_chars": len(wake), "inlet_chars": len(inlet_block), "bridge_chars": len(bridge_txt),
                    "calls": calls, "num_calls": len(calls), "answer_billing": "anthropic_api" if use_api else "claude_sub", "cost_usd": round(cost_usd, 6),
                    **toks, "seconds": round(time.time() - t0, 1),
                }
                append_jsonl(out_p, row)
                print(
                    f"{time.strftime('%H:%M:%S')} [ans] {q['question_id']:36s} partial={partial:.2f} strict={strict:.2f} "
                    f"peak={toks['peak_context_tokens']:,} cum={toks['cumulative_input_tokens']:,} fresh={toks['fresh_input_tokens']:,} "
                    f"calls={len(calls)} {row['seconds']}s",
                    flush=True,
                )
            finally:
                shutil.rmtree(qhome, ignore_errors=True)
    finally:
        lab.terminate()
        try: lab.wait(timeout=15)
        except Exception: lab.kill()


def run_vector40(tier, chat_id):
    """Plain vector baseline (top 40) on the exact same frozen bge-m3 chunk index (answers through the API)."""
    batches, days, s1_qd, questions = stage1.load_conversation(tier, chat_id)
    hdir = house_dir(tier, chat_id)
    _house_lock = acquire_house_lock(hdir, tier, chat_id)
    prog = json.load(open(os.path.join(hdir, "progress.json")))
    q_iso = prog.get("question_iso") or effective_question_iso(days, s1_qd)[0]
    q_day = prog.get("question_day") or effective_question_iso(days, s1_qd)[1]
    out_p = vector40_out_path(tier)
    done_ids = set()
    if os.path.exists(out_p):
        for l in open(out_p):
            if l.strip():
                done_ids.add(json.loads(l)["question_id"])
    todo = [q for q in questions if q["question_id"] not in done_ids]
    if not todo:
        print(f"[vector40] {tier}/{chat_id} already done.", flush=True)
        return
    lab, base, _ = start_lab(hdir, "answer", q_iso)
    try:
        for q in todo:
            if not check_anthropic_budget():
                sys.exit(76)
            t0 = time.time()
            res = lab_post(base, "/lab/vector-search", {"query": q["question"], "topK": 40})
            hits = [{"filename": h["filename"], "chunkIndex": int(h.get("chunkIndex", idx)), "totalChunks": int(h.get("totalChunks", 1)), "date": h["date"], "content": h["content"]} for idx, h in enumerate(res["hits"])]
            ans = stage1.answer_question(MODEL, q["question"], q_day, hits)
            jdg = stage1.judge_answer(q["question"], q["rubric"], ans["hypothesis"])
            partial, strict, judgements = jdg["partial"], jdg["strict"], jdg["judgements"]
            row = {
                "tier": tier, "chat_id": str(chat_id), "question_id": q["question_id"],
                "ability": q["ability"], "question_date": q_day, "model": MODEL, "mode": "vector40",
                "partial": partial, "strict": strict, "judgements": judgements,
                "hypothesis": ans["hypothesis"],
                "prompt_tokens": ans.get("prompt_tokens", 0), "completion_tokens": ans.get("completion_tokens", 0),
                "seconds": round(time.time() - t0, 1),
            }
            v40_cost = (row["prompt_tokens"] * 4.0 + row["completion_tokens"] * 20.0) / 1e6
            add_budget("vector40_usd", v40_cost)
            row["cost_usd"] = round(v40_cost, 6)
            append_jsonl(out_p, row)
            print(f"[v40] {q['question_id']:36s} partial={partial:.2f} strict={strict:.2f} tok={row['prompt_tokens']:,}", flush=True)
    finally:
        lab.terminate()
        try: lab.wait(timeout=15)
        except Exception: lab.kill()


def report(tier):
    p = stage2_out_path(tier)
    if not os.path.exists(p):
        print(f"No results at {p}")
        return
    rows = [json.loads(l) for l in open(p) if l.strip()]
    chats = sorted({r["chat_id"] for r in rows}, key=int)
    by_ab = {}
    for r in rows:
        by_ab.setdefault(r["ability"], []).append(r)
    ab_p = [sum(x["partial"] for x in v) / len(v) for v in by_ab.values()]
    ab_s = [sum(x["strict"] for x in v) / len(v) for v in by_ab.values()]
    print(f"=== Fullhaus-BEAM {tier} ({len(rows)} qs across {len(chats)} chats: {chats}) ===")
    print(f"  partial (ability-mean): {sum(ab_p)/len(ab_p)*100:.2f}% | strict: {sum(ab_s)/len(ab_s)*100:.2f}%")
    print(f"  peak_ctx med: {statistics.median(r['peak_context_tokens'] for r in rows):,.0f} | cum_in med: {statistics.median(r['cumulative_input_tokens'] for r in rows):,.0f} | fresh_in med: {statistics.median(r['fresh_input_tokens'] for r in rows):,.0f}")
    print(f"  context_ratio med: {statistics.median(r['context_ratio'] for r in rows)*100:.3f}% | calls med: {statistics.median(r['num_calls'] for r in rows):.1f}")
    for ab in sorted(by_ab):
        v = by_ab[ab]
        print(f"    {ab:26s}: {sum(x['partial'] for x in v)/len(v)*100:5.1f}% (strict {sum(x['strict'] for x in v)/len(v)*100:5.1f}%, n={len(v)})")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["live", "answer", "run", "vector40", "report"])
    ap.add_argument("tier")
    ap.add_argument("chat_id", nargs="?")
    ap.add_argument("--stop5h", type=float, default=0.90)
    ap.add_argument("--stopweek", type=float, default=0.90)
    ap.add_argument("--answer-sub", action="store_true", help="Use Claude subscription instead of Anthropic API for answers")
    ap.add_argument("--wait", action="store_true")
    ap.add_argument("--cut-tokens", type=int, default=550_000)
    a = ap.parse_args()
    if a.cmd == "report":
        report(a.tier)
        return
    if not a.chat_id:
        ap.error("chat_id required")
    if a.cmd in ("live", "run"):
        run_live(a.tier, a.chat_id, a.stop5h, a.stopweek, a.wait, a.cut_tokens)
    if a.cmd in ("answer", "run"):
        run_answer(a.tier, a.chat_id, a.stop5h, a.stopweek, a.wait, use_api=not a.answer_sub)
    if a.cmd == "vector40":
        run_vector40(a.tier, a.chat_id)


if __name__ == "__main__":
    main()
