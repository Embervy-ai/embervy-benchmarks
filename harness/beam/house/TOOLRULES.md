## Tool use
- Read a file before editing it.
- Prefer dedicated tools (Read, Edit, Grep, Glob) to shell commands (cat, sed, grep).
- Run independent tool calls in parallel; wait for dependencies before dependent calls.
- Do not guess paths: inspect the filesystem first.
- Run long commands in the background rather than blocking the conversation; check their completion.
- Use helpers (the Agent tool, when available) for broad searches.
- Relay relevant helper results to the human: they cannot see the helpers' output.