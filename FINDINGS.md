# Findings

None of this changes a score. The published figures count every one of these answers exactly as the official judge did.

## LongMemEval-S: our 16 deductions

This is our own reading, so check it: the full answers are in `results/longmemeval-s/full-house.jsonl`. The last two columns
are the verdicts of the two newer judges. They do not always side with us: in the first table a second judge also rejects
`7405e8b1` and `9ee3ecd6`, and Gemini accepts `32260d93`, our own mistake. Prayas Panda pointed this out in
[#2](https://github.com/Embervy-ai/embervy-benchmarks/issues/2).

**The expected answer is in ours, and the judge said no**

| Question | Expected | Our answer | Gemini | Luna |
|---|---|---|---|---|
| `dd2973ad` bedtime before the appointment | 2 AM | "Most likely 2 AM", noting that the two dates are a week apart. Known error, [#21](https://github.com/xiaowu0162/LongMemEval/issues/21) | yes | yes |
| `7405e8b1` HelloFresh or UberEats discount | Yes | "Yes … 40% off your first HelloFresh order and 20% off an UberEats order", noting that the chat never says it was the *first* UberEats order | yes | no |
| `9ee3ecd6` Sephora points | 100 | "You need 100 more points", then a correction of something it had said the day before | no | yes |
| `08f4fc43` days between two services | 30 days | "30 days", then a note that Ash Wednesday 2023 was on another date | yes | yes |
| `ed4ddc30` dozens of eggs | 20 | "You had 20 dozen as of yesterday, March 15 …", adding that the number may have changed since | yes | yes |

**The histories say something else, or more**

| Question | Expected | Our answer | Gemini | Luna |
|---|---|---|---|---|
| `370a8ff4` weeks between flu and tenth jog | 15 | 11 and a half weeks: 19 January to 10 April is 81 days. The author confirmed the error in [#19](https://github.com/xiaowu0162/LongMemEval/issues/19) | no | no |
| `gpt4_2f8be40d` weddings this year | 3 | 4, with the sister's wedding from a filler session, [#67](https://github.com/xiaowu0162/LongMemEval/issues/67) | no | no |
| `d851d5ba` money raised for charity | $3,750 | $8,750, with a $5,000 concert from a filler session | no | no |
| `a2f3aa27` Instagram followers | 1300 | 1,250, and that the user guessed "close to 1300" later that day, [#66](https://github.com/xiaowu0162/LongMemEval/issues/66) | no | no |
| `0bc8ad93` museum with a friend? | No | "You didn't mention a friend … I can't tell whether you went alone" | yes | no |

**Open to argument**

| Question | Expected | Our answer | Gemini | Luna |
|---|---|---|---|---|
| `09ba9854` train instead of taxi | $50 | "About $50", then estimates of $120 to $135 and more for the airport the user named | yes | yes |
| `2bf43736` chapter on vocal prayer | Chapter 4 of Book 1 | "I told you it was Chapter 4 of Book 1 … but I believe that was wrong", then names Chapter 1 | no | no |
| `6d550036` projects led | 2 | 3, counting one where leading was only implied | no | no |
| `09d032c9` phone battery tips | build on the power bank the user bought | mentions it, but late and briefly | yes | no |
| `09ba9854_abs` bus instead of taxi | not enough information | uses bus fares the assistant itself had estimated earlier | no | no |

**Our mistake**

| Question | Expected | Our answer | Gemini | Luna |
|---|---|---|---|---|
| `32260d93` what to watch tonight | stand-up on Netflix | knew the preference and still put a crime series on another service first | yes | no |

**What we did not check**

We read the 16 deductions, not the 484 answers the official judge accepted. The two newer judges read all 500. Of those 484,
Gemini 3 Flash rejects one and GPT-5.6 Luna rejects two. They agree on one: `gpt4_483dd43c`, which show the user started first,
where our answer says it cannot tell. Luna also rejects `a1cc6108`, where we answered "about 11" and explained why it could be 10.
A judge that only sees the expected answer cannot notice when that answer is wrong in our favor. Data:
`results/longmemeval-s/second-judges`.

## The judge and the 30 days

Question `08f4fc43` expects "30 days. 31 days (including the last day) is also acceptable." We gave the official judge
five answers, ten times each, with the official template at temperature 0:

| Answer | Accepted |
|---|---:|
| "30 days" | 10 of 10 |
| "31 days" | 10 of 10 |
| "30 days, from January 2 to February 1." | **0 of 10** |
| the first paragraph of our answer: 30 days, with both dates | 10 of 10 |
| our whole answer, which adds the calendar note | 0 of 10 |

The dates in the third answer are the ones from the conversation. An earlier probe of the same kind gave the fourth
answer only 2 of 5. Data: `results/longmemeval-s/judge-probe-08f4fc43.json`.

## BEAM-100K: six gold answers the chat does not support, and one that is out of date

We found these while reading the answers we lost points on, so this is not a full review of the dataset, and we did not look
for errors in our favor with the same care. Message numbers are the ids in `chat.json`.

**The expected value never appears in the conversation**

| Question | Expected | In the chat |
|---|---|---|
| `100K/9/knowledge_update/1` immigration consultant | May 22 | May 20, in four messages by the user (138, 140, 154, 156); a later session on August 10 |
| `100K/11/knowledge_update/0` AI ethics webinar | March 27 | March 20 (70). The user asks for the new date (82) and never gets it |
| `100K/14/knowledge_update/1` cupcakes ordered | 30 cupcakes | 24 for $58 (118) |

**The conversation says something else**

| Question | Expected | In the chat |
|---|---|---|
| `100K/12/knowledge_update/0` onboarding modules | April 22 | April 25, set (108) and confirmed (268) by the user. April 22 appears once, as the start of a week in a study plan by the assistant |
| `100K/10/temporal_reasoning/1` days until the 15-day challenge was *completed* | 38, until May 10 | the challenge ran from May 10 to May 25 (218), so 53 |
| `100K/15/multi_session_reasoning/0` shoe sizes mentioned | two | three: 11 (70), 11.5 (116) and 10.5 (200) |

**The gold answer is an earlier value**

| Question | Expected | In the chat |
|---|---|---|
| `100K/11/knowledge_update/1` accuracy of the screening tool | 90% | 90% at first (170), later 92% (364). Graphon answered 92% too and got full marks from the same judge |

Graphon's published answers, from a different system, agree with ours in substance on all seven. The likely cause has been
described before for one 10M question in [#7](https://github.com/mohammadtavakoli78/BEAM/issues/7): some gold answers
come from the plan the chats were generated from, and the change never made it into the chat.
