# coagora-pair-bench

Two people, one coding agent. This harness measures what happens when two people give a coding
agent one task each at nearly the same time, in the same repository:

| condition | rooms | what happens |
| --- | --- | --- |
| `separate` | two, each with its own copy of the repository and one person | the two patches are combined afterwards |
| `serial` | one, with two people | the agent works on one request after the other |
| `parallel` | one, with two people | the agent works on both requests at the same time |

The people are scripted. The tasks and the scoring come from
[CooperBench](https://github.com/cooperbench/CooperBench) at commit
`5dc92519f5970f441063af6370fd46c52fc7cb6f` (MIT licence). They are fetched by `pairbench prepare`;
nothing of them is stored in this repository. The tool under test is `agent-cli`, opened as a room
with its `web` command.

## Requirements

- Linux (or WSL) with Python 3.10 or newer and git
- a Docker daemon this user can reach (`docker ps` works; `DOCKER_HOST` is respected)
- a wheel of the `agent-cli` version to test: `python -m build --wheel` in its checkout
- network access while preparing and while testing (CooperBench's test scripts install packages)

```sh
python -m venv .venv && .venv/bin/pip install .
```

## Measuring

The model server's address, key and model id are read from the environment and from nowhere else:

```sh
read -rs AGENT_CLI_API_KEY; export AGENT_CLI_API_KEY     # not in the shell history
export AGENT_CLI_BASE_URL=...  AGENT_CLI_MODEL=...
```

`profile.json` describes the model to the tool (an entry of its `models.json`), for example

```json
{"provider": "openai", "dialect": "json_fc", "context_window": 131072, "max_output_tokens": 8192, "supports_thinking": true}
```

```sh
M="--model-label my-model --model-profile profile.json"
pairbench prepare --wheel agent_cli-*.whl --subset flash   # 20 tasks, 77 features
pairbench pilot $M --limit 1     # one run, to see that it works and how long it takes
pairbench pilot $M               # each feature alone
pairbench select --pairs 6       # freeze the pair list
pairbench run $M --limit 3       # one pair in the three conditions, for the time estimate
pairbench run $M                 # 6 pairs x 3 conditions x 5 repetitions = 90 runs
pairbench report --output report.md
```

Every command can be stopped and started again; it goes on where it was. When `--limit` ends a
command it prints how long the rest would take at the mean time per run so far. A run takes the time
until both requests are answered (at most `--time-limit`, 3600 s) plus opening, combining and
testing. The pilot is one run per feature plus two for each feature that passed.
For disk space, compare `docker system df` before and after `prepare --task <one task>` and
multiply by the number of tasks (an upper bound: tasks of one repository share layers).

`--mock reference` (also `nothing`, `hang`, `crash`) replaces the model by a script and needs no
model server. It checks the harness; its results go to `work/mock/` and their report carries a banner.

## What is fixed, and why

**The same in every condition:** tool, model, options, limits per room, the text people send, their
names, their answers. `serial` and `parallel` differ in one option of the tool, and `separate`
starts the same command as `serial`, twice. All of it is written to `config.json`; results made
with anything different are refused, not mixed.

**The people.** A gets the lower-numbered feature, B the other one, always. B sends `--b-delay`
seconds after A. A request is a fixed sentence and CooperBench's text of the feature. It mentions
neither another person nor an experiment. Confirmations are approved after 2 seconds, questions get
one fixed sentence (`pairbench/settings.py`); all are recorded.

**Choosing pairs.** A feature is tried alone once and, if it passed, twice more. It counts as
solvable alone with at least 2 passes of 3. A pair is eligible if both features are. The choice
among eligible pairs is a fixed rule (`RULE` in `pairbench/plan.py`) that spreads them over
repositories and does not look at paired results: `select` refuses to run once there are any. The
list carries its own hash; `run` refuses a list that was edited, or one with fewer than 6 pairs
unless `--allow-few-pairs` is given.

**Order.** One repetition is one pass over all pairs. The order of the conditions moves on by one
with each pair and each repetition.

**Scoring.** CooperBench's own functions at the pinned commit: `test_merged` for the two patches of
`separate`, `test_solo` for the one patch of a shared room, `run_patch_test` in the pilot. The patch
is the difference between the working folder before and after, whatever the agent committed.
Patches that collide are a failed pair. If no test ran at all, the reference solution is tested in the
same way: if that fails too, it is a harness error, otherwise the patch is to blame.

**Verdict.** One condition passed more pairs than another only if each of its repetitions is above
every repetition of the other; otherwise they are "not distinguishable". There is no verdict with
runs missing, with fewer than 5 repetitions or with fewer than 6 pairs.

## Results

`work/run/results.jsonl` (and `work/pilot/results.jsonl`) has one line per attempt and is only ever
appended to. `work/*/raw/` keeps each attempt's patch, test output, room log and session files.

| field | meaning |
| --- | --- |
| `passed`, `tests` | both features' tests pass on the final code; each feature's result |
| `people.A`, `people.B` | `sent_s`, `answered_s` (seconds after the common start), `seconds` between them, `stop_reason`, `detail` |
| `both_finished_s` | from A's request to the later of the two answers |
| `combine` | `separate` only: result of combining the patches, and `seconds` it took |
| `tokens` | as counted by the model server, over all calls; `unreported` calls came without a count |
| `confirmations`, `questions` | what was asked and what was answered |
| `concurrency` | refused writes, lock waits (the tool records them only in `parallel`) |
| `patch_is_utf8` | `false`: the patch had other bytes, which CooperBench's evaluator cannot take; look at it by hand |
| `harness_error` | why this attempt says nothing; it is not counted and is run again |

A request is answered when a final answer of the agent names it (`detail`: `claimed`). If the agent
finishes without naming it, the end of that run counts (`run_end`).

| stop reason | when |
| --- | --- |
| `finished` | the request was answered |
| `time_limit` | not answered in time; the agent is stopped and the code is tested as it is. `detail` names confirmations nobody answered |
| `step_limit` | the tool's own limit of model calls per turn (`--step-limit`, off by default) |
| `tool_error` | the tool crashed, gave up, or ended without an answer |
| `harness_error` | Docker, memory limit, model server or connection trouble |

## The address and the key

The tool never gets them. Inside the container it talks to a small relay on the loopback interface,
with a dummy key and the public label as model name; the relay puts in the real values. It receives
them over the standard input of `docker exec`, so they are in no file, environment variable, command
line or `docker inspect` output, and commands such as `env` or reading the tool's configuration do
not show them. This guards against accidents, not against an agent that sets out to read another
process's memory: the relay runs in the same container. Everything collected from a container is
searched for the values and cleaned as a second line of defence.

## Limits

- The agent has network access and could look up the original project. This is the same in all conditions.
- Two rooms get twice the memory and processor share of one room, as two people with two machines would.
- Times include the model server's load at that moment; do not use the server for anything else meanwhile.
- One harness at a time per machine if times matter.

## Tests

```sh
pip install .[dev]
pytest                                               # no Docker, a few seconds
PAIRBENCH_TOOL=/path/to/agent-cli pytest             # also a real room with a scripted model
PAIRBENCH_DOCKER_TESTS=1 PAIRBENCH_WHEEL=agent_cli-*.whl pytest tests/test_docker.py
```

The scripted model has to tell two turns apart that share one conversation. It reads *whose turn*
from the tool's own list of open requests at the end of each call, and *how far* from a mark in
each step's text that no other step has; it keeps no state. See `pairbench/inroom/mock_model.py`.

## Licence

Apache-2.0, see `LICENSE`. CooperBench and the projects in its images have their own licences.
