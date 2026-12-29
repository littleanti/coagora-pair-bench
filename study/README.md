# The study: pair list, results, and how they were counted

The data behind experiment E5 ("paired tasks") of the Coagora paper.

```sh
python study/analyse.py            # every E5 result of the paper; standard library only, a few seconds
python study/analyse.py --blocks   # also one line per block
```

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
| `void.py`, `rescore.py` | the scripts used for rules 1 and 2, as they were run; their paths are those of the study's machine |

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
   `report.md` misses these failures and says 0. The run is among the 115 blocks, not among the 62.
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
   its three conditions) is kept if all three runs lie within 25 % of the median of the 345 runs. 62 of 115 blocks are
   kept, from 19 of the 23 pairs. Of the runs outside (33 `separate`, 33 `serial`, 21 `parallel`), 58 were faster and 28
   slower; one had no measurable call.

The paper's Table I uses the 62 blocks; its text also gives the numbers for all 115. `analyse.py` prints both, and those
of the harness's rule without rules 2 and 3. The paper's criterion for a difference is that all five repetitions of one
condition lie on the same side of all five of the other. By it, the conditions never differ in passing runs. In the time
until both requests are finished, `serial` < `separate` < `parallel` holds over the 115 blocks. Over the 62, the order is
the same within each repetition, but only `serial` < `parallel` meets the criterion.

## Limits

One model on one server, which other people used at the same time; one benchmark, reduced to pairs whose features the
agent solves alone; two scripted people. In three of the four attempts that hit the time limit, one model call never
returned; no error was recorded, so they count. The model server was down from 2026-12-26 16:35 to the evening of
2026-12-27 (KST), during the second repetition, and was then started again. The files here name only the model's family
and version; the quantization is taken from the server's own model name, which was the same in the experiments of
2026-12-24 and after the study.
