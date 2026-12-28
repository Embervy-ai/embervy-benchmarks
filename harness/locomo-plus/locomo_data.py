#!/usr/bin/env python3
"""Deterministic LoCoMo-Plus Cognitive case builder using upstream build_conv.py unchanged."""
import json, os, sys
from datetime import timedelta

ROOT = os.path.dirname(os.path.abspath(__file__))
UPSTREAM = os.path.join(ROOT, "upstream")
if UPSTREAM not in sys.path:
    sys.path.insert(0, UPSTREAM)

import build_conv

_L10 = None
_LP = None


def load_raw():
    global _L10, _LP
    if _L10 is None:
        _L10 = json.load(open(os.path.join(UPSTREAM, "locomo10.json"), encoding="utf-8"))
        _LP = json.load(open(os.path.join(UPSTREAM, "locomo_plus.json"), encoding="utf-8"))
    return _L10, _LP


def build_case(idx: int) -> dict:
    l10, lp = load_raw()
    plus = lp[idx]
    locomo_item = l10[idx % len(l10)]
    conv = locomo_item["conversation"]

    speaker_a, speaker_b, sessions, session_times = build_conv.analyze_conversation(conv)
    cue_idx, cue_time, query_time = build_conv.compute_insertion(session_times, plus["time_gap"])

    cue_turns_raw = build_conv.map_speaker(
        build_conv.parse_ab_dialogue(plus["cue_dialogue"]), speaker_a, speaker_b
    )
    query_turns_raw = build_conv.map_speaker(
        build_conv.parse_ab_dialogue(plus["trigger_query"]), speaker_a, speaker_b
    )

    events = []
    for sess, t in zip(sessions, session_times):
        events.append((t, False, sess))
    events.append((cue_time, True, cue_turns_raw))
    events.sort(key=lambda x: x[0])

    clean_sessions = []
    flat_turns = []
    cue_flat_pos = -1
    for t, is_cue, turns in events:
        t_clean = []
        for turn in turns:
            text = (turn.get("text") or "").strip()
            if not text:
                continue
            sp = turn.get("speaker") or "?"
            role = "user" if sp == speaker_a else "assistant"
            item = {"speaker": sp, "role": role, "text": text}
            if is_cue and cue_flat_pos < 0:
                cue_flat_pos = len(flat_turns)
            t_clean.append(item)
            flat_turns.append((t.strftime("%Y-%m-%d %H:%M"), item))
        if t_clean:
            clean_sessions.append({
                "date": t.strftime("%Y-%m-%d %H:%M"),
                "iso": t.strftime("%Y-%m-%dT%H:%M:00Z"),
                "turns": t_clean,
            })

    in_bridge = cue_flat_pos >= 0 and (len(flat_turns) - cue_flat_pos) <= 80
    trigger_text = "\n".join(t["text"] for t in query_turns_raw if t.get("text"))
    evidence = "\n".join(f'{t["speaker"]}：{t["text"].strip()}' for t in cue_turns_raw if t.get("text"))

    return {
        "idx": idx,
        "conv_idx": idx % len(l10),
        "relation_type": plus.get("relation_type", "unknown"),
        "time_gap": plus.get("time_gap", ""),
        "speaker_a": speaker_a,
        "speaker_b": speaker_b,
        "cue_time": cue_time.strftime("%Y-%m-%dT%H:%M:00Z"),
        "query_date": query_time.strftime("%Y-%m-%d %H:%M"),
        "query_iso": query_time.strftime("%Y-%m-%dT%H:%M:00Z"),
        "in_bridge": in_bridge,
        "sessions": clean_sessions,
        "trigger_text": trigger_text,
        "evidence": evidence,
    }


if __name__ == "__main__":
    i = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    c = build_case(i)
    print(f"idx={c['idx']} type={c['relation_type']} conv={c['conv_idx']} {c['speaker_a']}<->{c['speaker_b']} sessions={len(c['sessions'])} in_bridge={c['in_bridge']}")
    print("EVIDENCE:", c["evidence"])
    print("TRIGGER:", c["trigger_text"])
