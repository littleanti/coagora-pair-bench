# Plan: two features and two questions in one room, with a hosted model

**State of 2026-12-31: frozen, before any counted run.** The first version (commit
`648f12e`) was written before any run with this model; [what changed and why](#changes-since-the-plan-was-published) is at
the end. After the second trial and its solo runs the whole list in [The trial](#the-trial) is met. The plan is frozen by
the commit that adds the pairs, questions and delays (`questions.json`); from now on only dated additions,
marked as such, are made. The harness that makes exactly this schedule and this report, as runs with the scripted model
show, is commit `9f6a3377`.

## Why a new study

The [mixed study](../study-mixed/PLAN.md) ended after 48 of 184 runs, because its model was no longer offered. This study
asks one of its questions (H1) with another model, adds two (H4, H5), and starts anew. **No run of the earlier studies is used here, and the two are
never pooled.** A report may put them side by side, each with its own numbers.

**We have seen the results of the nine complete pairs of that study.** Median ratios over pairs: time to C's and D's
answer, `serial` / `serial-late` 0.36 and 0.35, `choice` / `serial` 1.38 and 1.15; both features finished, `choice` /
`parallel` 0.56, `parallel` / `serial` 1.92.

Of the six comparisons of a first draft (280 runs) this study has the first two of the mixed study's plan, unchanged, and
one new one (H4). Left out on 2026-12-30, before any run with this model, are `choice` against `serial` for the questions,
where no difference had been shown and none was likely to be, and `choice` against `parallel` for the features, which had
come out in the tool's favour. Two comparisons with a queue (H5) were added on 2026-12-31.

All earlier runs used one server that got slower when two turns called it at once. Whether a hosted service does is
measured here. If it does not, and own turns lose nevertheless, it is not only for want of a second machine.

## Questions

The conditions have the names of the mixed study.

- **H1.** In a joined turn, quick questions are answered sooner if the agent answers each request as soon as it can
  (`serial`) than if it keeps the answers for the end (`serial-late`).
- **H4.** Two features that belong together are both finished sooner in `serial` than in `parallel` also where overlapping
  calls do not slow each other down.

- **H5.** Quick questions are answered sooner in a joined turn (`serial`) than if a message waits until the work before it is
  over (`queue`), as several shared-session tools document.

H5 is nearly true by construction: a message that waits for the end of a turn is answered after it. It is here for its
size, and for its price: whether joining delays the features, or the one who asked first, compared with a queue. (H2 and H3
of the mixed study are not tested here.)

## Model and service

| | |
| --- | --- |
| model | DeepSeek V4.1 Flash 1214 (`deepseek/deepseek-v4.1-flash-1214`), open weights |
| service | OpenRouter, pinned to the provider Baidu: `provider: {"only": ["baidu"], "allow_fallbacks": false}`; no `sort`, no `:floor` |
| reasoning | on, `reasoning: {"effort": "high"}`: what the service does by default with this model. (Off in the first trial, as thinking was in the earlier studies.) |
| quantization | not published by the provider (`unknown` on 2026-12-30) |
| price | per million input / output / cached tokens: $0.015 / $0.06 / $0.0003 on the day of 2026-12-30 (discount 90 %), $0.045 / $0.18 / $0.0009 that evening (discount 70 %), $0.03 / $0.12 / $0.0006 on the morning of 2026-12-31 (80 %). The cost that the service states with each call is what counts |
| sampling | the service's default, the same in all conditions; the provider takes no seed |
| tool | agent-cli `10.189.0+pt.39` (commit `215be1f7`, wheel SHA-256 `54bcffe0a50c9c42c974921e0bea05f5219e48910cd7f29a7e3246906aa57dcd`), one build for all conditions. The texts that it gives the model equal those of `de93551e`, the build of the mixed study |
| dialect | `json_fc`, whatever the trial shows |

The service can change the model, the machines or the price at any time without notice. Every call's record has the
provider's name, tokens, cached tokens, cost, time to the first token and duration.

Only texts and repositories of the public benchmark are sent.

## Workload

The four people, texts and rules of the mixed study: A sends feature 1, B feature 2, C the code question, D the progress
question.

**All 35 usable pairs,** not the 23 that were chosen because another model solved their features alone. Usable means: the
checks without a model passed (`study/README.md`). The 23 pairs are given as a second table, without a test.

**When B, C and D ask** follows this model's speed, by the rule of the first study: before the freeze, every usable feature
is made once by one agent alone, and `plan.b_delay` turns the times of those that passed into B's delay (it gave 40 s then). C asks at twice
and D at three times this delay (80 s and 120 s then). **Here it gave 30 s: B, C and D ask 30, 60 and 90 s after A.** These solo runs choose no pairs and are no data. The report counts,
per condition, how often a question met no running turn.

## Conditions and runs

| condition | room | B's, C's and D's messages |
| --- | --- | --- |
| `serial` (*Join*) | every message joins the running turn | sent when they ask |
| `serial-late` (*Late*) | as `serial`, `--early-answers off` | sent when they ask |
| `parallel` (*Own*) | everybody has a turn of their own | sent when they ask |
| `queue` (*Queue*) | as `serial` | held back, first in, first out, until every message before is over (answered, failed or ended without an answer) and the room is idle |

The tool has no such queue; the harness holds the messages back. Each then opens a turn in the same conversation. It stands
for what several shared-session tools document, not for any one of them. **Times count from the moment at which a person
asks,** in `queue`, too. What is right for D's question there is what had been changed when the message was handed over.

35 pairs x 4 conditions x 2 repetitions = **280 runs** (140 if the second repetition is left out, see below). A block is one pair in all four conditions, back to back, because
the service changes over the day. One run at a time. First every pair has its first block, then every pair its second. Four
orders are used in turn over the blocks; in them every condition stands once in every place and follows every other one
once. The order of the pairs is drawn once with the seed below, before the first run, and written into the configuration.

**The second repetition is left out if everything, the new trial and its solo runs included, would take more than 72 hours**
by the forecast after them. The forecast alone decides this; the number is frozen with the questions and cannot be changed
afterwards. **The forecast was 38 hours, so there are two repetitions, 280 runs.**

The service may still have the start of a conversation in its cache from the run before. The report gives the cached
tokens of A's first call by place in the block.

## Measures and grading

Those of the mixed study, a pair's two repetitions put together as there: time to an answer, both finished, right answers with a blind second reading, passing runs. What
never came counts as the longest. The blind reader is a fresh Claude agent (Claude Opus 5.6)
that gets nothing but the answer sheet and the rules for reading it. Claude also wrote the harness and its first grading,
so this reader is blind but not from elsewhere. If an author reads a random part of the sheet in the same way, the
agreement is reported, whatever it is. New: tokens and dollars per run, by condition; the share of C's and D's questions, taken together, that
waited longer than 30, 60 and 120 s; and the time from A's request to the answer that names it ("A's own feature"), as
joining may cost the one who asked first. The time to the first token is here the first token of the reasoning.

## Analysis

Two conditions are compared by the median over pairs of the ratio of their times, with the Hodges-Lehmann estimate beside
it, on the logarithm.

**The 35 pairs come from fewer tasks, and pairs of one task are alike.** So tests and intervals go by task: the signed-rank
sum is tested by flipping the signs of whole tasks (exact, two-sided), and the 95 % bootstrap interval draws tasks (10,000
resamples, seed 20261230).

Pairs without any difference are left out of the test. A difference is shown if the corrected p is below 0.05. We say in
which direction (sooner, later) only if the median ratio and the Hodges-Lehmann estimate lie on the same side of 1;
otherwise the paper says that the times differ and that the direction is not clear.

Five primary comparisons, corrected together by Holm's method at a level of 0.05:

1. time to C's answer, `serial` against `serial-late` (H1);
2. time to D's answer, `serial` against `serial-late` (H1);
3. time until both features are finished, `parallel` against `serial` (H4);
4. time to C's answer, `serial` against `queue` (H5);
5. time to D's answer, `serial` against `queue` (H5).

If the effects are as large as before, a simulation from the first study's data gives a power of about 83 % for
comparisons 1 and 2 and nearly 100 % for comparison 3; if they are half as large on the log scale, 22 % and 60 %. (With one
repetition 73 to 75 % and 96 %, and 16 % and 37 %.) This takes for granted that the difference from the queue is large, a
ratio of about 0.2. If it were only 0.5, the correction would cost comparisons 1 and 2 about ten points. **So a difference
that is not shown is no evidence that there is none.** For the questions the spread is inferred from nine pairs and rough.

Everything else is described without a test: long waits, whether early answers cost A and B time, both features in `serial`
against `queue`, A's own feature in every condition against `serial`, tokens, dollars, and the 23 pairs. One of these is fixed in its wording beforehand: time to C's and D's answer, `parallel`
against `serial`, is given with its interval, for C and D apart. If a whole interval lies on the side of `parallel`, the abstract says for
that question (or for both) that own turns answered it sooner. Of the mixed study's second looks, the one at blocks of even speed stays, over
all four conditions.

**The condition of H4.** Before each block the harness makes calls of one fixed size (3138 tokens in, at most 219 out, the
medians of the recorded calls): one alone, two at once and three at once, in alternating order. They go through the same
pin, count as cost and belong to no run. The whole time of a call is compared, waiting included. Each call has 120 s in
all, the waits after a refusal included (2, 4, 8 ... s or what the service asks for, at least 1 s). One without a whole answer by then, or that failed otherwise, counts as 120 s,
alone or at once: to leave its block out would hide just what is looked for. The block is run all the same, and the report
gives the number of failed calls and the reasons. Only a block in which a call was never made, was not answered by the
pinned provider, or in which all six failed (it compares nothing), is left out here, and the report counts these, too. A refusal because of the key or the money (401, 402,
403) says nothing about speed: it stops the harness, and the calls before that block are made again when it goes on. H4's condition holds if
the 95 % interval of the ratio (at once / alone, two and three pooled, drawn over blocks) lies below 1.10. If it lies
above, this service slows overlapping calls, too. Otherwise it is not established. Two and three at once are also shown
apart. Only if it holds does H4 say something about more machines.

## Exclusions

Those of the mixed study (in `queue` a message must be put into the queue, not handed over, within 0.5 s of its time), and:

- another provider answered, or a request of the room did not carry the pin;
- the service refused for want of money or by a budget (402, 403).

**A 429 is not a reason,** because more calls at once may meet a limit more often, and that is a real cost of own turns on
a hosted service. The tool waits and asks again. All that this plan says of a 429 holds for a 529
(provider overloaded), too. A request that ends on a 502 or 503 excludes; if such errors come inside answers with status 200
until the tool itself gives the request up, that counts as a run that did not finish, as in the mixed study. A request that ends because of 429s is a result and counts as the time
limit. The report gives the 429s and the waiting by condition, and the primary table without the blocks that had any, as a
second look without a verdict. If the account has a limit on requests, it is named: then `parallel` pays for the quota,
not for the policy. "Blocks that had any" looks at the runs that count.

An excluded attempt is repeated at once and stays in the raw data. After three in a row the harness stops until the reason
is found; so it does at the spending limit of **$30** for everything, trials and solo runs included (set on 2026-12-30, before any run;
`spending_limit` in the server file is $29, as $0.44 went into the folders of the first trial). If the limit is reached, the authors raise it or end the study as below; no
outcome has been shown until then. Neither stop is a look at outcomes.

## If it ends early

If the service ends or changes the model, or the authors stop for a reason that has nothing to do with outcomes, no run is
added afterwards. With complete blocks of at least 24 pairs the five comparisons are tested on them, a pair with one
complete block by that one and a pair with two by both; with fewer pairs, nothing is tested and the complete blocks are
described: ratios with intervals, without p-values.

## What would count against each idea

"Sooner" is meant as in "Analysis" (corrected p, median and Hodges-Lehmann estimate); "fewer" is defined as in the mixed
study.

- **Answering early** (`serial` against `serial-late`): C or D does not get an answer sooner, fewer answers are right, fewer
  runs pass, or both features take clearly longer (ratio above 1.10, interval above 1).
- **Joining instead of waiting** (`serial` against `queue`): C or D does not get an answer sooner, fewer answers are right,
  fewer runs pass, or both features take clearly longer.
- **If `parallel` finishes both features sooner than `serial`,** the earlier finding was a property of that one server. The
  paper then says so in its abstract, not only under limits.

**All results are published,** also those against the tool, with raw data, excluded attempts and costs.

## No look before the end

Neither the screen nor a report gives a time or an outcome by condition until all runs are done or the study was ended. Cost and tokens in sum,
the number of runs, exclusions and 429s may be seen at any time.

## The trial

Before the study: two pairs of usable features that are **not** among the 35, in all four conditions, in a folder of their
own inside the work folder, so that the spending limit covers them. B, C and D ask after 40, 80 and 120 s. Then the solo
runs. Neither is data. (The first trial, of the first version of this plan, is [described below](#changes-since-the-plan-was-published).
Its cost, that of its solo runs and of the look at reasoning, $0.44 together, is taken off the spending limit of the new
folder, which is $29.)

**The study is made only if all of these hold.** They look at whether it can be made, not at which condition is faster (the
table below has minutes per run by condition, for the forecast only):

- at least half of the solo runs pass;
- no request of the trial or the solo runs ended because of 429s (a solo run that did is repeated, but counts here), and
  fewer than 5 % of the calls met one;
- in the trial, the pin held in every call;
- with the delays from the solo runs, B's delay is at least 10 s (else the work is too short for anybody to ask during it);
- the forecast for everything, with the number of repetitions that is frozen, is at most 72 hours and below the new folder's limit of $29.

If one does not hold, the study is not made as it is; the authors decide anew and write down here what and why. If the
study is not made after somebody has seen early answers fail with this model, for instance while filming, the paper says so.

| | `serial` | `serial-late` | `parallel` | `queue` |
| --- | --- | --- | --- | --- |
| features passed | 3 of 4 | 3 of 4 | 3 of 4 | 3 of 4 |
| calls per run | 40 | 26 | 40 | 58 |
| input tokens per run | 1,741,412 | 880,369 | 1,465,632 | 2,483,072 |
| of them cached | 1,611,648 | 794,624 | 1,334,400 | 2,323,456 |
| output tokens per run | 52,868 | 61,850 | 52,766 | 67,414 |
| output tokens per second; 429s | 245; 0 | 243; 0 | 234; 0 | 244; 0 |
| dollars per run | 0.0112 | 0.0105 | 0.0111 | 0.0143 |
| minutes per run | 7.2 | 6.3 | 4.5 | 10.7 |

(Second trial, 2026-12-31: `outlines` task1655 6+10 and `dspy` task8394 4+5, one run in each condition, none discarded.)

**Result, 2026-12-31: every line of the list holds.** So the study is made as planned.

| criterion | value | threshold |
| --- | --- | --- |
| solo runs that pass | 51 of 56 | at least half |
| requests that ended because of 429s or 529s, trial and solo runs | 0 | none |
| calls that met one | 0 of 1,944 | under 5 % |
| the pin | held in all 348 calls of the trial | every call |
| B's delay | 30 s (median of the solo runs that passed: 117 s, from 16 to 1,034 s) | at least 10 s |
| forecast for everything, two repetitions | 38.3 hours | at most 72 |
| | $3.83 | below $29 |

**Seen on the way, and added to what is described:** this model writes about one call of a tool in seven as plain text
(`<｜DSML｜ calls> ...`) instead of in the form that the service understands: 228 times in the 1,596 calls of the solo
runs and 39 times in the 348 of the trial. The tool then asks again. It mostly works; one of the 56 solo runs broke off after
several in a row (counted as not passed). The 30 final answers of the trial held no such text. The tool is the same in all conditions and stays as it is; the
report on the study gives the number of such calls by condition.

## Limits

One model on one service, one benchmark, scripted people. The service's machines and the model's quantization are unknown
and may change during the study. Prices are of one day and discounted. The calls that test the
condition of H4 have the size of the first study's calls and are short for a model that reasons (in the look at reasoning, more than half of the calls wrote
more than their 219 tokens, one in ten about 2,700 or more); how fast the runs' own calls write is given by condition.

## Changes since the plan was published

**2026-12-31, before any counted run.** The plan of commit `648f12e` had three conditions (no `queue`), one repetition,
three primary comparisons, and the model's reasoning off. Its trial (six runs of two pairs, 9 of 12 features passed) and
its 56 solo runs (45 passed) were made in the night. Six of the seven criteria were met: no call of 1,740 was refused, the
pin held in all, and the forecast was 10 hours and $1.27. **One was not:** the median of the solo runs that passed was
29.5 s (163 s in the first study), which gives B a delay of 5 s. So this study was not made, as the plan says, and the
second author asked for a new design that fits the model and the paper's question.

- **Reasoning is on,** the service's default for this model. It had been off only to be like the earlier studies. Before we
  looked, we fixed when to turn it on: at least half of the features pass, no run breaks off because of it, and the same
  features take longer, with a median of at least 40 s. The look was started for the first 21 usable features, once each and
  alone, and stopped after eight, when the answer was clear: all eight had passed (six without reasoning), none had broken
  off, median 161 s (53 s without). The tool no longer sends its own switch for thinking (`supports_thinking`: false), which
  said "off" beside the service's "high" and was ignored.
- **`queue` is new,** with two primary comparisons. Until now the tool was compared only with itself.
- **Two repetitions** if they fit into 72 hours (a rough forecast from the first trial was 55): they raise the power for the comparisons that are least certain (see
  "Analysis"), and one run of a language model says little about its pair.

What we had seen by then: the trial's table with features passed, tokens, dollars and wall time per run by condition, for
its two pairs (3 of 4 features in every condition; 329, 161 and 356 s for `serial`, `serial-late`, `parallel`), and the calls of
one size before its two blocks (1.17, 1.20 and 1.19 s for one, two and three at once), on which the condition of H4 will be
judged; the limit of 1.10 is older than these numbers. No times to an answer, and no comparison. None of these runs is data. The start criteria and their thresholds are the same as before.

## Additions after the freeze

**2026-12-31, 16:00 to 16:30 (Korea), when 5 to 12 of the 280 runs were made.** Nobody had seen a time or an outcome by condition. How runs are made and
the five primary comparisons are as they were; these additions only say more, or more exactly, what the results are.

- **A second look without the tasks on which early answers were developed.** As the [mixed study](../study-mixed/PLAN.md)
  tells, early answers got their present form after probes, with another model, on three tasks: `go_chi` task26 and `jinja` task1559 and task1621. This study
  uses all usable pairs, so 11 of its 35 are from these tasks. This plan should have said so. The report gives the five
  primary comparisons once more without them, as that of the mixed study does. The second look has no say in the verdict.
- **Which part of the sheet an author reads,** if one does: the first 40 answers. The order of the sheet is random, with a fixed seed. The author
  gets what the blind reader gets, before seeing the reader's verdicts.
- **A correction to "Seen on the way":** the 1,596 and 348 calls there include the harness's own (57 and 21, for instance the checks before a run).
  In the rooms the model was called 1,539 and 327 times, so 15 % and 12 % of its calls were written as text. The report divides by the calls in the rooms.
- **What the abstract says if `parallel` finishes both features sooner.** Above it reads that the earlier finding "was a property of
  that one server". That would claim too much, because the model, its reasoning, the delays and the repetitions changed, too. The abstract
  then says that own turns were sooner here, and that an earlier study, with another model on one shared server, had shown the opposite.

The report's code changed for this, and to count the tool calls that were written as text; the harness that makes the runs did not.
