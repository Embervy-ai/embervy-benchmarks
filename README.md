# Embervy benchmarks

**First at ten million tokens. The version we benchmarked is the version you can install.**

<img src="media/benchmarks.png" width="100%" alt="#1: 89.6% on BEAM-10M with ExaBase's prompts, next best 85.0%. #1 blind: 74.2% on BEAM-10M. #1 untuned: 96.8% on LongMemEval-S.">

The first number uses ExaBase's prompts, like the next best result (85.0%). The second is the plain question, the third the official judge.

Ranks as of 28 December 2026, among all results we found. *Blind* and *untuned* are ranked among systems
that publish every answer; *untuned* means that the project reports no tuning on this test. [COMPARISON.md](COMPARISON.md) lists the others, including higher scores without public answers.

These are the full results of [Embervy](https://github.com/Embervy-ai/embervy) 1.0.18 on three public tests of
long-term agent memory: every answer, every verdict, the code that produced them, and a script that recomputes every
score without an API key.

| Test | What it asks | Score |
|---|---|---:|
| **BEAM-10M**, blind | 200 questions over ten conversations of about 10 million tokens each | **74.20%** |
| BEAM-1M, blind | 700 questions, 35 conversations | 79.80% |
| BEAM-100K, blind | 400 questions, 20 conversations | 81.94% |
| BEAM-10M, ExaBase prompts | the same ten memories, prompted with hints from the dataset's annotations | 89.57% |
| **LongMemEval-S** | 500 questions, each over about 50 sessions | **96.80%** |
| LoCoMo-Plus, cognitive | 401 cases: does the agent think of a memory nobody mentioned? | 70.32% |

*Blind* means the agent sees the question and nothing else: no category, no rubric, no annotation. Claude Opus 5.6
lived through each conversation and answered. One counted pass per test; technical failures were repeated, and
[METHODS.md](METHODS.md#what-went-wrong-during-the-runs) lists every repeat. No BEAM or LongMemEval result led to a change in
Embervy. The nightly memory job ran on Mistral Large because
the default, Mistral Medium, was not available from the provider at the time.

```
git clone https://github.com/Embervy-ai/embervy-benchmarks
cd embervy-benchmarks && python3 verify.py
```

## BEAM: from 100 thousand to 10 million tokens

| | 100K | 1M | 10M | 100K to 10M |
|---|---:|---:|---:|---:|
| Embervy, judged by Gemini 3 Flash | 81.94 | 79.80 | 74.20 | −7.7 |
| Embervy, same answers judged by GPT-5.6 Luna | 78.38 | 77.70 | 70.73 | −7.6 |
| Graphon, their published answers, Gemini 3 Flash | 83.30 | 80.73 | 72.95 | −10.3 |
| Graphon, same answers judged by GPT-5.6 Luna | 80.91 | 79.85 | 68.68 | −12.2 |
| Mastra, as published, Gemini 3 Flash | 83.3 | 80.6 | 66.4 | −16.9 |

At 100K and 1M, Graphon and Mastra score higher than we do, and so do others. Mastra does not publish its answers. Graphon's are
partly redacted (19 of 1,300), and its prompt and answer model are not published. Among the systems we found that publish every
answer in full, StudioMeyer has the highest score at 100K and 1M, and ours is the highest at 10M.

At 10M we are 1.2 points ahead of Graphon. That is too close to call: we lead in only four of the ten conversations, and the 95%
interval runs from −3.9 to +6.4. The difference in how much the two lose from 100K to 10M is not established either (2.6 points, give or
take 4.9). Higher blind claims exist without published answers. All of them are in [COMPARISON.md](COMPARISON.md).

**What the memory adds.** The same questions, answered from a single search in the archive, without the resident agent
and its notes, score 77.55 at 100K and 63.14 at 10M. The full house adds 4.4 points on the short histories and 11.1 on the
long ones (95% interval 6.4 to 15.7).

**Where we lose points at 10M:** counting across many sessions (49%), summaries (50%), following a stated preference
(65%), and saying "I don't know" (70%: in 6 of 20 cases it gave an answer where none was expected).

## How much of a memory score is the prompt?

The BEAM-10M scores above 80% that we found all use answer prompts published by ExaBase. For six of the ten question types, those
prompts pass on fields from the dataset's own annotations: the topics of an ordering question, numbered `1st:`, `2nd:`,
`3rd:`; the points a summary is graded on; the reason a question cannot be answered.

We ran the same ten frozen memories three times and changed only the prompt:

| | Blind | Category instructions, no hints | ExaBase prompts with hints |
|---|---:|---:|---:|
| All 200 questions | 74.20 | 79.52 | **89.57** |
| Six question types that get hints (120) | 72.12 | 82.75 | 97.34 |
| Four question types that get none (80) | 77.31 | 74.69 | 77.91 |
| Hinted types: full marks without the agent looking anything up itself | 16 | 11 | **56 of 120** |

The hints alone are worth 10.0 points (95% interval 6.5 to 13.6), and the score rises in every one of the ten conversations.
The category instructions before them add 5.3, which could be chance (−0.2 to +10.8). Together the prompt is worth 15.4 (11.3 to
19.4). The memory is identical in all three columns.

[Tideline](https://tideline.agentpark.si/benchmarks/beam) had measured the same effect before us: without
the hints, its score at 10M falls from 80.7 to 58.9. ExaBase and past.dev say openly that the hints are there; the point is
only that blind and hinted scores should not share a ranking.

## LongMemEval-S: 484 of 500

Official judge (`gpt-4o-2024-08-06`), official template, one pass. We read all 16 deductions and publish each one in
[FINDINGS.md](FINDINGS.md). In our own reading, in none of them had the agent lost the memory. One example:

> *How many dozen eggs do we currently have?* Expected: 20.
> Answer: "You had 20 dozen as of yesterday, March 15. That's down from the 30 dozen you mentioned back in January. …"
> Verdict: wrong.

So we gave the same answers to two newer judges, and did the same for the two highest-scoring systems that publish all
their answers:

| Same 500 answers | gpt-4o (official) | Gemini 3 Flash | GPT-5.6 Luna |
|---|---:|---:|---:|
| [Basira](https://github.com/SAWM-io/basira-longmemeval) | 98.6 | 99.0 | 99.0 |
| [augmem](https://github.com/xiaowu0162/LongMemEval/issues/68) | 98.0 | 98.4 | 98.2 |
| Embervy | 96.8 | 98.2 | 97.4 |

The three judges split on 11 of our 500 answers, on 4 of Basira's and 5 of augmem's. Pairwise agreement beyond chance (Cohen's
kappa) is 0.63 to 0.75 for ours, 0.66 to 0.83 and 0.77 to 0.84 for theirs. A majority of the three gives 97.4, 99.0 and 98.4, the
same order. Computed by Prayas Panda in [#2](https://github.com/Embervy-ai/embervy-benchmarks/issues/2).

Both report that they adjusted their setup on missed LongMemEval-S questions; before that they reported 96.2 to 96.4
and 94.6. On the 267 questions augmem had set aside and never looked at, it scores 98.1 against our 95.5. Among the systems we
found that publish every answer and do not report adjusting to this test, ours is the highest.

A LongMemEval-S history has about 120,000 tokens and fits into the context window of current models. We have not measured how
Opus 5.6 does with the whole history in the prompt. The same is true for BEAM-100K, where our agent's context is already
65% as large as the history (median).

## LoCoMo-Plus: where the full history wins

These histories are short, about 29,000 tokens. Pasting the whole history into the prompt scores 90.0%, Embervy 70.3%,
and no memory 18.7%. If everything fits into the context window, you do not need a memory system for this test.

## What is in here

| | |
|---|---|
| `verify.py` | recomputes the scores on this page, except those other projects report about themselves; `--items` also checks every rubric verdict |
| `results/` | answers, verdicts, tool calls, what each lookup returned, and the frozen memory of every house |
| `harness/` | the runners and judges |
| [METHODS.md](METHODS.md) | setup, token use, what went wrong during the runs, limits |
| [COMPARISON.md](COMPARISON.md) | other published results, and what can be checked about each |
| [FINDINGS.md](FINDINGS.md) | our 16 LongMemEval-S deductions, a judge probe, and seven BEAM-100K gold answers that are wrong or out of date |

Found a mistake? Please open an issue. That includes mistakes about your own system.

## Run it yourself

At home, Embervy is free: build it from the [source-available repository](https://github.com/Embervy-ai/embervy).

At work, a company can evaluate that code for 30 days, one house, without a license. After that, it is €149 per house per month or €1,490
per year: [Embervy for business](https://embervy.ai/business). The Quickstart installer and add-ons are not part of the trial.

Licenses for this benchmark repository: [LICENSE.md](LICENSE.md).
