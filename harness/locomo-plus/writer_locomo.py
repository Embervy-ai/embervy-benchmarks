#!/usr/bin/env python3
"""Lore writer for LoCoMo-Plus Cognitive: one head lives the stitched conversation in order and writes its own Lore.
Zero benchmark hints, exact frozen 1.0.18 product wording. Supports Claude and Kimi heads via claude -p.
Usage: writer_locomo.py <idx> [model] [sessions_per_batch]
"""
import json, os, subprocess, sys, time
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import locomo_data

PRODUCT = os.environ["PRODUCT_TREE"]


def envval(path, key):
    for l in open(path):
        if l.startswith(key + "="):
            return l.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError(f"{key} missing in {path}")


def claude_env_for(model: str) -> dict:
    base_env = {
        "HOME": os.environ["HOME"],
        "PATH": os.environ["PATH"],
        "DISABLE_AUTO_COMPACT": "1",
        "DISABLE_COMPACT": "1",
        "FORCE_PROMPT_CACHING_5M": "1",
    }
    if model.startswith("claude-"):
        return base_env
    # Kimi Coding Plan via Anthropic-compatible endpoint (exact match with Brain heads.ts)
    kimi_key = envval("KIMI_CODE_KEY")
    return {
        **base_env,
        "ANTHROPIC_BASE_URL": "https://api.kimi.com/coding",
        "ANTHROPIC_AUTH_TOKEN": kimi_key,
        "API_TIMEOUT_MS": "3000000",
        "CLAUDE_CODE_MAX_CONTEXT_TOKENS": "1048576",
    }


def product_words(user_name: str):
    hb = open(f"{PRODUCT}/shared/tools/installer/templates/HANDBOOK.md").read()
    a = hb.index("You have two kinds of memory")
    hb = hb[a:hb.index("- Before each of {{USER}}'s messages", a)].strip()
    hb = hb.replace("{{MEMORY_TOOLS}}", "named `mcp__lore__<name>`").replace("{{USER}}", user_name)
    rd = open(f"{PRODUCT}/Claude/README.md").read()
    a = rd.index("Your working memory is your Lore, at")
    rd = rd[a:rd.index("```", a)].strip()
    tool = json.load(open(os.path.join(ROOT, "write-tool.json")))
    return hb, rd, tool


FRAME = """You are {agent_name}, the resident agent of {user_name}'s house.

{hb}

{rd}

The `write` tool: {tool}

Its arguments: {schema}

You are living through your conversations with {user_name} in order. In this stretch of your life no tools are connected; you write to your Lore by answering. After each group of sessions, answer with the entries you want to write, as one JSON array and nothing else. Each element holds the arguments of one `write` call, plus "n", a running number that continues across your whole life, and "session", the number of the session it comes from. In `supersedes`, use those running numbers. Leave out what you don't need. An empty array is a valid answer."""


def parse_entries(text: str):
    a, b = text.find("["), text.rfind("]")
    if a < 0 or b <= a:
        return None
    try:
        arr = json.loads(text[a:b + 1])
        return arr if isinstance(arr, list) else None
    except Exception:
        return None


def write_lore(idx: int, model: str = "k3.2-flash", step: int = 8) -> str:
    out_dir = os.path.join(ROOT, "lore")
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{idx}-{model}.json")
    if os.path.exists(path):
        return path

    c = locomo_data.build_case(idx)
    hb, rd, tool = product_words(c["speaker_a"])
    system = FRAME.format(
        agent_name=c["speaker_b"], user_name=c["speaker_a"],
        hb=hb, rd=rd, tool=tool["description"],
        schema=json.dumps(tool["inputSchema"], ensure_ascii=False),
    )

    cwd = f"/tmp/locomo-writer-{idx}-{os.getpid()}"
    os.makedirs(cwd, exist_ok=True)
    sysf = os.path.join(cwd, "system.md")
    open(sysf, "w").write(system)

    cmd = [
        "claude", "-p", "--model", model,
        "--input-format", "stream-json", "--output-format", "stream-json",
        "--verbose", "--no-session-persistence", "--setting-sources", "",
        "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
        "--tools", "", "--system-prompt-file", sysf,
    ]
    if model.startswith("claude-"):
        cmd += ["--effort", os.environ.get("WRITER_EFFORT", "medium")]

    p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=claude_env_for(model))
    sessions = c["sessions"]
    entries, usage, bad, t0 = [], [], 0, time.time()
    try:
        for a in range(0, len(sessions), step):
            batch = sessions[a:a + step]
            chunks = []
            for i, s in enumerate(batch):
                body = "\n\n".join(f"**{t['speaker']}**: {t['text']}" for t in s["turns"])
                chunks.append(f"# Session {a + i + 1}, {s['date']}\n\n{body}")
            prompt = "\n\n".join(chunks) + "\n\n---\n\nWrite your Lore entries for these sessions."
            p.stdin.write(json.dumps({"type": "user", "message": {"role": "user", "content": prompt}}) + "\n")
            p.stdin.flush()
            said = ""
            for line in p.stdout:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("type") == "result":
                    if e.get("is_error"):
                        raise RuntimeError(f"writer error batch {a}: {str(e)[:300]}")
                    said = e.get("result") or ""
                    if e.get("usage"):
                        usage.append(e["usage"])
                    break
            parsed = parse_entries(said)
            if parsed is None:
                bad += 1
            else:
                entries.extend(parsed)
    finally:
        try:
            p.stdin.close()
        except Exception:
            pass
        p.wait(timeout=30)
        subprocess.run(["rm", "-rf", cwd], check=False)

    tmp = path + f".{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({
            "idx": idx, "model": model, "sessions": len(sessions),
            "entries": entries, "usage": usage, "bad_batches": bad,
            "seconds": round(time.time() - t0, 1),
        }, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    print(f"wrote lore idx={idx} model={model} entries={len(entries)} bad={bad} {round(time.time()-t0,1)}s", flush=True)
    return path


if __name__ == "__main__":
    i = int(sys.argv[1])
    m = sys.argv[2] if len(sys.argv) > 2 else "k3.2-flash"
    s = int(sys.argv[3]) if len(sys.argv) > 3 else 8
    write_lore(i, m, s)
