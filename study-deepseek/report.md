# Two features and two questions in one room, with a hosted model

Tool agent-cli 10.189.0+pt.39 (wheel 54bcffe0a50c), model `deepseek-v4.1-flash-1214`, CooperBench 5dc92519f597, pair list 528a11c17ff0, questions 997b70b6a22f. A asks for a feature, B for another after 30 s, C asks where something is defined after 60 s, D which files have been changed after 90 s. Time limit 3600 s per run.

- **serial**: messages join the running turn at its next step, and the agent is asked to answer each request as soon as it can.
- **serial-late**: the same without being asked to.
- **parallel**: everybody has a turn of their own.
- **queue**: as serial, but nobody sends into a running turn. A message waits outside the room, first in, first out, until every earlier one is over. Its times count from the moment it was put into the queue.

35 pairs, 2 repetitions; 280 of 280 runs done. Attempts that do not count: 1.
What did not come counts as the longest: from its request to the time limit. All ratios are medians over pairs; a pair's value is the mean of the logarithm over its repetitions. Below 1: the one named first took less.
A block is a pair in all 4 conditions, back to back. The order of the pairs was drawn with the seed 20261230.
Pairs of one task are alike. So the signed-rank sum is tested by turning the signs of whole tasks (exact, two-sided; pairs without any difference are left out), and the 95 % intervals draw tasks (10,000 resamples, seed 20261230).

## The blind second reading of the answers

The reader got every answer, and neither its condition nor the code's grade. The reader's verdict decides.

| condition | answers | right for the code | right for the reader | only for the code | only for the reader |
| --- | --- | --- | --- | --- | --- |
| serial | 140 | 137 | 139 | 0 | 2 |
| serial-late | 140 | 140 | 140 | 0 | 0 |
| parallel | 140 | 140 | 140 | 0 | 0 |
| queue | 140 | 140 | 140 | 0 | 0 |

## The comparisons named in advance, all blocks

| comparison | measure | conditions | median ratio [95 % interval] | Hodges-Lehmann | pairs shorter / longer / all | p | p, Holm |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1. answering early, code question | C's answer (code), s | serial / serial-late | 0.19 [0.08, 0.31] | 0.17 | 31 / 4 / 35 | 0.0001 | 0.0004 |
| 2. answering early, progress question | D's answer (progress), s | serial / serial-late | 0.19 [0.10, 0.84] | 0.28 | 26 / 9 / 35 | 0.0020 | 0.0040 |
| 3. one turn or two, both features | A and B both finished, s | parallel / serial | 0.89 [0.75, 0.99] | 0.87 | 24 / 11 / 35 | 0.0150 | 0.0150 |
| 4. joining or queueing, code question | C's answer (code), s | serial / queue | 0.08 [0.04, 0.26] | 0.09 | 34 / 1 / 35 | < 0.0001 | 0.0003 |
| 5. joining or queueing, progress question | D's answer (progress), s | serial / queue | 0.10 [0.05, 0.17] | 0.12 | 32 / 3 / 35 | < 0.0001 | 0.0003 |

- 1. answering early, code question: `serial` took 0.19 times as long as `serial-late` (median over pairs): sooner, as expected.
- 2. answering early, progress question: `serial` took 0.19 times as long as `serial-late` (median over pairs): sooner, as expected.
- 3. one turn or two, both features: `parallel` took 0.89 times as long as `serial` (median over pairs): sooner, **the other way**.
- 4. joining or queueing, code question: `serial` took 0.08 times as long as `queue` (median over pairs): sooner, as expected.
- 5. joining or queueing, progress question: `serial` took 0.10 times as long as `queue` (median over pairs): sooner, as expected.

### What else would count against each idea

The limits were set in advance. For right answers and passing runs: the counts, and the mean difference of the shares over pairs in percentage points with its 95 % interval; it counts only if all of the interval is below 0.

| against | would count | found | is it so? |
| --- | --- | --- | --- |
| answering early | fewer right answers to the code question than in `serial-late` | 69 against 70, of 70 each; -1 points [-5, +0] | no |
| answering early | fewer right answers to the progress question than in `serial-late` | 70 against 70, of 70 each; +0 points [+0, +0] | no |
| answering early | fewer runs pass than in `serial-late` | 59 against 62, of 70 each; -4 points [-11, +2] | no |
| answering early | both features take over 1.10 times as long as in `serial-late`, and the interval is above 1 | 1.11 [0.93, 1.21] | no |
| joining instead of waiting | fewer right answers to the code question than in `queue` | 69 against 70, of 70 each; -1 points [-5, +0] | no |
| joining instead of waiting | fewer right answers to the progress question than in `queue` | 70 against 70, of 70 each; +0 points [+0, +0] | no |
| joining instead of waiting | fewer runs pass than in `queue` | 59 against 62, of 70 each; -4 points [-13, +2] | no |
| joining instead of waiting | both features take over 1.10 times as long as in `queue`, and the interval is above 1 | 0.86 [0.73, 0.97] | no |

## The same, without the pairs of the probes' tasks

24 of 35 pairs. Early answers, which `serial` has and `serial-late` has not, were developed after probes on go_chi_task/task26, pallets_jinja_task/task1559, pallets_jinja_task/task1621, with another model. A second look, with no say in the verdict.

| comparison | measure | conditions | median ratio [95 % interval] | Hodges-Lehmann | pairs shorter / longer / all | p | p, Holm |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1. answering early, code question | C's answer (code), s | serial / serial-late | 0.16 [0.06, 0.38] | 0.15 | 22 / 2 / 24 | 0.0010 | 0.0029 |
| 2. answering early, progress question | D's answer (progress), s | serial / serial-late | 0.21 [0.08, 0.87] | 0.27 | 18 / 6 / 24 | 0.0176 | 0.0352 |
| 3. one turn or two, both features | A and B both finished, s | parallel / serial | 0.89 [0.77, 0.99] | 0.87 | 17 / 7 / 24 | 0.0288 | 0.0352 |
| 4. joining or queueing, code question | C's answer (code), s | serial / queue | 0.07 [0.03, 0.18] | 0.07 | 24 / 0 / 24 | 0.0005 | 0.0024 |
| 5. joining or queueing, progress question | D's answer (progress), s | serial / queue | 0.07 [0.04, 0.39] | 0.11 | 24 / 0 / 24 | 0.0005 | 0.0024 |

- 1. answering early, code question: `serial` took 0.16 times as long as `serial-late` (median over pairs): sooner, as expected.
- 2. answering early, progress question: `serial` took 0.21 times as long as `serial-late` (median over pairs): sooner, as expected.
- 3. one turn or two, both features: `parallel` took 0.89 times as long as `serial` (median over pairs): sooner, **the other way**.
- 4. joining or queueing, code question: `serial` took 0.07 times as long as `queue` (median over pairs): sooner, as expected.
- 5. joining or queueing, progress question: `serial` took 0.07 times as long as `queue` (median over pairs): sooner, as expected.

## The same, without the blocks in which a call was refused (HTTP 429 or 529)

A second look, with no say in the verdict, because refusals can depend on the condition: 70 of 70 blocks.

| comparison | measure | conditions | median ratio [95 % interval] | Hodges-Lehmann | pairs shorter / longer / all | p | p, Holm |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1. answering early, code question | C's answer (code), s | serial / serial-late | 0.19 [0.08, 0.31] | 0.17 | 31 / 4 / 35 | 0.0001 | 0.0004 |
| 2. answering early, progress question | D's answer (progress), s | serial / serial-late | 0.19 [0.10, 0.84] | 0.28 | 26 / 9 / 35 | 0.0020 | 0.0040 |
| 3. one turn or two, both features | A and B both finished, s | parallel / serial | 0.89 [0.75, 0.99] | 0.87 | 24 / 11 / 35 | 0.0150 | 0.0150 |
| 4. joining or queueing, code question | C's answer (code), s | serial / queue | 0.08 [0.04, 0.26] | 0.09 | 34 / 1 / 35 | < 0.0001 | 0.0003 |
| 5. joining or queueing, progress question | D's answer (progress), s | serial / queue | 0.10 [0.05, 0.17] | 0.12 | 32 / 3 / 35 | < 0.0001 | 0.0003 |

- 1. answering early, code question: `serial` took 0.19 times as long as `serial-late` (median over pairs): sooner, as expected.
- 2. answering early, progress question: `serial` took 0.19 times as long as `serial-late` (median over pairs): sooner, as expected.
- 3. one turn or two, both features: `parallel` took 0.89 times as long as `serial` (median over pairs): sooner, **the other way**.
- 4. joining or queueing, code question: `serial` took 0.08 times as long as `queue` (median over pairs): sooner, as expected.
- 5. joining or queueing, progress question: `serial` took 0.10 times as long as `queue` (median over pairs): sooner, as expected.

## The same, only blocks with an even speed of the model server

A second look, with no say in the verdict: the runs whose output speed before B's request is within 25% of the median of all 4 conditions, 255.2 tokens/s, in each of them: 67 of 70 blocks, from 35 pairs.

| comparison | measure | conditions | median ratio [95 % interval] | Hodges-Lehmann | pairs shorter / longer / all | p | p, Holm |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1. answering early, code question | C's answer (code), s | serial / serial-late | 0.22 [0.08, 0.36] | 0.18 | 31 / 4 / 35 | 0.0001 | 0.0004 |
| 2. answering early, progress question | D's answer (progress), s | serial / serial-late | 0.19 [0.10, 0.87] | 0.28 | 26 / 9 / 35 | 0.0045 | 0.0090 |
| 3. one turn or two, both features | A and B both finished, s | parallel / serial | 0.89 [0.76, 1.00] | 0.87 | 24 / 11 / 35 | 0.0115 | 0.0115 |
| 4. joining or queueing, code question | C's answer (code), s | serial / queue | 0.08 [0.04, 0.26] | 0.10 | 34 / 1 / 35 | < 0.0001 | 0.0003 |
| 5. joining or queueing, progress question | D's answer (progress), s | serial / queue | 0.10 [0.05, 0.17] | 0.12 | 32 / 3 / 35 | < 0.0001 | 0.0003 |

- 1. answering early, code question: `serial` took 0.22 times as long as `serial-late` (median over pairs): sooner, as expected.
- 2. answering early, progress question: `serial` took 0.19 times as long as `serial-late` (median over pairs): sooner, as expected.
- 3. one turn or two, both features: `parallel` took 0.89 times as long as `serial` (median over pairs): sooner, **the other way**.
- 4. joining or queueing, code question: `serial` took 0.08 times as long as `queue` (median over pairs): sooner, as expected.
- 5. joining or queueing, progress question: `serial` took 0.10 times as long as `queue` (median over pairs): sooner, as expected.

## The condition of H4: do calls that overlap slow each other down?

| calls of the same size | calls | whole time, median (s) | output tokens, median | refused (HTTP 429 or 529) | failed | reasons |
| --- | --- | --- | --- | --- | --- | --- |
| alone | 70 | 1.77 | 219 | 0 | 0 | none |
| 2 at once | 140 | 1.81 | 219 | 0 | 0 | none |
| 3 at once | 210 | 1.87 | 219 | 0 | 0 | none |

Each call has 120 s in all. One that failed counts as 120 s, alone or at once.

| whole time | median ratio over blocks [95 % interval] |
| --- | --- |
| two at once / alone | 1.01 [0.98, 1.07] |
| three at once / alone | 1.06 [1.01, 1.08] |
| **at once / alone** | 1.05 [1.02, 1.07] |

70 of 70 blocks are compared. The condition holds if the interval of the last line lies below 1.10, and does not if it lies above. It **holds**: this service hardly slows calls that overlap, so H4 says something about more machines, too.

## An own turn for a quick question

Described, not tested.

| comparison | measure | conditions | median ratio [95 % interval] | Hodges-Lehmann | pairs shorter / longer / all |
| --- | --- | --- | --- | --- | --- |
| the code question | C's answer (code), s | parallel / serial | 0.32 [0.25, 0.49] | 0.34 | 34 / 1 / 35 |
| the progress question | D's answer (progress), s | parallel / serial | 0.39 [0.26, 0.50] | 0.38 | 30 / 5 / 35 |

- the code question: **the whole interval lies on the side of `parallel`. Own turns answered it sooner,** and the abstract has to say so.
- the progress question: **the whole interval lies on the side of `parallel`. Own turns answered it sooner,** and the abstract has to say so.

## The comparisons named in advance, only the 23 pairs of the earlier studies

Described, not tested.

| comparison | measure | conditions | median ratio [95 % interval] | Hodges-Lehmann | pairs shorter / longer / all |
| --- | --- | --- | --- | --- | --- |
| 1. answering early, code question | C's answer (code), s | serial / serial-late | 0.24 [0.06, 0.74] | 0.20 | 19 / 4 / 23 |
| 2. answering early, progress question | D's answer (progress), s | serial / serial-late | 0.19 [0.10, 0.84] | 0.30 | 17 / 6 / 23 |
| 3. one turn or two, both features | A and B both finished, s | parallel / serial | 0.83 [0.74, 0.99] | 0.85 | 17 / 6 / 23 |
| 4. joining or queueing, code question | C's answer (code), s | serial / queue | 0.09 [0.03, 0.36] | 0.12 | 22 / 1 / 23 |
| 5. joining or queueing, progress question | D's answer (progress), s | serial / queue | 0.11 [0.06, 0.41] | 0.16 | 20 / 3 / 23 |

## Described, not tested

| median over runs | serial | serial-late | parallel | queue | serial-late / serial, over pairs [95 %] | parallel / serial, over pairs [95 %] | queue / serial, over pairs [95 %] |
| --- | --- | --- | --- | --- | --- | --- | --- |
| C's answer (code), s | 12.5 | 87.9 | 4.0 | 177.5 | 5.39 [3.27, 13.04] | 0.32 [0.25, 0.49] | 11.98 [3.87, 24.05] |
| D's answer (progress), s | 11.2 | 58.0 | 4.1 | 151.1 | 5.36 [1.19, 10.01] | 0.39 [0.26, 0.50] | 9.92 [5.88, 19.47] |
| A and B both finished, s | 164.2 | 148.0 | 154.3 | 233.2 | 0.90 [0.83, 1.08] | 0.89 [0.75, 0.99] | 1.17 [1.03, 1.37] |
| A finished, s | 156.2 | 143.6 | 104.3 | 125.0 | 0.91 [0.79, 1.13] | 0.70 [0.60, 0.81] | 0.73 [0.53, 0.92] |
| A's answer (feature 1), s | 118.8 | 143.6 | 104.3 | 125.0 | 1.07 [0.95, 1.42] | 0.92 [0.71, 1.07] | 0.99 [0.78, 1.04] |
| C's first token, s | 6.1 | 6.4 | 1.1 | 174.7 | 1.16 [0.90, 1.31] | 0.17 [0.12, 0.35] | 21.24 [12.02, 42.69] |
| D's first token, s | 7.7 | 3.3 | 1.2 | 148.7 | 0.74 [0.53, 1.08] | 0.18 [0.13, 0.27] | 15.43 [9.90, 35.42] |
| C's file first named in the agent's words, s | 12.5 | 32.3 | 4.0 | 172.9 | 1.65 [1.34, 4.34] | 0.32 [0.25, 0.47] | 11.10 [3.74, 19.69] |
| C's file first named in its words or calls, s | 12.5 | 26.7 | 3.8 | 172.9 | 1.64 [1.31, 4.34] | 0.38 [0.25, 0.43] | 11.10 [3.87, 21.37] |
| model calls | 29.5 | 27.5 | 41.0 | 42.5 | 0.91 [0.79, 0.99] | 1.28 [1.14, 1.45] | 1.33 [1.17, 1.47] |
| input tokens | 670,181.0 | 603,397.0 | 1,035,520.0 | 1,163,443.0 | 0.95 [0.80, 1.09] | 1.40 [1.30, 1.55] | 1.57 [1.22, 2.06] |
| output tokens | 27,201.5 | 24,440.0 | 34,492.0 | 36,389.5 | 0.95 [0.82, 1.08] | 1.22 [0.94, 1.46] | 1.14 [0.94, 1.28] |
| cached input tokens | 578,304.0 | 509,440.0 | 918,400.0 | 1,026,304.0 | 0.96 [0.78, 1.09] | 1.42 [1.28, 1.57] | 1.63 [1.24, 2.16] |
| cost, $0.000001 | 4,912.1 | 4,613.2 | 7,201.7 | 6,919.1 | 0.91 [0.79, 1.06] | 1.22 [1.09, 1.45] | 1.20 [1.08, 1.34] |

What sharing costs the one who was first is in the line "A's answer": from A's request to the answer that names it. In a shared turn "A finished" is the end of that turn, which goes on for the others.

### Long waits for an answer

Looked at because the benefit of an own turn may lie in the rare long wait: a message that joins a turn waits for the end of the running step, and one in a queue for the end of all work before it. No verdict rests on this.

| C and D together | questions | 90th percentile, s | longest, s | over 30 s | over 60 s | over 120 s |
| --- | --- | --- | --- | --- | --- | --- |
| serial-late | 140 | 598.4 | 1,515.6 | 61% | 52% | 44% |
| serial | 140 | 37.0 | 89.4 | 14% | 2% | 0% |
| parallel | 140 | 6.4 | 46.3 | 1% | 0% | 0% |
| queue | 140 | 701.5 | 1,875.7 | 79% | 71% | 59% |

| `serial` | questions | median, s | 90th percentile, s | longest, s |
| --- | --- | --- | --- | --- |
| sent until the model read it | 140 | 5.4 | 21.1 | 36.1 |
| read until answered | 140 | 4.2 | 21.3 | 57.4 |

| `queue` | questions | median, s | 90th percentile, s | longest, s |
| --- | --- | --- | --- | --- |
| asked until the model read it | 140 | 159.6 | 696.0 | 1,871.1 |
| read until answered | 140 | 3.7 | 5.7 | 9.8 |

| runs in which | serial | serial-late | parallel | queue |
| --- | --- | --- | --- | --- |
| both features pass their tests | 59 of 70 | 62 of 70 | 61 of 70 | 62 of 70 |
| A and B both finished | 70 of 70 | 70 of 70 | 70 of 70 | 70 of 70 |
| code question answered | 70 of 70 | 70 of 70 | 70 of 70 | 70 of 70 |
| code answer right: it names what it must | 69 of 70 | 70 of 70 | 70 of 70 | 70 of 70 |
| ... for the code | 69 of 70 | 70 of 70 | 70 of 70 | 70 of 70 |
| ... for the code, and nothing wrong beside it (strict) | 64 of 70 | 5 of 70 | 67 of 70 | 68 of 70 |
| code answer is also the answer to somebody else | 2 of 70 | 65 of 70 | 0 of 70 | 3 of 70 |
| code question sent while A or B was not finished | 65 of 70 | 66 of 70 | 64 of 70 | 66 of 70 |
| code question met no running turn | 5 of 70 | 4 of 70 | 6 of 70 | 4 of 70 |
| code answer had come before, word for word, but named nobody: timed at the repeat | 1 of 70 | 8 of 70 | 0 of 70 | 0 of 70 |
| code question had a turn of its own | 5 of 70 | 5 of 70 | 70 of 70 | 70 of 70 |
| ... which edited a file | 0 of 70 | 0 of 70 | 1 of 70 | 0 of 70 |
| ... which ran shell commands (a person has to look) | 5 of 70 | 5 of 70 | 67 of 70 | 65 of 70 |
| progress question answered | 70 of 70 | 70 of 70 | 70 of 70 | 70 of 70 |
| progress answer right: it names what it must | 70 of 70 | 70 of 70 | 70 of 70 | 70 of 70 |
| ... for the code | 68 of 70 | 70 of 70 | 70 of 70 | 70 of 70 |
| ... for the code, and nothing wrong beside it (strict) | 64 of 70 | 27 of 70 | 70 of 70 | 70 of 70 |
| progress answer is also the answer to somebody else | 2 of 70 | 46 of 70 | 0 of 70 | 0 of 70 |
| progress question sent while A or B was not finished | 56 of 70 | 47 of 70 | 54 of 70 | 57 of 70 |
| progress question met no running turn | 14 of 70 | 23 of 70 | 16 of 70 | 12 of 70 |
| progress answer had come before, word for word, but named nobody: timed at the repeat | 0 of 70 | 7 of 70 | 0 of 70 | 0 of 70 |
| progress question had a turn of its own | 14 of 70 | 24 of 70 | 70 of 70 | 70 of 70 |
| ... which edited a file | 0 of 70 | 0 of 70 | 0 of 70 | 0 of 70 |
| ... which ran shell commands (a person has to look) | 13 of 70 | 23 of 70 | 61 of 70 | 70 of 70 |
| B sent before A was finished | 64 of 70 | 67 of 70 | 64 of 70 | 65 of 70 |
| B's request was handled in A's turn | 64 of 70 | 64 of 70 | 0 of 70 | 0 of 70 |
| a message never left the queue | 0 of 70 | 0 of 70 | 0 of 70 | 0 of 70 |

Edits by a question's turn are counted again from the raw records (`driver.json`). In 1 of 280 runs this number differs from the one in `results.jsonl`, which left out steps with several edits.

An answer is right if it names what it must, whatever else it names. One that also answers somebody else, which is common in `serial`, can name files for that reason, and the strict grade does not forgive this. `answers.json` of each attempt has the full texts.

### Was it the same for every condition?

| condition | runs with failures of the model server | failures | discarded attempts with them | failures in these | B's start off by, median (s) | largest (s) | speed of the clock off by, largest | clock moved in all by, largest (s) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| serial | 0 of 70 | 0 | 0 of 0 | 0 | 0.03 | 0.08 | 0.01% | 0.12 |
| serial-late | 0 of 70 | 0 | 0 of 1 | 0 | 0.03 | 0.06 | 0.02% | 0.06 |
| parallel | 0 of 70 | 0 | 0 of 0 | 0 | 0.03 | 0.08 | 0.01% | 0.04 |
| queue | 0 of 70 | 0 | 0 of 0 | 0 | 0.02 | 0.09 | 0.01% | 0.08 |

The tool repeats a call that fails at the server, so a run with failures can be a good one that took longer. If the time limit comes while a turn's latest call has failed, the attempt is discarded.

Not so if that call was refused as one too many (HTTP 429 or 529): then the run counts, and the request as the time limit.

| condition | C or D off its time by, largest (s) | counted although the clock drifted |
| --- | --- | --- |
| serial | 0.08 | 1 |
| serial-late | 0.07 | 0 |
| parallel | 0.08 | 0 |
| queue | 0.09 | 0 |

### The hosted model

- answers by upstream provider, all attempts: Baidu 11660
- calls refused as too many (HTTP 429 or 529), all attempts: 0, in 0 of 281 attempts
- cost of all 12081 calls, those of discarded attempts and before the blocks included: $2.5328
- their tokens: 345,386,908 input, 309,684,480 of them cached, 16,533,997 output, 13,992,779 of them reasoning
- calls refused as too many (HTTP 429 or 529): 0

| condition | runs | calls refused (HTTP 429 or 529) | runs with one | waited after them in all, s | longest in a run, s | calls, median | input tokens, median | output tokens, median | of them reasoning, median | output tokens/s while writing | cached share of the input | $ per run, median | $ per run, mean |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| serial | 70 | 0 | 0 | 0 | 0 | 30 | 670,181 | 27,202 | 21,074 | 239.6 | 88.9% | 0.00491 | 0.00784 |
| serial-late | 70 | 0 | 0 | 0 | 0 | 28 | 603,397 | 24,440 | 17,756 | 241.7 | 88.1% | 0.00461 | 0.00765 |
| parallel | 70 | 0 | 0 | 0 | 0 | 41 | 1,035,520 | 34,492 | 26,366 | 240.0 | 90.0% | 0.00720 | 0.00961 |
| queue | 70 | 0 | 0 | 0 | 0 | 42 | 1,163,443 | 36,390 | 28,872 | 239.9 | 91.7% | 0.00692 | 0.0104 |

Runs that count. The waiting is from a refusal until the same turn calls again. A call that the tool gave up has no tokens and no cost here.

| place in the block | runs | cached tokens of A's first call, median | most | its input tokens, median |
| --- | --- | --- | --- | --- |
| 1 | 70 | 4,608 | 6,656 | 6,674 |
| 2 | 70 | 4,608 | 6,912 | 6,690 |
| 3 | 70 | 4,608 | 6,912 | 6,668 |
| 4 | 70 | 6,144 | 6,912 | 6,676 |

### Calls of tools that the model wrote as text

| condition | runs | calls written as text | of all calls | in a run, median | runs with at least one | turns that ended by `tool_error` |
| --- | --- | --- | --- | --- | --- | --- |
| serial | 70 | 285 | 11.5% | 3 | 65 of 70 | 0 |
| serial-late | 70 | 279 | 12.6% | 3 | 64 of 70 | 0 |
| parallel | 70 | 373 | 11.7% | 4 | 68 of 70 | 0 |
| queue | 70 | 358 | 10.3% | 4 | 70 of 70 | 0 |

Runs that count. The model wrote these calls as plain text (`<｜DSML｜ calls> ...`) instead of in the form that the service understands, and the tool asked again, in every condition in the same way. They are counted in the tool's own records (`failures.jsonl` in the raw data of a run). A turn can end by `tool_error` for another reason, too.

### Attempts that do not count

| condition | attempts | harness errors | interrupted | reasons |
| --- | --- | --- | --- | --- |
| serial | 70 | 0 | 0 | none |
| serial-late | 71 | 1 | 0 | this machine's clock moved by 1.5 s in all 1 |
| parallel | 70 | 0 | 0 | none |
| queue | 70 | 0 | 0 | none |

## Each pair (runs passed / runs done; right answers to C, D)

| task | features | serial | serial-late | parallel | queue |
| --- | --- | --- | --- | --- | --- |
| pallets_click_task/task2800 | 2 + 7 | 2/2; 1, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_jinja_task/task1465 | 2 + 3 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_click_task/task2068 | 6 + 7 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pillow_task/task68 | 1 + 5 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_jinja_task/task1559 | 1 + 8 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_jinja_task/task1621 | 6 + 7 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| huggingface_datasets_task/task6252 | 4 + 6 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pillow_task/task290 | 2 + 3 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| dspy_task/task8394 | 3 + 5 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_click_task/task2068 | 2 + 10 | 2/2; 2, 2 | 1/2; 2, 2 | 1/2; 2, 2 | 1/2; 2, 2 |
| pillow_task/task290 | 4 + 5 | 1/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pillow_task/task25 | 1 + 5 | 0/2; 2, 2 | 0/2; 2, 2 | 0/2; 2, 2 | 0/2; 2, 2 |
| pallets_jinja_task/task1559 | 4 + 10 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_click_task/task2956 | 1 + 8 | 2/2; 2, 2 | 1/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_click_task/task2068 | 7 + 10 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_click_task/task2068 | 5 + 7 | 1/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_jinja_task/task1621 | 4 + 5 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_click_task/task2800 | 6 + 7 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_click_task/task2068 | 5 + 11 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 1/2; 2, 2 |
| pallets_jinja_task/task1621 | 1 + 6 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_jinja_task/task1559 | 6 + 9 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_jinja_task/task1621 | 3 + 5 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pillow_task/task25 | 2 + 3 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| huggingface_datasets_task/task3997 | 2 + 4 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| samuelcolvin_dirty_equals_task/task43 | 2 + 3 | 0/2; 2, 2 | 1/2; 2, 2 | 0/2; 2, 2 | 1/2; 2, 2 |
| pillow_task/task290 | 3 + 5 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| dottxt_ai_outlines_task/task1655 | 6 + 7 | 0/2; 2, 2 | 1/2; 2, 2 | 0/2; 2, 2 | 2/2; 2, 2 |
| pallets_jinja_task/task1621 | 2 + 9 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_jinja_task/task1621 | 4 + 10 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| dspy_task/task8394 | 3 + 4 | 1/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 1/2; 2, 2 |
| pallets_jinja_task/task1465 | 2 + 6 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| pallets_jinja_task/task1559 | 4 + 8 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| dottxt_ai_outlines_task/task1655 | 7 + 10 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
| samuelcolvin_dirty_equals_task/task43 | 3 + 7 | 0/2; 2, 2 | 0/2; 2, 2 | 0/2; 2, 2 | 0/2; 2, 2 |
| go_chi_task/task26 | 1 + 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 | 2/2; 2, 2 |
