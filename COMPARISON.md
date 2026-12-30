# Other published results

Read on 28 December 2026, StudioMeyer again on 30 December. Scores are the ones each project publishes about itself unless noted. Models, judges and
prompts differ, so small gaps mean nothing. *Adjusted on this test* repeats what the project itself says; a dash means we
found no statement. If something here is wrong or out of date, open an issue and we will correct it.

## BEAM-10M, question only

| System | Score | Answer model | Judge | Every answer published | Adjusted on this test |
|---|---:|---|---|---|---|
| [CEM888](https://github.com/mohammadtavakoli78/BEAM/issues/12) | 78.2 | – | – | announced, not found | – |
| [Omega, reconstructive mode](https://futureagi.com/research/omega-technical-report/) | 75.7 | Opus 5.5 and Sonnet 5.5 | highest of three, GPT-5.6 Luna | no | several versions run; an earlier one scored 67.3 |
| [MeMoon](https://harnessrouter.ai/memory/beam-10m) | 75.0 | – | – | not found | – |
| **Embervy 1.0.18** | **74.2** | Opus 5.6 | Gemini 3 Flash | **yes** | **no** |
| [Graphon](https://graphonlabs.ai) | 73.0 | – | Gemini 3 Flash | no: 19 of 1,300 answers partly redacted; prompt and answer model not published | – |
| [Stash](https://www.joinstash.ai/blog/state-of-the-art-beam-10m) | 72.6 | Kimi K3 | – | not found | – |
| [Supermemory](https://supermemory.ai/research/runs/beam-10m/) | 70.5, on 193 of 200 | Sonnet 5.5 | gpt-4.1-mini | – | yes |
| [Mastra](https://github.com/mastra-ai/observational-memory-beam) | 66.4, mean of two | Opus 5.5 | Gemini 3 Flash | no | fixes found while running BEAM, per README |
| [Hindsight](https://github.com/hindsightai/agent-memory-benchmark) | 64.1 | Gemini 3.1 Pro | Gemini 2.5 Flash-Lite | yes | – |
| [Tideline](https://tideline.agentpark.si/benchmarks/beam) | 58.9 | GPT-5.6 Luna | GPT-5.6 Luna | on request | earlier runs had read the test |
| [Mem0](https://mem0.ai/research) | 48.6 | GPT-5 | GPT-5 | – | – |
| [Honcho](https://github.com/plastic-labs/honcho-benchmarks) | 40.6 | Haiku 4.5 | own method | yes | – |

We cannot tell for every row whether the prompt was free of dataset hints. We could check it for Mastra, whose prompt is
public.

## BEAM-100K and BEAM-1M, question only

| System | 100K | 1M | Every answer published | Adjusted on this test |
|---|---:|---:|---|---|
| [MeMoon](https://harnessrouter.ai/memory/beam-1m) | 84.3 | 82.2 | not found | – |
| [StudioMeyer](https://github.com/mohammadtavakoli78/BEAM/issues/21) | 83.9 | [84.8](https://huggingface.co/datasets/studiomeyer-io/studiomeyer-memory-beam-1m) | yes | 100K: yes, on chats 1 to 10; 82.9 on the other ten. 1M: yes, after a first run that scored 83.9 before anyone there had read the questions ([StudioMeyer's answer](https://github.com/Embervy-ai/embervy-benchmarks/issues/1)) |
| [Graphon](https://graphonlabs.ai) | 83.3 | 80.7 | no: 5 of 400 and 10 of 700 partly redacted; prompt and answer model not published | – |
| [Mastra](https://github.com/mastra-ai/observational-memory-beam) | 83.3 | 80.6 | no | fixes found while running BEAM, per README |
| **Embervy 1.0.18** | **81.9** | **79.8** | **yes** | **no** |
| [Stash](https://www.joinstash.ai/blog/state-of-the-art-beam-10m) | 80.1 | 76.9 | not found | – |
| [Hindsight](https://github.com/hindsightai/agent-memory-benchmark) | 73.4 | 73.9 | yes | – |

Of the systems that publish every answer in full, StudioMeyer has the highest score at 100K and at 1M. We recomputed its 1M score from the
published verdicts and got the same number.

StudioMeyer scores event ordering more strictly than we do. Counted our way, it reaches 86.0 at 100K and 85.1 at 1M. With ExaBase's prompts, several systems
score between 85 and 92 on these two tiers; we have not run them there.

## BEAM-10M with ExaBase's answer prompts

| System | Score | Answer model | Judge |
|---|---:|---|---|
| **Embervy 1.0.18** | **89.6** | Opus 5.6 | Gemini 3 Flash |
| Embervy 1.0.18, same answers | 87.1 | Opus 5.6 | GPT-5.6 Luna |
| [past.dev](https://github.com/pastdotdev/benchmarks) | 85.0 | GPT-5.6 Luna | GPT-5.6 Luna |
| [OpenCrawl](https://getopencrawl.com/#benchmarks) | 83.7, mean of three | – | – |
| past.dev, run by [Tideline](https://tideline.agentpark.si/benchmarks/beam) | 83.2 | GPT-5.6 Luna | GPT-5.6 Luna |
| Tideline | 80.7 | GPT-5.6 Luna | GPT-5.6 Luna |

The answer models differ: ours is a much larger one than past.dev's. This table does not show whose memory is better.

## LongMemEval-S, 95% and above

| System | Score | Every answer published | Adjusted on this test |
|---|---:|---|---|
| [Total Recall](https://total-recall.dev) | 98.8 | no | – |
| [Basira](https://github.com/SAWM-io/basira-longmemeval) | 98.4 and 98.6 | yes | yes; 96.2 and 96.4 before |
| [augmem](https://github.com/xiaowu0162/LongMemEval/issues/68) | 98.0 | yes | yes, on 233 questions; 98.1 on the 267 others |
| [MeMoon](https://harnessrouter.ai/memory/longmemeval) | 97.4 | not found | – |
| **Embervy 1.0.18** | **96.8** | **yes** | **no** |
| [Exabase M-1](https://exabase.io) | 96.4 | – | best of four settings |
| [Graphon](https://graphonlabs.ai) | 96.2 | yes | – |
| [agentmemory](https://github.com/JordanMcCann/agentmemory) | 96.2 | – | yes, 46 iterations |
| [Papr](https://github.com/xiaowu0162/LongMemEval/issues/58) | 96.0 | yes | yes |
| [LongMemOS](https://github.com/LongmemOS/longmemos-benchmarks) | 95.4 | yes | – |
