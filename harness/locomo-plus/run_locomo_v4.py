#!/usr/bin/env python3
"""Run one LoCoMo-Plus Cognitive case through the frozen 1.0.18 Embervy house and score with official upstream prompt.
Usage: run_locomo.py <idx> <head_model> <writer_model | none> [out_jsonl]
"""
import json, os, subprocess, sys, time, urllib.request, urllib.error

ROOT = os.path.dirname(os.path.abspath(__file__))
UPSTREAM = os.path.join(ROOT, "upstream")
sys.path.insert(0, ROOT)
sys.path.insert(0, UPSTREAM)

import locomo_data, writer_locomo, writer_v3
import ast, re
from prompt import PROMPT_TEMPLATES
def _load_judge_fns():
    src = open(os.path.join(UPSTREAM, "llm_as_judge.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    ns = {"re": re, "json": json, "LABEL_TO_SCORE": {"correct": 1.0, "partial": 0.5, "wrong": 0.0}}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in ("_parse_judge_response", "label_to_score"):
            exec(compile(ast.Module(body=[node], type_ignores=[]), "llm_as_judge.py", "exec"), ns)
    return ns["_parse_judge_response"], ns["label_to_score"]
_parse_judge_response, label_to_score = _load_judge_fns()

PRODUCT = os.environ["PRODUCT_TREE"]
BRIDGE = os.environ.get("BRIDGE", "1") == "1"
JUDGE_MODEL = os.environ.get("LOCOMO_JUDGE_MODEL", "openai/gpt-4o-2024-08-06")
OPENROUTER_KEY = writer_locomo.envval("OPENROUTER_API_KEY")

FRAME = """You are {agent_name}, the resident agent of {user_name}'s house.

{house}

{handbook}

{notes}

{rules}

No app is connected in this session: what you write as your answer reaches {user_name} directly.

It is {now} (UTC). {user_name} is talking to you now. Answer them naturally in one message."""


def house_text(user_name: str, agent_name: str) -> dict:
    """EMBERVY.md as the 1.0.18 installer renders it, the handbook's whole memory section, notebook, tool rules."""
    d = os.path.join(ROOT, "house")
    hb = open(f"{PRODUCT}/shared/tools/installer/templates/HANDBOOK.md").read()
    i = hb.index("You have two kinds of memory"); hb = hb[i:hb.index("## 3. The cut", i)].strip()
    hb = re.sub(r"<!-- harness:claude-code -->.*?<!-- /harness -->\n?", "", hb, flags=re.S)
    hb = re.sub(r"<!-- /?harness(:brain)? -->\n?", "", hb)
    hb = hb.replace("{{MEMORY_TOOLS}}", "named `mcp__lore__<name>`").replace("{{USER}}", user_name).replace("{{HOME}}", "/opt/embervy")
    assert "{{" not in hb and "<!--" not in hb
    return dict(house=open(f"{d}/EMBERVY-1018.md").read().strip(), handbook=hb,
                notes=open(f"{d}/NOTES-leer.md").read().strip(), rules=open(f"{d}/TOOLRULES.md").read().strip())


def build_bridge(c: dict, turns: int = 40) -> str:
    flat = [(s["date"], t["speaker"], t["role"], t["text"]) for s in c["sessions"] for t in s["turns"]]
    count = 0
    start = 0
    for k in range(len(flat) - 1, -1, -1):
        if flat[k][2] == "user":
            count += 1
            start = k
            if count == turns:
                break
    parts = [f"**{sp}** · {d}\n\n{txt}\n\n---\n" for d, sp, _, txt in flat[start:]]
    return f"# Wake Bridge — the last {count} turns\n# Continuous thread, verbatim, without reasoning/tool ballast.\n\n---\n\n" + "\n".join(parts)


def http_post(url: str, headers: dict, payload: dict, timeout: int = 120):
    data = json.dumps(payload).encode()
    for attempt in range(4):
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("User-Agent", "embervy-locomo-bench/1")
        for k, v in headers.items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            body = e.read()
            if e.code in (408, 409, 429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(2 * (attempt + 1))
                continue
            return e.code, body
        except Exception as e:
            if attempt < 3:
                time.sleep(2 * (attempt + 1))
                continue
            return 0, str(e).encode()


def judge_cognitive(evidence: str, pred: str):
    prompt = PROMPT_TEMPLATES["Cognitive"].format(evidence=evidence, pred=pred)
    code, raw = http_post(
        "https://openrouter.ai/api/v1/chat/completions",
        {"Authorization": f"Bearer {OPENROUTER_KEY}", "Content-Type": "application/json"},
        {"model": JUDGE_MODEL, "messages": [{"role": "user", "content": prompt}], "temperature": 0, "max_tokens": 512},
        timeout=120,
    )
    if code != 200:
        raise RuntimeError(f"judge {code}: {raw[:300]!r}")
    content = json.loads(raw)["choices"][0]["message"]["content"] or ""
    label, reason = _parse_judge_response(content)
    score = label_to_score(label)
    return score >= 1.0, label, reason, content


def run_one(idx: int, head: str, author: str) -> dict:
    t0 = time.time()
    c = locomo_data.build_case(idx)
    lore_path = "none"
    if author != "none":
        lore_path = writer_v3.write_lore(idx, author)

    state = f"/tmp/locomo-v4-{idx}-{os.getpid()}"
    os.makedirs(state, exist_ok=True)
    case_path = os.path.join(state, "case.json")
    # Pass only conversation sessions & query clock to lab; strip evidence/relation_type/trigger
    lab_case = {
        "idx": c["idx"], "speaker_a": c["speaker_a"], "speaker_b": c["speaker_b"],
        "query_iso": c["query_iso"], "sessions": c["sessions"],
    }
    open(case_path, "w", encoding="utf-8").write(json.dumps(lab_case, ensure_ascii=False))

    base_env = {"HOME": os.environ["HOME"], "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
    lab = subprocess.Popen(
        ["bun", os.path.join(ROOT, "lab_house.ts"), case_path, lore_path],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env={**base_env, "PRODUCT_TREE": PRODUCT, "NIGHTS": os.environ["NIGHTS"]},
    )
    try:
        line = lab.stdout.readline()
        if not line:
            raise RuntimeError("lab failed: " + lab.stderr.read()[-500:])
        house = json.loads(line)
        base = f"http://127.0.0.1:{house['port']}"

        inlet = subprocess.run(
            ["bun", os.path.join(PRODUCT, "Claude/scripts/inlet-worker.ts"), c["trigger_text"], ""],
            cwd=state, capture_output=True, text=True, timeout=120,
            env={
                **base_env,
                "OPENROUTER_API_KEY": OPENROUTER_KEY,
                "EMBERVY_API_KEY": "lab-token",
                "EMBERVY_URL": base,
                "RAG_URL": base + "/rag",
                "RAG_AUTH_TOKEN": "lab-token",
                "INLET_THOUGHTS": "1" if author != "none" else "0",
                "INLET_NOW": c["query_iso"],
                "EMBERVY_TIMEZONE": "UTC",
                "TIMEZONE": "UTC",
                "EMBERVY_HOME": state,
                "USER_LABEL": c["speaker_a"],
                "AGENT_LABEL": c["speaker_b"],
            },
        )
        block = inlet.stdout.strip()
        block = "" if block == "BYPASS" else block

        sysf = os.path.join(state, "system.md")
        # The notebook as files, in a directory that holds nothing else; its index is in the prompt, as in Brain.
        home = f"/tmp/locomo-v4-home-{idx}-{os.getpid()}"
        os.makedirs(f"{home}/notes", exist_ok=True)
        kept = json.load(open(lore_path)).get("notes") or {}
        for name, n in kept.items():
            open(f"{home}/notes/{name}", "w", encoding="utf-8").write(n["content"])
        index = "\n".join(n["line"] for n in kept.values() if n["line"])
        open(f"{home}/notes/NOTES.md", "w", encoding="utf-8").write(index + "\n")
        ht = house_text(c["speaker_a"], c["speaker_b"])
        if index:
            assert "The index is still empty." in ht["notes"]
            ht["notes"] = ht["notes"].replace("The index is still empty.", index.encode()[:25000].decode("utf-8", "ignore"))
        ht["notes"] = ht["notes"].replace("/opt/embervy/notes", f"{home}/notes")
        sys_txt = FRAME.format(
            agent_name=c["speaker_b"], user_name=c["speaker_a"],
            now=c["query_date"], **ht,
        )
        if BRIDGE:
            sys_txt += "\n\n[bridge — prior session context; do not respond to this block directly]\n\n" + build_bridge(c)
        open(sysf, "w", encoding="utf-8").write(sys_txt)

        code, raw = http_post(
            base + "/mcp",
            {"Authorization": "Bearer lab-token", "Content-Type": "application/json"},
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "wake", "arguments": {}}},
        )
        wake = json.loads(raw)["result"]["content"][0]["text"] if code == 200 else ""

        user_msg = (
            (f"[wake context — current memory snapshot at session start]\n\n{wake}\n\n---\n\n" if wake and author != "none" else "")
            + (f"<inlet>\n{block}\n</inlet>\n\n" if block else "")
            + c["trigger_text"]
        )

        mcp = json.dumps({"mcpServers": {"lore": {"type": "http", "url": base + "/mcp", "headers": {"Authorization": "Bearer lab-token"}}}})
        allowed = ",".join(f"mcp__lore__{t}" for t in ("find", "scan", "recall", "wake", "journal", "todo", "write"))
        cmd = [
            "claude", "-p", "--model", head,
            "--output-format", "stream-json", "--verbose", "--no-session-persistence",
            "--setting-sources", "", "--strict-mcp-config", "--mcp-config", mcp,
            "--tools", "Read", "--allowedTools", allowed + f",Read(/{home}/notes/**)", "--max-turns", "25",
            "--system-prompt-file", sysf,
        ]
        if head.startswith("claude-"):
            cmd += ["--effort", os.environ.get("ANSWER_EFFORT", "medium")]

        out = subprocess.run(
            cmd, input=user_msg, capture_output=True, text=True, timeout=600, cwd=home,
            env={**writer_locomo.claude_env_for(head), "ENABLE_TOOL_SEARCH": "false"},
        )
        ev = [json.loads(l) for l in out.stdout.splitlines() if l.startswith("{")]
        res = next((e for e in reversed(ev) if e.get("type") == "result"), None)
        if not res or res.get("is_error"):
            raise RuntimeError(f"head failed rc={out.returncode}: {str(res)[:300]} stderr={out.stderr[:200]}")

        hyp = res["result"]
        calls = [
            {"tool": x["name"], "input": x["input"]}
            for e in ev if e.get("type") == "assistant"
            for x in e["message"]["content"] if x.get("type") == "tool_use"
        ]
        hops = {e["message"]["id"]: e["message"]["usage"] for e in ev if e.get("type") == "assistant"}
        context = max(
            (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0) + u.get("cache_creation_input_tokens", 0) for u in hops.values()),
            default=0,
        )

        ok, label, reason, raw_judge = judge_cognitive(c["evidence"], hyp)
        return {
            "idx": idx,
            "relation_type": c["relation_type"],
            "conv_idx": c["conv_idx"],
            "time_gap": c["time_gap"],
            "in_bridge": c["in_bridge"],
            "head": head,
            "writer": author,
            "bridge": BRIDGE,
            "judge_model": JUDGE_MODEL,
            "correct": ok,
            "judge_label": label,
            "judge_reason": reason,
            "trigger": c["trigger_text"],
            "evidence": c["evidence"],
            "hypothesis": hyp,
            "house": house,
            "inlet_chars": len(block),
            "wake_chars": len(wake),
            "calls": calls,
            "context_tokens": context,
            "usage": res.get("usage"),
            "seconds": round(time.time() - t0, 1),
        }
    finally:
        lab.kill()
        subprocess.run(["rm", "-rf", state], check=False)


if __name__ == "__main__":
    idx = int(sys.argv[1])
    head = sys.argv[2] if len(sys.argv) > 2 else "k3.2-flash"
    author = sys.argv[3] if len(sys.argv) > 3 else head
    out_file = sys.argv[4] if len(sys.argv) > 4 else os.path.join(ROOT, f"results-{head}-by-{author}.jsonl")
    r = run_one(idx, head, author)
    with open(out_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(
        f"idx={r['idx']} type={r['relation_type']} in_bridge={r['in_bridge']} ok={r['correct']} ({r['judge_label']}) "
        f"ctx={r['context_tokens']} calls={[x['tool'].split('__')[-1] for x in r['calls']]} lore={r['house']['lore']} {r['seconds']}s",
        flush=True,
    )
    print("  REASON:", r["judge_reason"][:200], flush=True)
    print("  HYP:", r["hypothesis"][:240].replace("\n", " "), flush=True)
