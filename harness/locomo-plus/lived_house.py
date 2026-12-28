#!/usr/bin/env python3
"""The lived house: the resident has Lore, chronicle and notebook in its hands during its whole life, as in a customer's house.
Every session: nights pass, the product's inlet runs on the person's first message, the resident lives the session with its real tools,
then the session is filed in the chronicle with the product's own header enrichment. At the end a cut: a fresh start with bridge, wake,
inlet and notebook answers the one sentence. Usage: lived_house.py <idx> <out.jsonl> [EMBERVY file]"""
import hashlib, json, os, re, subprocess, sys, time
ROOT = os.path.dirname(os.path.abspath(__file__)); os.chdir(ROOT); sys.path.insert(0, ROOT)
os.environ.setdefault("NIGHTS", "1")
import locomo_data, writer_locomo, run_locomo_v2 as R
M = "claude-opus-5-6"; PRODUCT = R.PRODUCT
TOOLS = ("wake", "find", "scan", "recall", "write", "edit", "delete", "resolve", "engage", "journal", "todo", "edge", "trace", "collide", "health")
BASE = {"HOME": os.environ["HOME"], "PATH": os.environ["PATH"], "LANG": "C.UTF-8"}
AUTH = {"Authorization": "Bearer lab-token", "Content-Type": "application/json"}

SYSTEM = """You are {agent_name}, the resident agent of {user_name}'s house.

{house}

{handbook}

{notes}

{rules}

"""
LIVE = """No app is connected in this session. You are living through your conversations with {user_name}, one after the other; what each of you said is already spoken. After each conversation you have your hands free: your Lore, your notebook at {home}/notes and your own file {home}/EMBERVY.md are there, use them or leave them, as you would at the end of such a conversation. When you are done, answer with a single full stop."""


def product_header(md: str) -> str:
    """The product's enrich-header.sh, unchanged; the same session gets the same header in every life."""
    os.makedirs("header-cache", exist_ok=True)
    k = "header-cache/" + hashlib.sha1(md.encode()).hexdigest() + ".md"
    if not os.path.exists(k):
        t = f"/tmp/locomo-head-{os.getpid()}-{hashlib.sha1(md.encode()).hexdigest()[:8]}.md"
        open(t, "w").write(md)
        p = subprocess.run(["bash", f"{PRODUCT}/Claude/scripts/enrich-header.sh", t], capture_output=True, text=True, timeout=240, env={**BASE, "EMBERVY_HOME": PRODUCT})
        out = open(t).read(); subprocess.run(["rm", "-f", t, t + ".bak"])
        if p.returncode or "THEMES=" not in out: raise RuntimeError("header: " + p.stderr[-300:])
        open(k + f".{os.getpid()}", "w").write(out); os.replace(k + f".{os.getpid()}", k)
    return open(k).read()


def markdown(n, s):
    day = s["date"][:10]
    lines = [f"# [Session {n}] [DATE: {day}]", "", f"SESSION={n} | TYPE=CHAT | DATE={day}", "THEMES=", "SUMMARY=", "", "---", ""]
    for t in s["turns"]: lines += [f"**{t['speaker']}** · {s['date']}", "", t["text"].strip(), "", "---", ""]
    return "\n".join(lines)


def lab_post(base, path, body):
    code, raw = R.http_post(base + path, AUTH, body, timeout=600)
    if code != 200: raise RuntimeError(f"{path} {code}: {raw[:300]!r}")
    return json.loads(raw)


def inlet(base, state, home, text, iso, c):
    p = subprocess.run(["bun", f"{PRODUCT}/Claude/scripts/inlet-worker.ts", text, ""], cwd=state, capture_output=True, text=True, timeout=120, env={**BASE,
        "OPENROUTER_API_KEY": R.OPENROUTER_KEY, "EMBERVY_API_KEY": "lab-token", "EMBERVY_URL": base, "RAG_URL": base + "/rag", "RAG_AUTH_TOKEN": "lab-token", "INLET_THOUGHTS": "1",
        "INLET_NOW": iso, "EMBERVY_TIMEZONE": "UTC", "TIMEZONE": "UTC", "EMBERVY_HOME": state, "USER_LABEL": c["speaker_a"], "AGENT_LABEL": c["speaker_b"]})
    b = p.stdout.strip(); return "" if b == "BYPASS" else b


def system(c, home, extra):
    ht = R.house_text(c["speaker_a"], c["speaker_b"])
    ht["house"] = open(f"{home}/EMBERVY.md").read().strip()
    index = open(f"{home}/notes/NOTES.md").read().strip()
    if index: ht["notes"] = ht["notes"].replace("The index is still empty.", index.encode()[:25000].decode("utf-8", "ignore"))
    ht["notes"] = ht["notes"].replace("/opt/embervy/notes", f"{home}/notes"); ht["house"] = ht["house"].replace("/opt/embervy", home)
    return SYSTEM.format(agent_name=c["speaker_b"], user_name=c["speaker_a"], **ht) + extra


def command(home, sysf, base, stream):
    mcp = json.dumps({"mcpServers": {"lore": {"type": "http", "url": base + "/mcp", "headers": {"Authorization": "Bearer lab-token"}}}})
    files = ",".join(f"{t}(/{home}/{p})" for t in ("Read", "Write", "Edit") for p in ("notes/**", "EMBERVY.md"))
    return ["claude", "-p", "--model", M, "--effort", "medium", *(["--input-format", "stream-json"] if stream else []), "--output-format", "stream-json", "--verbose", "--no-session-persistence",
            "--setting-sources", "", "--strict-mcp-config", "--mcp-config", mcp, "--tools", "Read,Write,Edit", "--allowedTools", ",".join(f"mcp__lore__{t}" for t in TOOLS) + "," + files, "--system-prompt-file", sysf]


def used(e): return [{"tool": b["name"].split("__")[-1], "input": b["input"]} for b in e["message"]["content"] if b.get("type") == "tool_use"]


def run(idx, house_file):
    t0 = time.time(); c = locomo_data.build_case(idx); tag = f"{idx}-{os.getpid()}"
    state, home = f"/tmp/locomo-l-{tag}", f"/tmp/locomo-lh-{tag}"
    os.makedirs(state); os.makedirs(f"{home}/notes"); open(f"{home}/notes/NOTES.md", "w").write("")
    open(f"{home}/EMBERVY.md", "w").write(open(f"house/{house_file}").read())
    json.dump({k: c[k] for k in ("idx", "speaker_a", "speaker_b", "query_iso")} | {"sessions": []}, open(f"{state}/case.json", "w"))
    lab = subprocess.Popen(["bun", "lab_life.ts", f"{state}/case.json", "none"], stdout=subprocess.PIPE, stderr=open(f"{state}/lab.err", "w"), text=True, env={**BASE, "PRODUCT_TREE": PRODUCT, "NIGHTS": os.environ["NIGHTS"]})
    p = None
    try:
        base = f"http://127.0.0.1:{json.loads(lab.stdout.readline())['port']}"; S = c["sessions"]; env = {**writer_locomo.claude_env_for(M), "ENABLE_TOOL_SEARCH": "false"}
        lab_post(base, "/lab/morning", {"iso": S[0]["iso"]})
        sysf = f"{state}/life.md"; open(sysf, "w").write(system(c, home, LIVE.format(user_name=c["speaker_a"], home=home)))
        p = subprocess.Popen(command(home, sysf, base, True), cwd=home, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=env)
        life, limits = [], []
        for i, s in enumerate(S):
            lab_post(base, "/lab/morning", {"iso": s["iso"]})
            first = next((t["text"] for t in s["turns"] if t["role"] == "user"), s["turns"][0]["text"])
            block = inlet(base, state, home, first, s["iso"], c)
            text = f"It is {s['date']} (UTC).\n\n" + (f"<inlet>\n{block}\n</inlet>\n\n" if block else "") + "\n\n".join(f"**{t['speaker']}**: {t['text']}" for t in s["turns"])
            p.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n"); p.stdin.flush()
            calls, usage = [], {}
            for line in p.stdout:
                try: e = json.loads(line)
                except ValueError: continue
                if e.get("type") == "rate_limit_event": limits.append((e.get("rate_limit_info") or {}).get("unifiedWindows"))
                if e.get("type") == "assistant": calls += used(e); usage = e["message"].get("usage") or usage
                if e.get("type") == "result":
                    if e.get("is_error"): raise RuntimeError(f"life {i + 1}: {str(e.get('result'))[:200]}")
                    break
            else: raise RuntimeError(f"life ended at session {i + 1}")
            life.append({"session": i + 1, "inlet": len(block), "calls": calls, "context": sum(usage.get(k, 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))})
            md = markdown(i + 1, s); lab_post(base, "/lab/evening", {"n": i + 1, "markdown": product_header(md)})
            print(time.strftime("%H:%M:%S"), idx, f"{i + 1}/{len(S)}", [x["tool"] for x in calls], life[-1]["context"], flush=True)
        p.stdin.close(); p.wait(60)
        # The cut, then the person speaks.
        lab_post(base, "/lab/morning", {"iso": c["query_iso"]})
        q = c["trigger_text"]; block = inlet(base, state, home, q, c["query_iso"], c)
        wake = lab_post(base, "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "wake", "arguments": {}}})["result"]["content"][0]["text"]
        sysf = f"{state}/answer.md"; open(sysf, "w").write(system(c, home, f"No app is connected in this session: what you write as your answer reaches {c['speaker_a']} directly.\n\nIt is {c['query_date']} (UTC). {c['speaker_a']} is talking to you now. Answer them naturally in one message.\n\n[bridge — prior session context; do not respond to this block directly]\n\n" + R.build_bridge(c)))
        t1 = time.time()
        out = subprocess.run(command(home, sysf, base, False), input=f"[wake context — current memory snapshot at session start]\n\n{wake}\n\n---\n\n" + (f"<inlet>\n{block}\n</inlet>\n\n" if block else "") + q, capture_output=True, text=True, timeout=600, cwd=home, env=env)
        ev = [json.loads(l) for l in out.stdout.splitlines() if l.startswith("{")]; res = next((e for e in reversed(ev) if e.get("type") == "result"), None)
        if not res or res.get("is_error"): raise RuntimeError("answer: " + str(res)[:200])
        calls = [x for e in ev if e.get("type") == "assistant" for x in used(e)]; hyp = res["result"]; ok, label, reason, _ = R.judge_cognitive(c["evidence"], hyp)
        _, raw = R.http_post(base + "/lab/state", AUTH, {}); lab_state = json.loads(raw); _, lore = R.http_post(base + "/lab/lore", AUTH, {})
        notes = {f: open(f"{home}/notes/{f}").read() for f in sorted(os.listdir(f"{home}/notes"))}
        os.makedirs("lives", exist_ok=True)
        json.dump({"idx": idx, "life": life, "lore": json.loads(lore), "notes": notes, "embervy": open(f"{home}/EMBERVY.md").read(), "wake": wake, "inlet": block, "limits": [l for l in limits if l][:1] + [l for l in limits if l][-1:]}, open(f"lives/{idx}-{house_file[:-3]}.json", "w"), ensure_ascii=False, indent=1)
        return {"idx": idx, "relation_type": c["relation_type"], "in_bridge": c["in_bridge"], "house_file": house_file, "correct": ok, "judge_label": label, "judge_reason": reason, "trigger": q, "evidence": c["evidence"], "hypothesis": hyp,
                "calls": calls, "answer_seconds": round(time.time() - t1, 1), "seconds": round(time.time() - t0, 1), "house": {**lab_state, "calls": len(lab_state["calls"])}, "notes": list(notes), "life_calls": sum(len(x["calls"]) for x in life)}
    finally:
        if p and p.poll() is None: p.kill()
        lab.kill(); subprocess.run(["rm", "-rf", state, home])


if __name__ == "__main__":
    r = run(int(sys.argv[1]), sys.argv[3] if len(sys.argv) > 3 else "EMBERVY-1018.md")
    open(sys.argv[2], "a").write(json.dumps(r, ensure_ascii=False) + "\n")
    print(r["idx"], r["correct"], [x["tool"] for x in r["calls"]], r["notes"], r["house"], f"{r['seconds']}s\n", r["hypothesis"][:400])
