# The study's frozen pair list

`pairs.json` was written by `pairbench select` on 2026-12-25, after the pilot and before the first run of the comparison. It is not changed after that.

| | |
| --- | --- |
| Harness | commit `cb98fe7` of this repository |
| Tool under test | Coagora `1aaf6170` (`10.189.0+pt.26`) |
| Model | GLM-5.3-Flash on one on-premise server |
| Candidate pairs | 50; 35 left after the checks that need no model |
| Pilot | 56 features tried alone, 44 kept (a feature that fails its first run is dropped; one that passes needs 2 of 3) |
| Pairs in the comparison | 23, which is every pair left after the pilot |
| B's request after A's | 40 s (a quarter of the median time of the pilot runs that passed, by the rule in the main README) |
| Planned runs | 23 pairs x 3 conditions x 5 repetitions = 345 |

The file also holds the settings of the runs, the reasons for the features left out, and the sha256 of its own content.
