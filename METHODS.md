# Methods

## The system under test

Embervy 1.0.18, tag [`v1.0.18`](https://github.com/Embervy-ai/embervy/tree/v1.0.18), commit `6612916`, unmodified. (The harness calls
the same code by its internal commit, `8b22ef6`. `product-files.sha256` has the checksums of the files the harness used;
`sha256sum -c` in a checkout of the release confirms them.) It gives an agent two
memories: a **chronicle**, which keeps every past session word for word and searches it by keyword and by meaning, and
**Lore**, the notes the agent chooses to keep. Unused notes fade day by day, and a job with a language model links and sorts them at night. An **inlet** looks up both for
each incoming message, and after a context cut a **bridge** carries the last 40 turns into the new session.

The harness calls the product's own workers, scripts and tool descriptions and renders the house files from the
product's templates. The handbook text about memory comes from the guided installer; the house files used here are in
`harness/*/house/`.

- **Agent:** Claude Opus 5.6, effort `medium`, through Claude Code. The same agent lives through the history and answers.
- **Night job:** `mistralai/mistral-large-2512` for BEAM and LongMemEval-S, set through the product's own option because
  the default, `mistral-medium-3-5`, was rate-limited upstream. LoCoMo-Plus used the default.
- **Runs in one place:** the Cloudflare workers ran locally, with SQLite for D1 and exact cosine search instead of
  Vectorize's approximate search. Embeddings (`bge-m3`) and reranking were the real Cloudflare models.

## How a history is lived

The agent receives the conversation in order, in batches, on a simulated clock that never runs backwards. What both
sides said is fixed by the dataset. After each batch the agent may write to Lore and to its notebook, as in a normal
house. Then the session is filed in the chronicle. On BEAM, the context is cut when it reaches 550,000 tokens and a new
session starts from the bridge, the notes and the overview. A 10M conversation goes through 32 to 41 such cuts.

Notes fade on every simulated day. The night job with the language model runs less often than in a real house, where it
runs daily: on BEAM before each cut and once at the end (20 runs at 100K, 121 at 1M, 365 at 10M), on LongMemEval-S and
LoCoMo-Plus once, in the last night. During a BEAM life, the inlet sees the first message of each batch, not every
message; on LongMemEval-S it only runs for the question.

Not part of these runs: the nightly dream, reminders and pinned notes. The dream is a separate worker that writes a loose text for
the agent to read in the morning. It is not meant to help with answers, and it does not touch the memory's search.

The harness adds two short texts to the agent's instructions. While living: "No app is connected in this session. You are
living through your conversations with User, one stretch after the other; what each of you said is already spoken. After
each conversation stretch you have your hands free: your Lore, your notebook … and your own file … are there — use them
or leave them, as you would at the end of such a conversation. When you are done, answer with a single full stop." While
answering: "No app is connected in this session: what you write as your answer reaches User directly. It is … (UTC). User
is talking to you now. Answer them naturally in one message."

After the last batch the house is frozen. Every question starts from that same frozen copy in a fresh session, so no
question can see another. The agent never sees the question type, the rubric, the gold answer, or any mention of a
benchmark. Before each question the product itself puts three things in front of the agent, as it does for any user: an
overview of its notes, the bridge, and what the inlet found for this message. So an answer without a lookup is not an
answer without memory. On LongMemEval-S, 285 of 500 answers came without a lookup by the agent.

`results/*/houses/` has the frozen notes, notebook and bridge of every house. The overview and the inlet's text were not
saved per question; each row only has their lengths. The harness checks that nothing dated after the question comes back,
and found no case.

Claude Code itself added the real date to the context and, in the runs on the subscription, the mail address of the
account. We checked this with the same command line. In two of the 500 LongMemEval-S
houses the agent wrote the account holder's name into a note; we replaced it in the published copy.

## Judges

- **BEAM:** `gemini-3-flash-preview`, temperature 0, with the judge template from
  [Mastra's repository](https://github.com/mastra-ai/observational-memory-beam). It repairs two problems of the original
  script: the judge now sees the question, and half points are no longer rounded away. A question's score is the mean
  over its rubric points (*partial*); *strict* counts only full points. Ordering questions are scored on these points
  too, so what counts is whether an event is named, not its position. The second judge is `gpt-5.6-luna`, on the same
  answers with the same template.
- **LongMemEval-S:** `gpt-4o-2024-08-06` with the official templates. `gemini-3-flash-preview` and `gpt-5.6-luna` as
  second judges, chosen before either had judged one of these answers.
- **LoCoMo-Plus:** `gpt-4o-2024-08-06` with the test's own template, `gpt-4o-mini` beside it. The judge of the paper,
  Gemini 2.5 Flash, was no longer available to us.

Every judge comes from a different company than the model that answered. BEAM intervals are computed over whole
conversations, because the 20 questions of one conversation share one memory. Differences in the README are t intervals over the
conversations; `verify.py` also prints bootstrap intervals, which are a little narrower. The other tests use Wilson intervals.

## The three prompts on BEAM-10M

*Blind* is the product as it is. The other two add the category guidance from ExaBase's published prompts, taken
unchanged from [past.dev's repository](https://github.com/pastdotdev/benchmarks) at `6c754d5`: once with empty
annotations, once with the annotations from the dataset. Memory, agent and judge stay the same, and the inlet only ever
sees the plain question. A small model writes the inlet's searches, so its text can differ between runs: its length was the same
for 146 of 200 questions with the category instructions and for 156 with the hints. past.dev also turns the clock back for knowledge-update questions; we did not.

## What we knew before the runs

- **BEAM and LongMemEval-S:** nothing in 1.0.18 was changed because of a result on either test.
- **LoCoMo-Plus:** before the counted run we had read 101 of the 401 cases and repaired two faults in the product, both in the
  [changelog](https://github.com/Embervy-ai/embervy/blob/main/CHANGELOG.md) of 1.0.18. On the 300 cases nobody had read, the score is
  65.7%. The cases are sorted by type, so the two groups are not comparable as a before and after.
- **LongMemEval-S, discarded attempt:** a first version of the harness did not contain the whole product. The agent never saw
  its instructions file, had no notebook and no night job. We stopped it after 144 answers, built the complete house and
  started again from zero. The incomplete house had 140 of those 144 right, the released product has 139. On the 356 questions the
  discarded attempt never reached, it scores 345 (96.9%). The ids are in
  `results/longmemeval-s/seen-in-earlier-attempt.json`. The archive-only run finished before 1.0.18 was released; the archive's search
  code did not change afterwards.

## What went wrong during the runs

- **BEAM-100K, chat 1** first ran on 25 December and scored 77.83. Its only night job had failed on a rate limit. We
  decided to repeat it before seeing a new result; the repeat counts. It scored 80.6, which moves the total by 0.14.
- **BEAM-100K, key limit:** on 27 December an API key ran into its spending limit. Five conversations were lived again,
  and all 53 answers given after that moment were given again, right or wrong. Mean before 0.814, after 0.815.
- **BEAM-1M, chat 9** stopped on a decoding error in the harness and continued with one extra context cut. No question
  had been asked yet.
- **LongMemEval-S, question index 345:** the night job timed out. The answer counts as given.
- **LoCoMo-Plus, cases 219 and 233** failed four times and count as wrong.

## Tokens

| | History | Living it: new / cached input | Answering: new / cached input | Largest context per answer, median |
|---|---:|---:|---:|---:|
| BEAM-100K, 20 conversations | 3 M | 5 M / 27 M | 10 M / 61 M | 95,577 |
| BEAM-1M, 35 conversations | 40 M | 73 M / 292 M | 31 M / 143 M | 117,011 |
| BEAM-10M, 10 conversations | 116 M | 233 M / 1,004 M | 13 M / 57 M | 129,735 (1.1% of the history) |
| LongMemEval-S, 500 histories | 61 M | not recorded | 13 M / 11 M | 30,729 |

The answer context includes the whole house: instructions, tool descriptions, bridge, notes and lookups. Others need
less: past.dev hands over 8,000 tokens, Hindsight 27,000 on BEAM-10M. The night jobs cost $7.37 for all ten 10M conversations and
$4.62 for all 500 LongMemEval-S histories. That is not the whole price of the memory. Most of it is the agent's own
writing, which is part of the tokens above.

Most of this ran on a Claude subscription. API credit paid for 38 of the 1,000 batches of BEAM-10M, the answers for BEAM-100K and
some of the answers for the other two sizes.

## LoCoMo-Plus: baselines and counter-check

Same agent, same judge, same look-first sentence:

| | Cases | Score |
|---|---:|---:|
| Whole history in the prompt | 401 | 90.0% |
| Embervy | 401 | 70.3% |
| No memory | 401 | 18.7% |
| Vector search, 40 passages (about half the history) | 300 | 69.3% |
| Embervy, the same 300 | 300 | 65.7% |
| Vector search, 10 passages | 300 | 44.7% |

Embervy and the 40-passage search are level (McNemar p = 0.31).

Does the look-first sentence make the agent drag in memories that do not belong? 208 pairs, with and without it:
memories that were forced or not supported by the history appear in 14 answers with the sentence and in 17 without
(p = 0.69). In everyday questions the agent became more personal with it: 18 pairs in which only the version with the
sentence brought something up, 6 the other way round (p = 0.02). The judge called most of these fitting. We planned to
have a person read those 18 blind and have not done it yet. Four of the 420 rows are repeats from a restart; the script
uses the first of each, and using the last gives the same numbers.

## Limits

- One pass per test. Repeated runs would vary; the intervals cover the choice of conversations (BEAM) or questions
  (the other two), not that.
- Ten conversations are few. Differences of a few points on BEAM-10M mean little. With a t interval over the ten
  conversations, our 74.2 could be anything from 69 to 79.
- No baseline with the whole history in the prompt for BEAM-100K and LongMemEval-S, where it would fit. Plain vector
  search with 40 passages ran on one of the ten 10M conversations only: 80.3, the full house there 86.1.
- We built the system and ran the tests. That is why everything is here to be checked.
- The histories are synthetic, and the agent did not steer them. These tests do not show how a memory holds up in real
  use.
- The harness was cleaned for publication: private paths became environment variables, comments were translated. We have
  not rerun the tests with the cleaned copy.
