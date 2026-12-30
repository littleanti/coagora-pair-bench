# Plan: two features and two questions in one room, with a hosted model

**State of 2026-12-30: written before any run with this model.** The second author decided that day that the study is made
if the list in [The trial](#the-trial) is met. It is frozen by the commit that adds the pairs, questions and delays, after
the trial and before the first counted run; from then on only dated additions, marked as such, are made. The harness that
makes exactly this schedule and this report, as runs with the scripted model show, is commit `e000d05a`.

## Why a new study

The [mixed study](../study-mixed/PLAN.md) ended after 48 of 184 runs, because its model was no longer offered. This study
asks two of its questions with another model and starts anew. **No run of the earlier studies is used here, and the two are
never pooled.** A report may put them side by side, each with its own numbers.

**We have seen the results of the nine complete pairs of that study.** Median ratios over pairs: time to C's and D's
answer, `serial` / `serial-late` 0.36 and 0.35, `choice` / `serial` 1.38 and 1.15; both features finished, `choice` /
`parallel` 0.56, `parallel` / `serial` 1.92.

**This study is small on purpose.** A first draft had four conditions and two repetitions (280 runs, six comparisons).
On 2026-12-30, before any run with this model, we cut it to the three comparisons on which the paper's abstract rests:
the first two of the mixed study's plan, unchanged, and one new one (H4). Left out are `choice` against `serial` for the
questions, where no difference had been shown and none was likely to be with 280 runs, and `choice` against `parallel`
for the features, which had come out in the tool's favour.

All earlier runs used one server that got slower when two turns called it at once. Whether a hosted service does is
measured here. If it does not, and own turns lose nevertheless, it is not only for want of a second machine.

## Questions

The conditions have the names of the mixed study.

- **H1.** In a joined turn, quick questions are answered sooner if the agent answers each request as soon as it can
  (`serial`) than if it keeps the answers for the end (`serial-late`).
- **H4.** Two features that belong together are both finished sooner in `serial` than in `parallel` also where overlapping
  calls do not slow each other down.

(H2 and H3 of the mixed study are not tested here.)

## Model and service

| | |
| --- | --- |
| model | DeepSeek V4.1 Flash 1214 (`deepseek/deepseek-v4.1-flash-1214`), open weights |
| service | OpenRouter, pinned to the provider Baidu: `provider: {"only": ["baidu"], "allow_fallbacks": false}`; no `sort`, no `:floor` |
| reasoning | off (`reasoning: {"enabled": false}`), as thinking was in the earlier studies |
| quantization | not published by the provider (`unknown` on 2026-12-30) |
| price | per million input / output / cached tokens: $0.015 / $0.06 / $0.0003 on the day of 2026-12-30 (discount 90 %), $0.045 / $0.18 / $0.0009 that evening (discount 70 %). The cost that the service states with each call is what counts |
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
and D at three times this delay (80 s and 120 s then). These solo runs choose no pairs and are no data. The report counts,
per condition, how often a question met no running turn.

## Conditions and runs

| condition | room | B's request |
| --- | --- | --- |
| `serial` (*Join*) | every message joins the running turn | an ordinary message |
| `serial-late` (*Late*) | as `serial`, `--early-answers off` | an ordinary message |
| `parallel` (*Own*) | everybody has a turn of their own | an ordinary message |

35 pairs x 3 conditions x 1 repetition = **105 runs.** A block is one pair in all three conditions, back to back, because
the service changes over the day. One run at a time. The six possible orders are used in turn over the blocks, so every
condition stands in every place and follows every other one nearly equally often (35 blocks do not divide by six). The
order of the pairs is drawn once with the seed below, before the first run, and written into the configuration.

The service may still have the start of a conversation in its cache from the run before. The report gives the cached
tokens of A's first call by place in the block.

There is no second repetition, whatever the results.

## Measures and grading

Those of the mixed study: time to an answer, both finished, right answers with a blind second reading, passing runs. What
never came counts as the longest. The blind reader is a fresh Claude agent (Claude Opus 5.6)
that gets nothing but the answer sheet and the rules for reading it. Claude also wrote the harness and its first grading,
so this reader is blind but not from elsewhere. If an author reads a random part of the sheet in the same way, the
agreement is reported, whatever it is. New: tokens and dollars per run, by condition.

## Analysis

Two conditions are compared by the median over pairs of the ratio of their times, with the Hodges-Lehmann estimate beside
it, on the logarithm.

**The 35 pairs come from fewer tasks, and pairs of one task are alike.** So tests and intervals go by task: the signed-rank
sum is tested by flipping the signs of whole tasks (exact, two-sided), and the 95 % bootstrap interval draws tasks (10,000
resamples, seed 20261230).

Pairs without any difference are left out of the test. A difference is shown if the corrected p is below 0.05. We say in
which direction (sooner, later) only if the median ratio and the Hodges-Lehmann estimate lie on the same side of 1;
otherwise the paper says that the times differ and that the direction is not clear.

Three primary comparisons, corrected together by Holm's method at a level of 0.05:

1. time to C's answer, `serial` against `serial-late` (H1);
2. time to D's answer, `serial` against `serial-late` (H1);
3. time until both features are finished, `parallel` against `serial` (H4).

If the effects are as large as before, a simulation from the first study's data gives a power of about 75 % for
comparisons 1 and 2 (90 % if questions of one task are not alike) and 96 % for comparison 3; if they are half as large on
the log scale, 17 to 28 % and 37 %. **So a difference that is not shown is no evidence that there is none.** For the questions the spread
is inferred from nine pairs and rough.

Everything else is described without a test: long waits as in the mixed study, whether early answers cost A and B time,
tokens, dollars, and the 23 pairs. One of these is fixed in its wording beforehand: time to C's and D's answer, `parallel`
against `serial`, is given with its interval, for C and D apart. If a whole interval lies on the side of `parallel`, the abstract says for
that question (or for both) that own turns answered it sooner. Of the mixed study's second looks, the one at blocks of even speed stays, over
all three conditions.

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

Those of the mixed study, and:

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
is found; so it does at the spending limit of **$30** for everything, trial and solo runs included (`spending_limit` in the server file; set on
2026-12-30, before any run). If the limit is reached, the authors raise it or end the study as below; no
outcome has been shown until then. Neither stop is a look at outcomes.

## If it ends early

If the service ends or changes the model, or the authors stop for a reason that has nothing to do with outcomes, no run is
added afterwards. With at least 24 complete blocks the three comparisons are tested on them; with fewer, nothing is tested
and the complete blocks are described: ratios with intervals, without p-values.

## What would count against each idea

"Sooner" is meant as in "Analysis" (corrected p, median and Hodges-Lehmann estimate); "fewer" is defined as in the mixed
study.

- **Answering early** (`serial` against `serial-late`): C or D does not get an answer sooner, fewer answers are right, fewer
  runs pass, or both features take clearly longer (ratio above 1.10, interval above 1).
- **If `parallel` finishes both features sooner than `serial`,** the earlier finding was a property of that one server. The
  paper then says so in its abstract, not only under limits.

**All results are published,** also those against the tool, with raw data, excluded attempts and costs.

## No look before the end

Neither the screen nor a report gives a time or an outcome by condition until all runs are done or the study was ended. Cost and tokens in sum,
the number of runs, exclusions and 429s may be seen at any time.

## The trial

Before the authors decide on the study: one or two pairs of usable features that are **not** among the 35, in all three
conditions, in a folder of their own inside the work folder, so that the spending limit covers them. B, C and D ask after
40, 80 and 120 s. Then the solo runs. Neither is data.

**The study is made only if all of these hold.** They look at whether it can be made, not at which condition is faster (the
table below has minutes per run by condition, for the forecast only):

- at least half of the solo runs pass;
- no request of the trial or the solo runs ended because of 429s (a solo run that did is repeated, but counts here), and
  fewer than 5 % of the calls met one;
- in the trial, the pin held in every call;
- with the delays from the solo runs, B's delay is at least 10 s (else the work is too short for anybody to ask during it);
- the forecast for everything is at most 72 hours and below the spending limit.

If one does not hold, the study is not made as it is; the authors decide anew and write down here what and why. If the
study is not made after somebody has seen early answers fail with this model, for instance while filming, the paper says so.

| | `serial` | `serial-late` | `parallel` |
| --- | --- | --- | --- |
| features passed | | | |
| calls; input, cached, output tokens | | | |
| output tokens per second; 429s | | | |
| dollars and minutes per run | | | |

## Limits

One model on one service, one benchmark, scripted people. The service's machines and the model's quantization are unknown
and may change during the study. Prices are of one day and discounted.

## Changes since the plan was published

None yet.
