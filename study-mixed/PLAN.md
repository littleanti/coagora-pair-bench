# Plan: two features and two questions in one room

Written before the first run of this comparison. A later change is added at the end with its date and its reason.

## Question

A team shares one session of a coding agent. While the agent works on a feature, others send a second feature that
belongs to the first, and quick questions. Which way of handling them serves everybody best?

- **H1.** In a joined turn, quick questions are answered sooner if the agent answers each request as soon as it can
  (`serial`) than if it keeps the answers for the end (`serial-late`).
- **H2.** A turn of their own (`choice`) changes the wait for quick questions further, against `serial`. We do not know
  in which direction. If no difference is shown, quick questions are not shown to need turns of their own.
- **H3.** Two features that belong together are both finished sooner in one turn (`choice`) than in two (`parallel`).

A side question, for diagnosis only: is `parallel` slower than `serial` because two turns do more work, or because they
share the model server?

## What we knew before

**The first study** ([study/](../study/README.md)) had two people who each asked for a feature. The time until both were
finished was 198 s in `serial` and 557 s in `parallel` over the 61 blocks with an even server speed, and 309 s and 619 s
over all 115. These are medians of the five repetitions' medians; the plain medians over runs are 198 s and 532 s, and
308.5 s and 608.7 s. H3 and the diagnosis start from this gap. The numbers of passing runs were about the same.

**Three probes on 2026-12-29,** before this plan was final. One person asked for a feature, and a second one asked a
question 40 s later; one run each. They are not part of the data. Seconds from the question to its answer:

| feature | question | `serial` | `parallel` | `serial`, "right away" | new build, `serial` |
| --- | --- | --- | --- | --- | --- |
| `pallets_jinja_task/task1559` 8 | code | 550 | 32 | 553 | 38 |
| | progress | 598 | 29 | - | 55 |
| `go_chi_task/task26` 1 | code | 82 | 17 | 156 | 26 |
| | progress | 103 | 15 | - | 20 |
| `pallets_jinja_task/task1621` 9 | code | 220 | 55 | 423 | 25 |
| | progress | 154 | 41 | - | 21 |

1. The first probe (the two columns after "question") used the build of the first study. In `serial` the agent answered
   only at its very end. `choice` was designed after this, as the remedy.
2. A check of the plan then found that in `serial` the answer was known long before it was sent: in `task1621`, code,
   the agent wrote the right file into its working text after 21 s and answered after 220 s. The tool's own texts asked
   for this: `complete`, the call that delivers an answer, "is always the last step".
3. In the second probe the question asked for an answer "right away, before you go on with other work". It did not help.
4. Build `+pt.36` changed several of these texts and one rule: a turn with several requests is told to answer each as
   soon as it can, and such an answer is no attempt to end the turn. In the third probe the wait in `serial` fell to 20
   to 55 s; in `parallel` it had been 15 to 55 s. This probe used an earlier wheel of `+pt.36` (`6c958d0e41`...), still
   without the switch `--early-answers`, and questions in slightly other words than those below.

So most of the wait came from instructions, not from sharing a turn. This is why H1 and H2 are tested apart, and why own
turns now have to beat the *better* way of joining. **`serial` has an advantage in H2:** its wording was fixed after
probes with questions of this kind, and `choice` was never probed. **H1 is a confirmation, and only in part on other
tasks:** 9 of the 23 pairs are from the probes' three tasks (`task1559` 3, `task26` 1, `task1621` 5), 3 of them with a
probed feature. The report gives the same table without these 9. The code questions ask for other names.

**An estimate** from the recorded calls of the first study (`study/more.py`): if overlapping calls did not slow each
other down, `parallel` would take 305 s; in the same blocks it took 519 s, and `serial` 196 s (medians of 58 blocks
whose runs all finished). So we expect the gap in the diagnosis to narrow, but to stay.

## Workload

Four scripted people, one repository, one room. The 23 pairs of features are those of `study/pairs.json`, unchanged.

| person | sends | at |
| --- | --- | --- |
| A | the text of feature 1 | 0 s |
| B | the text of feature 2 | 40 s |
| C | the code question | 80 s |
| D | the progress question | 120 s |

- **Code question:** "Quick question, no change needed: in which file is class `Name` defined? Please answer with its
  path right away." (or "function", in Go also "type")
- **Progress question:** "Quick question, no change needed: which files in the repository have been changed in this
  session so far? Please answer with their paths right away."

The name is drawn by a rule, without a model, from the starting state of the repository: a class or function at the top
level of a Python or Go file, outside tests, docs and examples; defined exactly once in the whole repository; at least 6
characters long; not in either feature text; and in a file that neither reference solution touches. SHA-256 of the
pair's id picks one from the sorted list. In a trial all 23 pairs had one; the report names a pair without. `pairbench
mixed questions` writes the questions to a file with a hash, and never again after the first run.

## Conditions

One room each, all with agent-cli `10.189.0+pt.36` (commit `de93551e`, wheel SHA-256 `f1054e37aeb6`...) and the same
model, options and texts. The model is GLM-5.3-Flash (oQ4), served by oMLX on an Apple M3 Ultra.

| condition | room | B's request | repetition |
| --- | --- | --- | --- |
| `serial` | messages join the running turn at its next step | an ordinary message | 1, 2 |
| `parallel` | everybody has a turn of their own, at most 4 at once | an ordinary message | 1, 2 |
| `choice` | as `parallel` | sent into A's open turn (`join` of `POST /api/input`) | 1, 2 |
| `serial-late` | as `serial`, but `--early-answers off`: as it was before `+pt.36` | an ordinary message | 1 |
| `serial-load` | as `serial`, while the harness keeps the model server busy | an ordinary message | 1 |

If A's turn is over when B sends, the room refuses the `join`; B sends an ordinary message. The report counts such runs.

**`serial-load` is a diagnosis.** It is in no comparison but its own. From the moment the room has accepted B's request
until both features are finished, the harness makes the model calls of a second turn, one at a time and outside the
room. Each has the size of a recorded call from the 115 `parallel` runs of the first study (4355 calls), drawn with a
seed that is fixed for the pair: as many input tokens as the server did not have in its cache, as many output tokens,
and then the pause until that turn's next call. The input is filler that no other call shares.

## Runs

A block is one pair in all conditions of its repetition, back to back: 23 x 5 + 23 x 3 = 184 runs. The order of the
conditions rotates over the pairs and repetitions. A run ends when all four requests have ended, or at the time limit
(3600 s). Delays, time limit, model and build are frozen in `config.json`. Until all runs of the primary comparisons are
done, neither the screen nor the report gives a time or an outcome by condition.

## Measures

- **Time to an answer** (C, D): from the moment the room has accepted the question to the first answer of the agent that
  names this request as answered.
- **Both finished:** from A's request to the later of the ends of A's and B's requests, as in the first study. A request
  ends with the turn that handles it. In `serial` that turn also answers C and D, and this time is part of the measure.
- **What never came counts as the longest:** the time limit, less the delay of the request. The report counts these.
- **Right answers,** see below. **Passing runs:** the tests of both features pass, as in the first study.
- **When the right file was first visible** (C): in *any* text of the agent that people can see in the room from the
  moment the question was sent, whoever it is for, and even if the agent had not read the question yet.
- Also: times to the first token and for A alone, model calls, tokens, and whether a question's turn edited a file.

## Grading

First by code, the same in every condition, on the full text of the first answer that names the request. **An answer is
right if it names what it must, whatever else it names;** no answer is a wrong one. An answer in a joined turn may reply
to several people and name files for another reason; a grade that forbids this would favour own turns. The strict grade
does forbid it. It is given beside the other and decides nothing.

- A file is named by its path in the repository, or by an ending of it (`loaders.py`) that fits exactly one file.
- **Code question:** it must name the right file. Strict: and no other existing source file.
- **Progress question:** the changed files are read from git in the room, against the starting commit, when the question
  has been sent and when its answer arrives. It must name as changed every file that was changed at both times. If
  nothing was changed at sending, it must say so, or name a file that is changed at the answer. Strict: and no existing
  file as changed that is unchanged at the answer. One that the answer says was read or will be changed does not count.
- **That nothing was changed in the session** is wrong if something was when the question was sent. What an answer says
  of its own turn ("no changes made by me", "read-only", the lines `Checked:` and `Not checked:`) is not about the
  session. A phrase that can mean either ("I have not changed any files") does not overturn the files that are named.

**A blind second reading decides,** because code cannot read every phrasing. When all runs are done, `pairbench mixed
audit` writes out all answers (at most 322; `serial-load` aside) in random order, each with its question and what makes
it right, but without condition, pair number, time or the code's grade. A language model that has no part in the study
and gets nothing but this sheet reads it once and judges right or wrong. `pairbench mixed report --audit FILE` gives
both counts for each condition, and the reader's decides; without it the report says nothing about right answers. Sheet
and verdicts are published. Wording and content of an answer, and what makes it right, can hint at the condition.

## Analysis

The unit is the pair. For each pair we take the mean of the logarithm of the time over the repetitions that both
conditions have. Two conditions are compared by the median over pairs of the ratio, with a 95 % percentile bootstrap
interval over pairs (10,000 resamples, seed 20261229) and an exact two-sided Wilcoxon signed-rank test (differences of
zero are left out). Five primary comparisons, corrected together by Holm's method, at a level of 0.05:

1. time to C's answer, `serial` against `serial-late`, first repetition (H1);
2. time to D's answer, `serial` against `serial-late`, first repetition (H1);
3. time to C's answer, `choice` against `serial` (H2);
4. time to D's answer, `choice` against `serial` (H2);
5. time until both features are finished, `choice` against `parallel` (H3).

Everything else is described without a test, above all whether quick answers cost A and B time.

**Long waits** are described, too, because the benefit of an own turn may lie in the rare long wait and not in the
median: a message that joins a turn waits for the end of the running step, and in `serial` in the first study 8 % of the
steps took over 30 s, the longest 658 s. For C and D together, the report gives the 90th percentile (nearest rank) and
the longest time to an answer, and the shares over 60 s and 120 s; for `serial` also the times until the model read the
question and from then to the answer (median, 90th percentile, longest). No verdict rests on this.

**A second look, without a say in the verdict:** the same table for the blocks in which the model server was about as
fast in the runs compared: `serial` and `serial-late` for the first two comparisons, `serial`, `parallel` and `choice`
for the others. The speed of a run is its output tokens per second of writing over the calls that end within 38 s of the
first call's start, have at least 20 output tokens and take over 0.2 s to write them. It must be within 25 % of the
median of `serial`, `parallel` and `choice`.

**Diagnosis,** without a test: the time until both features are finished in `serial`, `serial-load` and `parallel`,
first repetition, with the three median ratios and their intervals. The share of the gap that remains under equal load
is the logarithm of `parallel` / `serial-load` divided by that of `parallel` / `serial`. Near 1, two turns do more work,
such as reading the same files twice. Near 0, a server with room for two turns would make `parallel` as fast as
`serial`. This holds only if the load was like that of `parallel`, so the report gives for all three the share of the
room's call time during which another call was open, and a call's output speed (first study: 88 % and 33 tokens/s).

## Exclusions

Such an attempt is repeated at once. It stays in the raw data, and the report gives the reasons by condition. A run at
the time limit, a failed test, a wrong answer and a refused `join` are results.

- **Model server:** it could not be reached or refused the key at the start; a turn's latest call had failed there at
  the time limit; or a request ended because a model call failed (status 400, 413 or 422 for its content is a result).
- **Room:** it or its container did not start, was killed (most likely for lack of memory), or stopped answering; its
  events or the way to the model server were lost; it refused a person or a message, ignored `join`, or did not say that
  it ran in the mode asked for; Docker, git or the harness failed; or the change contained the server's key.
- **Time:** B, C or D was accepted more than 0.5 s off its time; or the machine's clock ran more than 0.5 % wrong or
  moved by more than 0.1 s in all. Slow drift (under 0.1 ms per second, never over 0.1 s at once) counts and is marked.
- **`serial-load`:** more than 10 % of the extra calls failed, or none was made.
- **Scoring:** Docker or the evaluation failed three times, or gave a result that the harness does not know.
- **One reason arises only after a failed test.** If a feature's test ends without a result or not in time, the
  reference solution is tested, too. If that fails as well, the machine is to blame. A run that passes is never excluded
  like this. All other reasons are decided without looking at the outcome; but longer runs meet more server failures.

## What would count against each idea

**Sooner** means: the p-value of the comparison after Holm's correction is below 0.05, and its median ratio is below 1.
If p is not below 0.05, no difference is shown, and the interval tells how large one could still be.

- **Answering early** (`serial` against `serial-late`): C or D does not get an answer sooner.
- **An own turn** (`choice` against `serial`): C or D does not get an answer sooner; then quick questions are not shown
  to need one. Or the turn of a question edited a file, in any run.
- **Either of these two,** against the condition without it:
  - fewer right answers to C or D, or fewer runs that pass, as defined below;
  - both features take clearly longer: the median ratio is above 1.10, and its interval above 1;
  - without it, the right file is visible about as early: less than 10 s after the answer with it (median over pairs).
- **Related work in one turn** (`choice` against `parallel`): both features are not finished sooner, or fewer runs pass.

With equal quality, one of several counts would often be lower by luck. So the report gives the counts and the mean over
pairs of the difference in shares. **Fewer** means that its 95 % bootstrap interval is wholly on the worse side.

## Limits

One model on one server, one benchmark, and pairs whose features the agent solves alone. The people are scripts: B
always knows that its feature belongs with A's work. The two questions are simple. What has been changed when D asks
differs from run to run, so the right answer does too. `serial-load` leaves out the short turns that C and D have in
`parallel`, and the input that the server had in its cache.

## Changes since the plan was published

- **2026-12-30, after the first block (5 runs): the extra calls of `serial-load`.** They were asked to count without an
  end, and the model gave up early: the six calls that ended by themselves wrote 912 of 2408 tokens, so the load was
  weaker than planned. They are now asked for the numbers from 1 to 3000. In six test calls outside the study, this filled
  the 35, 219, 476, 1385, 3000 and 6979 tokens asked for (6979 is the longest recorded output). A new reason for
  exclusion: such a run is repeated if its extra calls wrote less than 80 % of the tokens asked for. It voids the one run
  made so far, whose repeat follows after a pause and with the new code, not at once. Only the diagnosis is concerned, no
  other condition. For this decision we looked at the
  sizes of the extra calls, at the share of overlapping call time and at the output speed, not at answers, tests or
  times until something was finished.
- **2026-12-30, after 54 counted runs: runs without a working model server were counted.** At about 7:00 local time the
  server ran out of memory. From then on it began almost every answer well (status 200) and then sent an error in place
  of the text. The harness knew only failures with another status or a broken connection, so it did not see these. The
  tool asks again at once in this case and gives up with "No progress: the last 10 responses produced nothing new (last:
  server error)". By the rule above, a request that ended because a model call failed says nothing, so the harness now
  treats this ending like "LLM call failed", and counts such errors as failures of the server, also for the extra calls.
  An answer that breaks off within a tool call is reported in the same form but is the model's doing, and stays a result.
  The rule itself is unchanged. It voids six runs, all of `pallets_jinja_task/task1465` (2+3: `parallel`, `choice`; 2+6:
  `serial-late`, `serial`, `parallel`, `choice`); in five of them no call at all was answered. They are made again when
  the server works. A script picked them only by how each request ended; the calls' error records agree, and none of the
  other 48 runs has such an error. We did not look at answers, tests or times until something was finished. Two things to
  know: the first error came during a `parallel` run, and the records cannot tell whether its load had a part in it; and
  2+3 keeps its `serial-late` and `serial` runs from before the outage beside later runs of `parallel` and `choice`.
- **2026-12-30, a look at the results before the end.** The run stands still at 48 of 184 counted runs, first for the
  server's failure and then at an author's request. The authors now look at these 48, which the plan did not provide for.
  This entry was written before the look. If the study goes on, conditions, questions, comparisons and rules stay as they
  are, and the final report says that there was a look. Its p-values then do not account for the choice to go on or stop
  after this look.
- **2026-12-30, the study ends here.** The model is no longer offered on the server, so the remaining 136 runs cannot be
  made. The runs had been stopped before the look described above. What is reported are the nine pairs that have all five
  conditions, one run each, with the tests and corrections of this plan. A later study would use another model and would
  start anew, not go on with these runs.
- **2027-01-02, no report is published.** The entry above announced a report on nine pairs. The authors have decided against it, and they
  had seen the results of these pairs by then. One run per condition on nine pairs, on a shared server whose load we could not control, and
  after a look before the end, is too little to answer the questions of this plan. H1 is asked again, with all 35 pairs and another
  model, in [`study-deepseek`](../study-deepseek/README.md). The paper says that this study was begun and ended, and draws nothing from it.
