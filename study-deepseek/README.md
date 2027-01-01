# The main study: results, data, and how they were made

Four scripted people share one agent session. A asks for a feature and, 30 s later, B for another one; C asks after 60 s
where something is defined, and D after 90 s which files have been changed so far. What happens to a message that arrives
while the agent works is the only thing that differs between the four conditions:

| condition | in the paper | a message that arrives while the agent works |
| --- | --- | --- |
| `serial` | Join | joins the running turn; the agent is asked to answer each request as soon as it can |
| `serial-late` | Late | joins the running turn; the agent is told that an answer ends a turn, as in our tool before |
| `parallel` | Own | opens a turn of its sender's own, which runs at the same time |
| `queue` | Queue | waits outside the room until every message before it is over |

**The plan came first.** [`PLAN.md`](PLAN.md) was frozen and public before the first counted run (commit `763f196`).
Everything that was added to it later is dated in it. `report.md` is what the harness writes by that plan.

## What came out

| planned comparison | median ratio over 35 pairs [95 %] | p (Holm) |
| --- | --- | --- |
| C's answer, Join / Late | 0.19 [0.08, 0.31] | 0.0004 |
| D's answer, Join / Late | 0.19 [0.10, 0.84] | 0.0040 |
| both features finished, Own / Join | 0.89 [0.75, 0.99] | 0.0150 |
| C's answer, Join / Queue | 0.08 [0.04, 0.26] | 0.0003 |
| D's answer, Join / Queue | 0.10 [0.05, 0.17] | 0.0003 |

- **Against what we expected,** own turns finished both features sooner than joining with early answers did. Against
  `serial-late` this is not shown: 0.93 [0.74, 1.11], p 0.40, computed afterwards. Own turns also answered C and D sooner than
  `serial` (0.32 [0.25, 0.49] and 0.39 [0.26, 0.50], not tested), for 1.22 [1.09, 1.45] times the money.
- **A's own turn ends later in `serial` than in `queue`** (median 156 s against 125 s; `queue` / `serial` 0.73 [0.53, 0.92]),
  because it goes on for the others. The answer that names A's request comes at about the same time (0.99 [0.78, 1.04]).
- **C's time is the time to the answer that is addressed to C.** In `serial-late` the agent often names the file in its
  running text before that. By the moment the file is first named in the agent's words, `serial-late` / `serial` is
  1.65 [1.34, 4.34] instead of 5.39: the same direction, a much smaller effect.
- `serial` passed 59 of 70 runs, the other three 61 or 62; the intervals of the differences include 0. Both features took
  1.11 [0.93, 1.21] times as long in `serial` as in `serial-late`.
- Comparisons 4 and 5 are nearly true by construction: who waits for the end of other work is answered after it. They are
  here for the size of the wait and for what it costs.

## Files

| file | content |
| --- | --- |
| `PLAN.md` | the plan, with dated additions |
| `questions.json` | pairs, questions, delays and the number of repetitions, frozen before the first counted run |
| `profile.json`, `server.json` | the model's profile and the pinned provider; no key |
| `report.md` | the harness's report |
| `results.jsonl` | one line per attempt: 280 that count and one that does not |
| `config.json` | the settings and the exact packages of the runs |
| `audit_read.json` | the 560 answers as the blind reader got them, with the verdicts |
| `author_verdicts.json` | the verdicts and notes of an author on the first 40 answers |
| `raw.tar.xz` | per attempt the patch, the test output, what the scripted people did, and the tool's session files with the whole conversation; `calls.jsonl` (each model call with provider, tokens, cost and time) and `blocks.jsonl` (the calls of one size before each block). 7 MB, 150 MB unpacked. Left out: the room logs, which hold the rooms' access tokens, and three small files of the tool's own bookkeeping |

The report can be made again from these files, without a model and without a key. It comes out byte by byte the same:

```sh
mkdir work && tar -C work -xJf study-deepseek/raw.tar.xz
cp study-deepseek/{results.jsonl,config.json,questions.json} work/deepseek/
pairbench mixed report --work work --study deepseek --audit study-deepseek/audit_read.json --output again.md
```

The patches and conversations contain code of the projects in CooperBench, which keep their own licences.

## How it was made

| | |
| --- | --- |
| Runs | 35 pairs x 4 conditions x 2 repetitions = 280, from 2026-12-31 15:34 to 2027-01-01 17:02 (UTC+9), in a single run of the harness |
| Harness | commit `9f6a337`; the report's additions in `d9c5957` |
| Tool under test | [Coagora](https://github.com/littleanti/Coagora) `10.189.0+pt.39`, commit `215be1f7` |
| Model | DeepSeek V4.1 Flash (1214) with reasoning, through OpenRouter, pinned to the provider Baidu, which answered all 12,081 calls. None was refused |
| Cost | $2.53 |

- **One attempt does not count:** the first of `pallets_jinja_task/task1621` 4+10 in `serial-late`. Windows had set the
  machine's clock by 1.5 s during it. By the plan it was repeated at once. It is in `results.jsonl` with its reason.
- **One run counts although the clock drifted** by 0.12 s (`dspy_task/task8394` 3+4, `serial`); the plan provides for this.
- **Out of memory inside the room:** in two runs of `dspy_task/task8394`, test workers that the agent had started were
  killed by the room's limit of 4 GB, which is the same in every condition. We saw this in the system's log while the runs
  went on. The log did not reach back to the beginning, so we do not know whether it happened in other runs.
- **Looks before the end.** No time and no outcome by condition was looked at before the last run. After 58 runs we looked
  at sums over all four conditions together, for instance how many runs had passed.
- **The blind reader** is a fresh Claude agent (Claude Opus 5.6). It got neither the condition nor the code's grade, and it
  opened no file but the sheet and its rules, in 14 parts. Like every agent on that machine, it carried the project's general
  working instructions and a short list of notes, which name the study but no condition and no result.
- **An author read 40 of the 560 answers, too** (Wondeuk Yoon): the first 40 of the sheet, which is in random order. The author's form showed the question, the
  rule and the answer, neither the condition nor another verdict. The author found all 40 right, as the blind reader had. As there is no
  wrong answer among these 40, this does not show how well either of them finds wrong ones.
- **The numbers were computed again** from the raw data by another Claude agent, with a script of its own written from the
  plan: no difference in the medians, the p values and the counts. Both had taken the count corrected below from `results.jsonl`. A few calls written as text (one to three per condition)
  are counted by one of the two and not by the other.

## Corrections

**2027-01-01, a count in `report.md`.** In the table "runs in which", the line "... which edited a file" said 0 of 70 for C's own
turns in `parallel`. It is 1 of 70: in `pallets_click_task/task2068` 5+7, repetition 2, C's turn answered C's question and then
also finished B's half-written code. The harness had counted a step with one edit, but not a step with several. Now it counts both, and the
report counts this field again from the raw records (`driver.json`). `results.jsonl` stays as the runs wrote it, so it still says 0 there.
This is the only number that changed. No planned comparison and nothing under "What came out" uses it. To make the
report again as it is now, a version of the harness from 2027-01-01 or later is needed.
