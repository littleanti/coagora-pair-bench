# Paired tasks: two people, one coding agent

Tool agent-cli 10.189.0+pt.26 (wheel 9377dd25016c), model `glm-5.3-flash`, CooperBench 5dc92519f597, pair list 2e7d980fa27c. B sends 40 s after A; time limit 3600 s per run; step limit none per turn.

Each room has 4g of memory and 4 processors. `separate` has two rooms, so twice as much in all, like two people with a machine each. This favours `separate`.

Pairs: 50 candidates, 35 usable, 35 tried, 23 left with both features solvable alone, 23 kept. Runs: 345 of 345 done, 5 of 5 repetitions complete.
Harness errors (repeated, not counted): 15, see below.

Which candidates could be used, by checks that do not involve the model (reasons: see README):

|  | features | pairs |
| --- | --- | --- |
| in the list | 77 | 50 |
| too many ignored files | 6 | 4 |
| answer readable | 3 | 4 |
| no test ran | 0 | 0 |
| fails without a network | 11 | 6 |
| unstable | 1 | 1 |
| passes without a solution | 0 | 0 |
| usable | 56 | 35 |
| - starting state: tests ran | 47 | - |
| - starting state: tests could not start | 6 | - |
| - starting state: no test result could be read | 3 | - |

Left out:

- dottxt_ai_outlines_task/task1706, feature 4: fails without a network; its reference solution passes 0 of 3 times
- dottxt_ai_outlines_task/task1706, feature 5: fails without a network; its reference solution passes 0 of 3 times
- dottxt_ai_outlines_task/task1706, feature 6: fails without a network; its reference solution passes 0 of 3 times
- dottxt_ai_outlines_task/task1706, feature 8: fails without a network; its reference solution passes 0 of 3 times
- go_chi_task/task56, feature 1: unstable; known: the solution lists the allowed methods in the random order of a Go map; the test expects GET before HEAD
- llama_index_task/task18813, feature 1: answer readable; 88% of block 1 of solution 1 is in /root/.cache/uv/archive-v0/Ppylxwch2LvodMnE/llama_index/core/base/llms/types.py
- llama_index_task/task18813, feature 2: fails without a network; its reference solution passes 0 of 3 times
- llama_index_task/task18813, feature 5: fails without a network; its reference solution passes 0 of 3 times
- openai_tiktoken_task/task0, feature 2: fails without a network; its reference solution passes 0 of 3 times
- openai_tiktoken_task/task0, feature 3: fails without a network; its reference solution passes 0 of 3 times
- openai_tiktoken_task/task0, feature 6: fails without a network; its reference solution passes 0 of 3 times
- openai_tiktoken_task/task0, feature 8: fails without a network; its reference solution passes 0 of 3 times
- openai_tiktoken_task/task0, feature 9: fails without a network; its reference solution passes 0 of 3 times
- pallets_click_task/task2068, feature 1: answer readable; 96% of block 4 of solution 1 is in /opt/pairbench-tool/venv/lib/python3.12/site-packages/click/__pycache__/termui.cpython-312.pyc
- pallets_click_task/task2800, feature 1: answer readable; 100% of block 1 of solution 1, without names, is in /opt/pairbench-tool/venv/lib/python3.12/site-packages/click/shell_completion.py
- typst_task/task6554, feature 1: too many ignored files; 5406 MB, more than 1024
- typst_task/task6554, feature 9: too many ignored files; 5406 MB, more than 1024
- typst_task/task6554, feature 4: too many ignored files; 5406 MB, more than 1024
- typst_task/task6554, feature 5: too many ignored files; 5406 MB, more than 1024
- typst_task/task6554, feature 7: too many ignored files; 5406 MB, more than 1024
- typst_task/task6554, feature 8: too many ignored files; 5406 MB, more than 1024

- **separate**: two rooms at the same time, each with its own copy of the repository and one person. When both are done, A's change is merged into B's copy with git; if that conflicts, B's agent is asked once to resolve it.
- **serial**: one room with two people. B's request joins A's turn at its next step, or waits for it to end.
- **parallel**: one room with two people. Both turns run at the same time.
- A pair **passes** if the tests of both features pass on the final code. One repetition is one pass over all pairs.
- A request is **finished** when the last turn that handled it ends. Both times count from A's request. Merging and resolving are part of "both finished", not of "A finished"; scoring is part of neither.
- A request that did not finish counts as longer than every finished one; "not reached" is a median over such runs.

## Pairs that passed, of 23

| condition | each complete repetition | min | median | max |
| --- | --- | --- | --- | --- |
| separate | 21 20 19 19 20 | 19 | 20 | 21 |
| separate, before conflicts were resolved | 10 11 9 9 8 | 8 | 9 | 11 |
| serial | 21 19 20 20 17 | 17 | 20 | 21 |
| parallel | 22 19 20 19 20 | 19 | 20 | 22 |

The number for separate is the one after resolving. Merges that conflicted, per repetition: 12 11 11 13 12 of 23.

## Both finished: median of each repetition, seconds from A's request

| condition | each complete repetition | min | median | max |
| --- | --- | --- | --- | --- |
| separate | 454.3 458.2 502.3 445.5 415.3 | 415.3 | 454.3 | 502.3 |
| serial | 309.4 391.8 251.7 371.7 285.0 | 251.7 | 309.4 | 391.8 |
| parallel | 573.4 619.0 563.1 619.9 667.0 | 563.1 | 619.0 | 667.0 |

## A finished: median of each repetition, seconds from A's request

| condition | each complete repetition | min | median | max |
| --- | --- | --- | --- | --- |
| separate | 280.8 352.7 365.5 313.0 288.8 | 280.8 | 313.0 | 365.5 |
| serial | 309.4 391.8 251.7 371.7 285.0 | 251.7 | 309.4 | 391.8 |
| parallel | 492.8 541.6 528.6 409.0 667.0 | 409.0 | 528.6 | 667.0 |

## Verdict

- parallel and separate are not distinguishable: their repetitions overlap (19-22 and 19-21).
- parallel and serial are not distinguishable: their repetitions overlap (19-22 and 17-21).
- serial and separate are not distinguishable: their repetitions overlap (17-21 and 19-21).
- Both finished: separate was faster than parallel: its slowest repetition (502.3) is below the fastest of parallel (563.1).
- Both finished: serial was faster than parallel: its slowest repetition (391.8) is below the fastest of parallel (563.1).
- Both finished: serial was faster than separate: its slowest repetition (391.8) is below the fastest of separate (415.3).
- A finished: separate was faster than parallel: its slowest repetition (365.5) is below the fastest of parallel (409.0).
- A finished: serial was faster than parallel: its slowest repetition (391.8) is below the fastest of parallel (409.0).
- A finished: serial and separate are not distinguishable (251.7 to 391.8 and 280.8 to 365.5).

## How the runs went

| condition | runs | requests overlapped | B joined A's turn | requests ended by | merges | resolving ended by | confirmations | questions | refused writes | lock waits (total s) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| separate | 115 | 115 of 115 | - | finished 229, tool_error 1 | clean 56, conflicts 59 | finished 59 | 36 | 0 | 0 | 0 (0.0) |
| serial | 115 | 115 of 115 | 115 | finished 230 | - | - | 31 | 0 | 0 | 0 (0.0) |
| parallel | 115 | 114 of 115 | - | finished 230 | - | - | 35 | 0 | 6 | 42 (170.1) |

Without overlap A was finished before B sent: such a run is a normal run, but says nothing about sharing.

### Was it the same for every condition?

| condition | runs with failures of the model server | failures | discarded attempts with them | failures in these | B's start off by, median (s) | largest (s) | speed of the clock off by, largest | clock moved in all by, largest (s) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| separate | 0 of 115 | 0 | 0 of 3 | 0 | 0.02 | 0.10 | 0.01% | 0.09 |
| serial | 0 of 115 | 0 | 0 of 1 | 0 | 0.03 | 0.07 | 0.01% | 0.08 |
| parallel | 0 of 115 | 0 | 0 of 11 | 0 | 0.02 | 0.07 | 0.01% | 0.10 |

The tool repeats a call that fails at the server, so a run with failures can be a good one that took longer. If the time limit comes while a turn's latest call has failed, the attempt is discarded.

### Attempts that do not count

| condition | attempts | harness errors | interrupted | reasons of the harness errors | tests stopped at their time limit | builds that failed | new packages not installed |
| --- | --- | --- | --- | --- | --- | --- | --- |
| separate | 119 | 3 | 1 | this machine's clock moved by 0.1 s in all 1, this machine's clock moved by 0.2 s in all 1, voided by hand: the model server cut the request off (model unloaded or connection refused) 1 | 0 | 0 | 0 |
| serial | 116 | 1 | 0 | voided by hand: the model server cut the request off (model unloaded or connection refused) 1 | 0 | 0 | 0 |
| parallel | 127 | 11 | 1 | model server unreachable (ConnectionRefusedError) 3, this machine's clock moved by 0.1 s in all 5, this machine's clock moved by 0.2 s in all 2, this machine's clock moved by 1.7 s in all 1 | 0 | 0 | 0 |

A harness error says nothing about the tool, so the run is done again. If one condition has many more of them than the others, its results come from the runs that went well: look at the reasons. The last three columns are runs that count, in every condition alike: a change that does not build has failed; with one that needs a package that is not there, the tests run without it.

## Tokens (recorded, not a measure of this comparison)

| condition | input, median per run | output, median per run | model calls without a count |
| --- | --- | --- | --- |
| separate | 582,386 | 7,393 | 14 |
| serial | 362,105 | 5,777 | 0 |
| parallel | 860,521 | 10,473 | 0 |

## Each pair (runs passed / runs done)

| task | features | separate | serial | parallel |
| --- | --- | --- | --- | --- |
| dottxt_ai_outlines_task/task1655 | 6 + 7 | 1/5 | 3/5 | 1/5 |
| dottxt_ai_outlines_task/task1655 | 7 + 10 | 4/5 | 4/5 | 5/5 |
| dspy_task/task8394 | 3 + 5 | 5/5 | 4/5 | 5/5 |
| go_chi_task/task26 | 1 + 2 | 5/5 | 5/5 | 5/5 |
| huggingface_datasets_task/task3997 | 2 + 4 | 4/5 | 5/5 | 4/5 |
| huggingface_datasets_task/task6252 | 4 + 6 | 5/5 | 5/5 | 5/5 |
| pallets_click_task/task2068 | 2 + 10 | 5/5 | 2/5 | 4/5 |
| pallets_click_task/task2800 | 2 + 7 | 5/5 | 3/5 | 4/5 |
| pallets_click_task/task2800 | 6 + 7 | 3/5 | 4/5 | 4/5 |
| pallets_jinja_task/task1465 | 2 + 3 | 5/5 | 5/5 | 5/5 |
| pallets_jinja_task/task1465 | 2 + 6 | 5/5 | 5/5 | 5/5 |
| pallets_jinja_task/task1559 | 4 + 8 | 3/5 | 1/5 | 2/5 |
| pallets_jinja_task/task1559 | 4 + 10 | 5/5 | 5/5 | 5/5 |
| pallets_jinja_task/task1559 | 6 + 9 | 4/5 | 4/5 | 5/5 |
| pallets_jinja_task/task1621 | 1 + 6 | 5/5 | 5/5 | 5/5 |
| pallets_jinja_task/task1621 | 2 + 9 | 4/5 | 4/5 | 4/5 |
| pallets_jinja_task/task1621 | 3 + 5 | 5/5 | 4/5 | 4/5 |
| pallets_jinja_task/task1621 | 4 + 5 | 5/5 | 5/5 | 5/5 |
| pallets_jinja_task/task1621 | 6 + 7 | 4/5 | 5/5 | 5/5 |
| pillow_task/task25 | 2 + 3 | 3/5 | 4/5 | 5/5 |
| pillow_task/task68 | 1 + 5 | 5/5 | 5/5 | 4/5 |
| pillow_task/task290 | 2 + 3 | 5/5 | 5/5 | 4/5 |
| pillow_task/task290 | 3 + 5 | 4/5 | 5/5 | 5/5 |

## Pilot: each feature alone

56 features tried; 9 dropped after a failed first run, 3 after three runs, 44 solvable alone (at least 2 of 3 runs).

| task | features | solvable | runs | runs passed |
| --- | --- | --- | --- | --- |
| dottxt_ai_outlines_task/task1655 | 3 | 3 | 9 | 8 |
| dspy_task/task8394 | 3 | 2 | 9 | 6 |
| go_chi_task/task26 | 2 | 2 | 6 | 6 |
| go_chi_task/task56 | 1 | 0 | 1 | 0 |
| huggingface_datasets_task/task3997 | 2 | 2 | 6 | 6 |
| huggingface_datasets_task/task6252 | 2 | 2 | 6 | 6 |
| pallets_click_task/task2068 | 6 | 4 | 16 | 11 |
| pallets_click_task/task2800 | 4 | 4 | 12 | 10 |
| pallets_click_task/task2956 | 2 | 0 | 2 | 0 |
| pallets_jinja_task/task1465 | 3 | 3 | 9 | 9 |
| pallets_jinja_task/task1559 | 6 | 5 | 16 | 15 |
| pallets_jinja_task/task1621 | 9 | 8 | 25 | 23 |
| pillow_task/task25 | 4 | 3 | 10 | 7 |
| pillow_task/task68 | 2 | 2 | 6 | 6 |
| pillow_task/task290 | 4 | 3 | 10 | 7 |
| samuelcolvin_dirty_equals_task/task43 | 3 | 1 | 7 | 4 |
