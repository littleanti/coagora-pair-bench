# The study: pair list, results, and how they were counted

The data behind experiment E5 ("paired tasks") of the Coagora paper.

```sh
python study/analyse.py            # every E5 result of the paper; standard library only, a few seconds
python study/analyse.py --blocks   # also one line per block
python study/more.py               # steps, refused writes, and an estimate; see below
```

Some numbers were corrected on 2026-12-29: see [Corrections](#corrections).

| | |
| --- | --- |
| Harness | commit `cb98fe7` of this repository |
| Tool under test | [Coagora](https://github.com/littleanti/Coagora) `1aaf6170` (`10.189.0+pt.26`) |
| Model | GLM-5.3-Flash in a 4-bit mixed-precision quantization (oQ4), served by oMLX on one on-premise Apple M3 Ultra |
| Candidate pairs | 50 (CooperBench's *flash* subset); 35 left after the checks that need no model |
| Pilot | 56 features tried alone, 44 kept (a feature that fails its first run is dropped; one that passes needs 2 of 3) |
| Pairs in the comparison | 23, which is every pair left after the pilot |
| B's request after A's | 40 s (a quarter of the median time of the pilot runs that passed, by the rule in the main README) |
| Runs | 23 pairs x 3 conditions x 5 repetitions = 345, made from 2026-12-25 to 2026-12-29 |

## Files

| file | content |
| --- | --- |
| `pairs.json` | the pair list, written by `pairbench select` on 2026-12-25, after the pilot and before the first run of the comparison, and not changed since. It also holds the settings, the reasons for the features left out, and the sha256 of its own content |
| `config.json` | the settings and the exact packages of the runs |
| `results.jsonl` | one line per attempt, 360 in all; the fields are explained in the main README. 345 attempts count, 15 have a `harness_error`. Two interrupted attempts (one pause, one end for lack of memory) have no line, only empty folders in the archive |
| `rescored.json` | the scores of the eight attempts that count although the harness threw them away (rule 2) |
| `report.md` | the harness's own report. It follows the harness's rule only, so its numbers differ slightly from the paper's |
| `raw.tar.xz` | per attempt: the patches, the merge, the test output, what the scripted people did, and the tool's session files with the whole conversation (4 MB, 150 MB unpacked). Left out: the room logs, which hold the rooms' access tokens, and three small files of the tool's own bookkeeping |
| `analyse.py` | computes the numbers from these files |
| `more.py` | computes three more groups of numbers from them |
| `void.py`, `rescore.py` | the scripts used for rules 1 and 2, as they were run; their paths are those of the study's machine |

`more.py` computes the lengths of steps in `serial` runs (a step is one model call and the tools it asks for); lock waits
and refused whole-file writes in `parallel` runs, with who had changed each file; and an **estimate** of how long
`parallel` would have taken if overlapping model calls had not slowed each other. It replays each run's own calls with
times fitted to `serial` calls; `serial` replayed in this way takes 1.04 times its measured time (median, kept blocks).

The pilot's runs are not here, only their outcome in `pairs.json`. The patches and conversations contain code of the
projects in CooperBench, which keep their own licences.

## How runs were counted

The harness repeats an attempt that says nothing, for example because the model server could not be reached. Three rules
were added while the comparison was running. **None of them was fixed before it began.**

1. **Cut off by the model server (2026-12-26).** On that day the server went down, and the harness counted two attempts
   whose requests had ended with "LLM call failed" (one `separate`, one `serial`). They were voided by hand, in whatever
   condition and with whatever outcome, and made again. In `results.jsonl` they carry `voided`. Both had counted as
   failures; both repeats passed. **One counted run also had server errors:** in `go_chi_task/task26` 1+2, `separate`,
   repetition 2, 12 calls failed because the server was out of memory; the tool tried again and the run passed.
   `report.md` misses these failures and says 0. The run is among the 115 blocks, not among the 61.
2. **Thrown away for slow clock drift (2026-12-25 and 2026-12-28).** The harness throws an attempt away if the time of
   day moves by more than 0.1 s against the hardware clock. This machine's clock drifts by about 0.05 ms per second, so
   the check removes long attempts and thereby favours the condition with the longest ones, `parallel`. An attempt
   thrown away only for such drift (under 0.1 ms per second, normal clock speed) is therefore scored from its saved
   patches, and the first one counts instead of its repeat. This concerns eight runs, six `parallel` and two
   `separate`; four of the eight had hit the time limit. One attempt with a real jump of 1.7 s stays out. As a control,
   the eight repeats were scored again in the same way: all eight verdicts stayed the same. The results of the first
   repetition had been seen when this rule was made, and its limit of 0.1 ms was set on 2026-12-28, after the 1.7 s jump.
3. **Server speed (2026-12-25, after 79 attempts: all of the first repetition, whose results had been seen, and part of
   the second).** Other people used the model
   server too. The rule uses no result of a run, only the server's speed *before B's request*, when all conditions still
   do the same: output tokens divided by the time from first to last token, over the calls that end within 38 s of A's
   first call, have at least 20 output tokens, and take over 0.2 s to write them. A *block* (one pair, one repetition,
   its three conditions) is kept if all three runs lie within 25 % of the median of the 345 runs. 61 of 115 blocks are
   kept, from 19 of the 23 pairs. Of the runs outside (33 `separate`, 33 `serial`, 22 `parallel`), 59 were faster and 28
   slower; one had no measurable call.

The paper's Table I uses the 61 blocks; its text also gives the numbers for all 115. `analyse.py` prints both, and those
of the harness's rule without rules 2 and 3. The paper's criterion for a difference is that all five repetitions of one
condition lie on the same side of all five of the other. By it, the conditions never differ in passing runs. In the time
until both requests are finished, `serial` < `separate` < `parallel` holds over the 115 blocks. Over the 61, the order is
the same within each repetition, but only `serial` < `parallel` meets the criterion.

## Corrections

**2026-12-29: when a model call ended.** The tool writes a line of `turns.jsonl` after it has run the tools that the call
asked for. `analyse.py` took the time of that line for the end of the call, so every call seemed to begin and end later
than it did, by the time its tools took (`tool_ms`; median 0.02 s, over 1 s for 4 % of the calls). It now subtracts that
time. No rule was changed.

Rule 3 looks at the calls that end within 38 s, so one block is no longer kept: `dottxt_ai_outlines_task/task1655` 6+7,
repetition 4. In its `parallel` run, a call ended after 34.6 s and its shell command took 3.8 s more, so it was counted
as ending after 38.4 s. With this call, the run's early speed is 87 tokens/s instead of 49, too far from the median of
53.7. The other numbers changed because this block is missing; only the overlap of calls and the early speeds also
changed by themselves. **No conclusion changed:** which conditions differ by the paper's criterion, and the order of the
three in every repetition, are as before.

| kept blocks (Table I) | before | now |
| --- | --- | --- |
| blocks; in repetition 4 | 62; 14 | 61; 13 |
| runs outside 25 %: `parallel`; faster | 21; 58 | 22; 59 |
| early speed, median of the 345 runs, tokens/s | 53.6 | 53.7 |
| passed: `separate`, `serial`, `parallel` | 51, 53, 55 of 62 | 51, 52, 55 of 61 |
| both finished, median, s: `separate`, `serial`, `parallel` | 389.45, 198.41, 555.12 | 416.81, 198.41, 557.42 |
| - in repetition 4 | 389.45, 180.60, 534.65 | 416.81, 182.09, 664.06 |
| A finished, median, s | 248.48, 198.41, 401.84 | 248.48, 198.41, 408.99 |
| - in repetition 4 | 267.58, 180.60, 401.84 | 291.93, 182.09, 408.99 |
| both finished, `parallel` / `serial`: median ratio; `parallel` later | 2.38; 55 of 62 | 2.41; 54 of 61 |
| both finished, `parallel` / `separate`: median ratio; `parallel` later | 1.43; 49 of 61 | 1.43; 49 of 60 |
| B's first token sooner under `parallel` than under `serial` | 22 of 62 | 22 of 61 |
| model calls: `separate`, `serial`, `parallel` | 39, 16, 30 | 40, 17, 31 |
| input tokens per run, thousands | 544.6, 275.4, 783.4 | 544.7, 277.6, 784.2 |
| input tokens per call | 13658.5, 19532.5, 21290.8 | 13695.0, 19551.0, 21464.0 |
| uncached input tokens per call | 2411.2, 2640.8, 3283.8 | 2415.5, 2638.0, 3279.0 |
| call time that overlaps, % | 71.6, 0.0, 87.4 | 71.7, 0.0, 88.5 |
| B's request to its first token, s | 9.0, 14.7, 17.0 | 9.0, 14.9, 17.0 |
| first token of a call, s | 8.8, 6.4, 15.3 | 8.9, 6.4, 15.8 |
| output tokens per second of a call | 34.3, 60.7, 32.7 | 32.9, 60.8, 32.7 |

Over all 115 blocks, only the overlap of calls in `parallel` changed: from 85.3 % to 85.2 %, and by the harness's rule from
85.6 % to 85.7 %. `report.md` does not use the times of calls and is unchanged.

## Limits

One model on one server, which other people used at the same time; one benchmark, reduced to pairs whose features the
agent solves alone; two scripted people. In three of the four attempts that hit the time limit, one model call never
returned; no error was recorded, so they count. The model server was down from 2026-12-26 16:35 to the evening of
2026-12-27 (KST), during the second repetition, and was then started again. The files here name only the model's family
and version; the quantization is taken from the server's own model name, which was the same in the experiments of
2026-12-24 and after the study.
