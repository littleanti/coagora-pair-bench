# coagora-pair-bench

Two people, one coding agent. This harness measures what happens when two people give a coding
agent one task each at nearly the same time, in the same repository:

| condition | rooms | what happens |
| --- | --- | --- |
| `separate` | two at the same time, each with its own copy of the repository and one person | A's change is merged into B's copy with git; if that conflicts, B's agent is asked once to resolve it |
| `serial` | one, with two people | B's request joins A's turn at its next step, or waits until it ends |
| `parallel` | one, with two people | both turns run at the same time; only changes that collide take turns |

The people are scripted. The tasks and the scoring come from
[CooperBench](https://github.com/cooperbench/CooperBench) at commit
`5dc92519f5970f441063af6370fd46c52fc7cb6f` ([paper](https://arxiv.org/abs/2601.13295); its README states
the MIT licence). They are fetched by `pairbench prepare`;
nothing of them is stored in this repository, except what appears in the study's patches and conversations. The tool under test is `agent-cli`, opened as a room
with its `web` command.

The results of the study made with this harness, and a script that computes its numbers, are in
[`study/`](study/README.md).

## Requirements

- Linux (or WSL) with Python 3.10 or newer and git
- a Docker daemon this user can reach (`docker ps` works; `DOCKER_HOST` is respected)
- a wheel of the `agent-cli` version to test. Tested with 10.189.0+pt.26: commit `1aaf6170` of
  <https://github.com/littleanti/Coagora>, built as shown below. Which version really ran is
  read from the installed tool and written to every `config.json`, with the hash of the wheel
- network access for `prepare`; nothing after it needs any, except the way to the model server

```sh
python3 -m venv .venv && . .venv/bin/activate && pip install .
```

This builds the wheel, as `../Coagora/dist/agent_cli-10.189.0+pt.26-py3-none-any.whl`:

```sh
git clone https://github.com/littleanti/Coagora ../Coagora
git -C ../Coagora checkout 1aaf6170
pip install build && python -m build --wheel ../Coagora
```

Build it once and keep it. A wheel also stores the times of its files, so each build has another hash, even with the
same content. The checks of `prepare` are stored under this hash: with another build, `prepare` does all of them again,
and results of two builds are never mixed.

In WSL: keep a terminal window open while a command runs, because Windows ends WSL when nothing uses it. Give
`--work` a folder in the home folder and not in `/tmp`, which may be emptied at a restart. If WSL ended all the
same, the same command goes on where it was.

**The clock.** All times come from a clock whose speed the system adjusts. In WSL, two services can fight over it: on
the computer this was written on it ran about 4 % fast, and the time of day was set back by more than half a second
twice in 29 seconds. The first makes all times wrong; the second can fail a hidden test that waits for something to
expire. So `pilot` and `run` first watch the clock for 35 seconds, which is longer than those 29. They refuse to start
if its speed differs from that of the hardware's clock by more than 0.5 %, or if the time of day moves by more than
0.1 s, and leave nothing in the work folder that binds the next command. What helps there is
`sudo systemctl disable --now systemd-timesyncd` in WSL, and then `wsl --shutdown` in Windows. The same is watched
during every run, scoring included: a run in which it happens is repeated. The report shows the largest values. A
longer run is more likely to contain a jump, so with a bad clock a slower condition would lose more runs; the report
lists the discarded attempts of each condition with their reasons. `prepare` does the same for each task that it has to
check: it refuses to begin, and does not keep the result of a task during whose checks the clock was wrong.

## Measuring

The model server's address, key and model id are read from the environment and from nowhere else (for a public server see
[A hosted model](#a-hosted-model)):

```sh
read -rs AGENT_CLI_API_KEY; export AGENT_CLI_API_KEY     # not in the shell history
export AGENT_CLI_BASE_URL=...  AGENT_CLI_MODEL=...
```

The harness itself talks to the model server, so the address is the one that works on this machine
(`localhost` included).

`profile.json` describes the model to the tool (an entry of its `models.json`), for example

```json
{"provider": "openai", "dialect": "json_fc", "context_window": 131072, "max_output_tokens": 8192,
 "supports_thinking": true, "supports_grammar": true}
```

`supports_grammar` says that the server can hold the model's output to a grammar (`guided_grammar`). Without this key
the tool never uses one, even if the server could; write `false` if it cannot. `supports_thinking` says only that the
model can think: the tool leaves it off unless `pilot` and `run` get `--tool-arg=--thinking=on`. It says so in every
request (`chat_template_kwargs: {"enable_thinking": false}`), so a profile that turns reasoning on with `request_fields`
should have `"supports_thinking": false`: then this field is not sent and does not say the opposite.

```sh
M="--model-label my-model --model-profile profile.json"
pairbench prepare --wheel ../Coagora/dist/agent_cli-*.whl   # CooperBench's subset flash: 20 tasks, 50 candidate pairs
pairbench pilot $M --limit 1     # one run, to see that it works and how long it takes
pairbench pilot $M               # each feature alone
pairbench select --b-delay 60    # freeze the pairs that are left, and B's delay
pairbench run $M --limit 3       # one pair in the three conditions, for the time estimate
pairbench run $M                 # pairs x 3 conditions x 5 repetitions
pairbench report --output report.md
```

If a command is cut off, start the same command again: it goes on where it was. When `--limit` ends a
command it prints how long the rest would take at the mean time per run so far. A run takes at most
`--time-limit` (3600 s) plus opening and testing. The pilot takes one run for each usable
feature (56, see below) and two more for each that passed. Choose `--time-limit` before the pilot: `run` insists
on the pilot's settings.

**B's delay** follows a rule set on 2026-12-23, before any run with a model: a quarter of the median time of
the pilot's runs that passed and finished, each with one feature alone, rounded to 5 s, and at least 5 s; a tie goes
up (12.5 s gives 15 s). A run that passed but was stopped, for example at the time limit, has no time of its own and
does not count here. So B should send while A's request is still being worked on. When the pilot is complete, it prints the
median and this delay, and the next command with it. `select` does not fill it in by itself and takes any number; the
60 above is only an example.

`prepare` also checks which features can be used (see below) and names those it leaves out with the
reason. It runs hidden tests six times per feature, so it takes hours the first time (almost three on a desktop computer); finished tasks
are not checked again. With `pilot --first N` and `select --first N` only the first N candidate pairs
are tried. If more pairs are left than there is time for, `select --pairs N` keeps N, spread over
repositories.

For disk space, compare `docker system df` before and after `prepare --task <one task>` and
multiply by the number of tasks (an upper bound: tasks of one repository share layers). With `--task` all pairs of
the task are candidates, not only those of the subset. So its checks cover more features and are stored apart:
`prepare --task` does not find the checks of the whole list, nor the other way round.

`--mock reference` (also `stubborn`, `nothing`, `hang`, `crash`) replaces the model by a script and needs no
model server. It checks the harness; its results go to `work/mock/` and their report carries a banner.

## A hosted model

For a public server such as OpenRouter, `pilot`, `run` and `mixed run` take `--server server.json` in place of the
`AGENT_CLI_*` variables. Its entries are public and are written to `config.json`; the key is only in the variable that
`key_variable` names, and nowhere in a file:

```json
{"base_url": "https://openrouter.ai/api/v1", "model": "deepseek/deepseek-v4.1-flash-1214",
 "key_variable": "OPENROUTER_API_KEY", "provider": "baidu", "spending_limit": 30}
```

`provider` is the upstream provider that has to answer every call. The model profile then needs the same one, as fields
that the tool puts into every request (the tool must know `request_fields`):

```json
{"request_fields": {"provider": {"only": ["baidu"], "allow_fallbacks": false}, "reasoning": {"enabled": false}}}
```

- **The pin is checked, not trusted.** Before the first run and before every run a small call (at most 16 tokens) shows
  whether the key, the model and the provider are right. If the first one fails, the command stops before any run; if a
  later one does, the attempt does not count and is repeated, and after three such attempts in a row the command stops. A
  small call that is refused as one too many (HTTP 429, or 529: the provider is overloaded) is made again with the tool's
  pauses (as long as the server asks for, else 2, 4, 8 ... 64 s; after eight refusals at least 64 s), and the screen says
  so before each pause. After 30 minutes the command stops, and no attempt is used up. A request of the room without the
  pin is not passed on. If one is found, or an answer names another provider or none, no further call is made and the
  attempt does not count. A provider that calls itself otherwise in its answers than in requests (capitals and signs do
  not matter) is given as `provider_name`. An answer does not say which variant answered (`baidu/fp8`), so that is not
  checked.
- **`cache_mark`,** if given, has to be `"last message that stays"`. The relay then marks, in every request of a room, the
  end of the last message that stays the same from call to call (`prompt_cache_breakpoint`; only GPT-5.6 and newer models
  of OpenAI know it). Without it the service keeps the prompt only up to its newest message, and as the tool's newest
  message is another one in every call, nearly all input is paid in full each time. The text that the model gets is the same. The tool itself
  sets no mark, so the costs are then not what the tool costs by itself; the report says so and calculates what the runs
  would have cost without it. Without this entry the relay changes nothing but the name of the model.
- **`spending_limit`,** in dollars, is for the whole work folder: pilot, trials and discarded attempts count, results of
  `--mock` do not. Once it is reached, no new run starts; one that is going ends as usual, so the sum can be higher by one
  run. It can be raised at any time; every other entry is part of the configuration. The server states no cost for a call
  that the tool gave up, or that was under way when the harness was killed. Each of these counts as much as the dearest
  known call ($0.01 as long as none is known). The screen shows both sums, and `calls.jsonl` has the `id` of such calls.
- **`AGENT_CLI_*` is never a fallback.** If the variable of the key is not set, the command stops. So it does without
  `--server` if the profile chooses a provider, or if any runs in the work folder used a server from a file.

**A trial** runs one or two pairs in chosen conditions, once, and tells what that cost. It needs `prepare`, for
`mixed run` also `mixed questions`, and no pilot. `run` takes trials as well; there `--pairs FILE` names a pair list.

```sh
read -rs OPENROUTER_API_KEY; export OPENROUTER_API_KEY
M="--model-label deepseek-v4.1-flash-1214 --model-profile profile.json --server server.json"
pairbench mixed run $M --trial first --pair pallets_jinja_task/task1559:4+8 --condition serial parallel
pairbench summary --trial first --runs 46     # by condition, with the cost of 46 runs of each
```

With `--mock reference` in every command (`mixed questions` too) the same runs without the server and without a key: the
scripted model answers in the form of OpenRouter, with the prices of one model on 2026-12-30. This shows whether the tool
sends the pin. The results of a trial are in `work/trial-first/`, with a configuration that no other command accepts.
`summary` also says whether a call had reasoning tokens although the profile turns reasoning off. With a profile that
turns it on (`"reasoning": {"effort": "high"}`) the small calls may be all reasoning, without a word; they are whole all
the same. It is only for trials, since a comparison tells nothing by condition before all its runs are done.

## Two features and two questions: `pairbench mixed`

Another comparison with the same pairs, four scripted people and three conditions: `serial`, `parallel`, and `choice`,
the parallel room in which B sends the request into A's open turn. C asks where something is defined, D which files have
been changed so far. Questions, measures and analysis are in [`study-mixed/PLAN.md`](study-mixed/PLAN.md).

In the first repetition there are two more. `serial-late` is `serial` with `--early-answers off`: the tool does not ask
the agent to answer each request as soon as it can. `serial-load` is `serial` while the harness, from B's request on,
makes the model calls of a second turn. It only serves to tell more work from a shared server; `--no-serial-load` leaves
it out. Its calls cost about as many tokens as one turn of `parallel`. Their sizes come from `pairbench/e5_calls.json`,
which `study-mixed/calls.py` makes from the first study's data.

```sh
pairbench mixed questions --pairs study/pairs.json   # by rule, frozen before the first run; needs 'prepare', no model
pairbench mixed run --model-label <public name> --model-profile profile.json     # the options of 'run'
pairbench mixed audit                                # when all runs are done: writes work/mixed/audit.json
pairbench mixed report --audit work/mixed/audit.json # or without --audit
```

Code grades the answers, but it cannot read every phrasing. So `audit` writes out every answer, in random order and
without the condition or the code's grade. A reader who gets nothing but this file sets each `verdict` to `right` or
`wrong`. The report then gives both counts, and the reader's verdicts decide; without them it says nothing about right
answers. `audit` never writes over a file that exists.

The tool must be a build that takes `join` in `POST /api/input` and has `--early-answers`; with an older one `choice` and
`serial-late` end as harness errors. Until all runs are done, neither `run` nor `report` tells a time or an outcome.
Everything is in `work/mixed/`, apart from the results of `run`. The two do not mix, and neither changes the other. A line
of `results.jsonl` has these fields besides those below:

| field | meaning |
| --- | --- |
| `asked.C`, `asked.D` | `answered_s`, `read_s`, `first_token_s` (from the question; empty if it never came); `right`: it names what it must, whatever else it names, as the code graded it; `strict`: and nothing wrong beside it, which decides nothing; `shared_answer`: it answers somebody else too; `named_late_s`: so long before, the agent had given the same answer without naming anybody, which does not count as an answer (empty if not); `own_turn`, `edits`, `shell_commands` of that turn; `seen_s`, `seen_with_calls_s` (C): when any text of the agent first named the file, from the question on |
| `join` | `choice` only: whether the room accepted it (`status`, `detail`), and whether that turn read it |
| `off_s` | how much later (or earlier) than planned B, C and D came |
| `early_speed`, `speed` | output tokens per second before B's request; of a call, the median. By the tool's records; in the study with a hosted model by the harness's own (`calls.jsonl`), as the tool's time of writing leaves the reasoning out |
| `call_overlap` | the share of the room's call time during which another call was open, one of the room or an extra one |
| `load` | `serial-load` only: the extra calls and their tokens (not in `tokens`), how many failed, and the size `asked` of those that ended by themselves. Each call is in `raw/<run>/attempt-<n>/load.json` |
| `early_answers` | whether the room asks for early answers, as it says itself; if that does not fit the condition, or it says nothing, the attempt does not count |
| `clock_drifted`, `clock_step_s` | the time of day drifted slowly by more than 0.1 s; unlike in `run`, the attempt counts. The furthest it moved between two looks |

`raw/<run>/attempt-<n>/answers.json` has the answers in full with the files they were graded against.

### The study with a hosted model: `--study deepseek`

The same people and questions in four conditions (`serial`, `serial-late`, `parallel`, `queue`), twice, with a model on
a public service. In `queue`, which is `serial` otherwise, nobody sends into a running turn: the driver holds a message
back, first in, first out, until every earlier one is over, however it ended, and the room is idle. Times count from the
moment somebody asks; the files that D's answer has to name, from the moment the room has the question. The plan is
[`study-deepseek/PLAN.md`](study-deepseek/PLAN.md), and the results with all data are in
[`study-deepseek/README.md`](study-deepseek/README.md); how the two studies differ is described in one place,
`pairbench/studies.py`. It needs a server file with `provider` and `spending_limit` (see
[A hosted model](#a-hosted-model)).

```sh
M="--model-label deepseek-v4.1-flash-1214 --model-profile profile.json --server server.json"
# A trial, with pairs that the study does not have (a wrong --pair lists them), in all four conditions:
pairbench mixed questions --study deepseek --trial first --pair pallets_jinja_task/task1465:3+6
pairbench mixed run --study deepseek --trial first $M
pairbench pilot --once $M                                  # each usable feature once, alone: they only set the delays
pairbench summary --trial first --server server.json       # what it did and cost, and whether the study can be made
# The study. This freezes pairs, questions, delays and the number of repetitions, which 'summary' tells:
pairbench mixed questions --study deepseek --earlier study/pairs.json --after-trial first --repetitions 2
pairbench mixed run --study deepseek $M
pairbench mixed audit --study deepseek
pairbench mixed report --study deepseek --audit work/deepseek/audit.json  # --wrong-as-longest: see below
```

All of it belongs into one work folder, or the spending limit cannot add it up; each part has a folder of its own there.

- **`summary`** ends with the list of the plan by which the authors decide: each criterion with its value, its threshold
  and whether it is met. The forecast covers what was made so far and two blocks for every usable pair, or one if two
  would take more than 72 hours in all. It gives both. The dollars must stay below the `spending_limit` of the server file;
  the other limits are in `pairbench/hosted_report.py`.
- **`--wrong-as-longest`** adds a second look to the report in which a wrong answer counts as the longest time, as the time to an
  answer ends with the first answer, right or wrong, and so also with one that only announces what the agent is going to do.
  It needs the audit, tests nothing and changes no verdict. The reports of the follow-up study always have it.
- **The number of repetitions,** 2 or 1, is what that forecast gives. `mixed questions` wants it named, with the trial, and
  refuses the other one. It is frozen there and cannot be changed after that: the file with the questions is never
  overwritten, and `mixed run` takes no other number.
- **All usable pairs,** each in the four conditions back to back (a block), first every pair once, then all again; four
  orders take turns, in which each condition is once in every place and once right after every other one. The order of the
  pairs is drawn with the study's seed when the questions are made, and is in `config.json` (`pair_order`). `--earlier`
  names the pairs that get a second table.
- **Before each block** the harness makes six calls of one size (3138 tokens in, 219 out, the medians of the recorded
  calls): one alone, two at once, three at once, or the other way round. They belong to no run, are in `blocks.jsonl` and
  `calls.jsonl` (`kind` is `block`), and cost money like the others. They tell whether this service slows calls that overlap.
  A refused one is made again after the pause that the tool would make (at least 1 s), and the waiting counts. Each has
  120 s in all. One without a whole answer by then, or that failed otherwise, counts as 120 s and is not made again; the
  report gives the number of failed calls and the reasons. `seconds` in `blocks.jsonl` is the time that really went by.
  The block runs all the same. A call that was never made leaves the block out of this comparison, unless the command is
  started again before a run of that block counts: then the six are made again. An answer of another provider stops the
  command, and so does a refusal because of the key or the money (HTTP 401, 402, 403), which says nothing about speed.
  The six are made again when it is started again; what the first ones cost still counts against the limit. The report
  says how many blocks were left out, those included in which all six failed: they compare nothing.
- **A request that ends because of refused calls (HTTP 429 or 529) is a result** here, not a harness error: `stop_reason` is
  `rate_limit`, or `time_limit` if the time was up first, and it counts as the time limit.
- **Until all runs are done** the report has only sums over all calls: cost, tokens, refusals. The screen gives the number of
  runs left and no time per run: after the first run that would be the time of one known condition.
- **Calls of tools written as text:** DeepSeek's model writes some as plain text (`<｜DSML｜ calls> ...`), and the tool asks
  again. The report counts them by condition, from `sessions/*/failures.jsonl` in the raw data of each run that counts; it
  says so if the raw data of a run are missing. (`model_failures` in `results.jsonl` is something else: calls that failed on
  the way.)
- **If it has to end early,** `pairbench mixed report --study deepseek --ended "why"` writes the reason to `ended.json` and
  reports on the blocks that are complete: if they are of at least 24 pairs the comparisons are tested on them, with fewer
  nothing is. A pair counts once, with the mean (of the logarithm of the ratio) over the complete blocks that it has, one
  or two. It refuses while another `pairbench` command uses the work folder, so stop that one first. After that
  no run is added, a run that began later never counts, and every report says when and why the study was ended.

### The follow-up: `--study followup-deepseek` and `--study followup-luna`

Two studies of one plan, [`study-followup/PLAN.md`](study-followup/PLAN.md), which has all commands. They work like the
study above, except for:

- **`serial-plain`** is `serial` with `--early-answers plain`: an answer can come before the end of the turn, but the agent is
  told nothing about when to give it. It needs a tool that knows this value; a room that reports another one does not count.
- **Part A** (`followup-deepseek`) has no solo runs. `mixed questions --same-as study-deepseek/questions.json` takes the
  pairs, questions and delays of that study, and `run` refuses settings other than its own, apart from the tool's version.
- **Part B** (`followup-luna`) makes its questions and delays anew, from its own solo runs, and needs `--same-as`, too: it refuses if a pair, a
  question or an image is not that of the named study.
- **Both belong together.** The forecast covers both. Part A can be frozen and run before part B has a trial; then the most that part B
  may cost is counted in its place. Above 60 hours for both, or $16 for part B, `mixed questions` freezes nothing. Holm's correction goes over the primary comparisons
  of both, and neither report compares anything until the other part is over. Keep them in one `--work` folder; then the spending limit
  holds for both, too.
- **A part that is not made** is ended with `pairbench mixed report --study NAME --ended "why"`, which works before its first run.

## What is fixed, and why

**The same in every condition:** tool, model, options, limits per room, the text people send, their
names, their answers. `serial` and `parallel` differ in one option of the tool, and `separate`
starts the same command as `serial`, twice. All of it is written to `config.json`; results made
with anything different are refused, not mixed.

**The people.** A gets the lower-numbered feature, B the other one, always. B sends a fixed time
after the room has A's request (a run in which it is off by more than 0.5 s is repeated, and the
report shows for each condition how far it was off); the delay is set with `select`, after the pilot and before the comparison. A request is a
fixed sentence and CooperBench's text of the feature. It mentions neither another person nor an
experiment. Confirmations are approved after 2 seconds, questions get one fixed sentence
(`pairbench/settings.py`); all are recorded.

**Limits.** The time limit covers the whole run, including merging and resolving. At the time limit the
agents are stopped and the code is tested as it is. (A model call that is silent just then ends about 5 s
later, because the tool takes that long to stop; the times in the results end at the limit.) There is a
step limit (`--step-limit`), but it is off, and should stay off in a comparison: the tool counts the model
calls of a turn, and in `serial` one turn handles both requests when B's joins A's. They would share the
one limit, while in the other conditions each request has its own. The report says so if a limit was set.

**When the model server fails.** The tool repeats a call that gets an error or loses its connection, for
minutes if need be. If it gets an answer in the end, the run counts, with the time it took. If the tool
gives up, or the time limit comes while the latest call of an unfinished request has failed, the run says
nothing about the condition: it is a harness error and is run again. This is the same in every condition
and while conflicts are resolved. The report shows how many runs had such failures. Only a study with a hosted model has another
rule for refused calls (HTTP 429 or 529), see there.

**No answers in the room.** CooperBench's images hold the project's whole git history, later commits
with the features and their tests included. A room gets a repository with a single commit, the
starting state, in every condition and in the pilot. It has no network: its container has only the
loopback interface, and model calls leave through the container's own stdin and stdout, to the model
server and nowhere else. So an agent cannot install packages either.

**Which features can be used.** `prepare` decides this without the model and in the same way for every
project (`pairbench/hiding.py`). Each feature that is left out is named in the pair list and in the
report with the reason that was found first; a pair needs both of its features.

| reason | when |
| --- | --- |
| `too many ignored files` | the project's folder in the image holds more than 1 GB of files that git ignores (`LARGEST_IGNORED_MB` in `pairbench/settings.py`): see below |
| `answer readable` | its solution or its hidden tests are within the agent's reach: see the three searches below |
| `no test ran` | with its reference solution no test result can be read, in three runs |
| `fails without a network` | its reference solution never passes its hidden tests, in three runs |
| `unstable` | its reference solution passes only sometimes, or is known to: `pairbench/known_unstable.json` names such features with the evidence, and they stay out even if three runs happen to pass |
| `passes without a solution` | its hidden tests do not fail three times out of three on the starting state |

**Why a project with gigabytes of ignored files stays out.** Before a command or an edit, and at the end of a
request, the tool takes a snapshot of the whole folder, ignored files included. Of the 20 projects this matters in
one, `typst`, whose image holds 5406 MB of build output; the next one is `tiktoken` with 114 MB. In `typst` the
snapshot after a build took 16 to 18 s (median) in every condition, but who waits for it differs. And only in
`separate` two builds run at once on one machine: 47 s for one build, against 25 s in the other conditions. The times
would show snapshots and builds, not the condition. `prepare` measures the size once for each image, stores it with
the checks, and does not run the checks of such a project.

This rule was made on 2026-12-23, before any run with a model but after scripted runs of `typst` had shown its times
in each condition. Both requests were finished after 68 s in `separate` and after 78 s in `parallel` and in `serial`;
A's request after 35 s in `parallel`, 68 s in `separate` and 78 s in `serial` (medians of 3 runs, corrected for the
clock, which ran fast). So the rule takes out a task that may have favoured `separate`.

On the starting state the tests of some features cannot even start, because they use what only the solution
adds. That counts as failing, since the reference solution passes three times by the same path. The table
of `prepare` and the report say how many features fail in which way: `tests ran`, `tests could not start`
(the build or the import failed) or `no test result could be read` (the script of `chi` prints nothing when
`go test` fails, whatever the reason). `prepared.json` has the number of tests for each run, under `seen`.
If tests ran but the harness cannot read which, or finds none that needs the solution, `prepare` stops.

The searches cover everything that a room can read: files of the image and of the tool, members of
archives (also of an archive in an archive), objects of git repositories. A library that the tool brings along may hold a solution, so
the result depends on the tool's libraries: `prepare` installs their releases as of a fixed day
(`RELEASED_BEFORE` in `pairbench/toolbundle.py`), the full list is in every `config.json`, and results
made with other ones are refused.

1. *As it is.* A place holds at least half of the lines that a solution or a hidden test adds. Lines
   shorter than 12 characters, or already in the starting state, do not count.
2. *One function of it, in a file of any name.* Each function or other block that a solution or a
   hidden test adds is compared with all code: without comments, white space, capitals and
   underscores. Its size is counted in tokens (a run of names, a text, a number or a sign is one;
   what is repeated in it, like the rows of a table, counts once).
   A place gives a block of at least 20 tokens (about two lines) away if it holds 60 % of it, and one of
   at least 40 tokens if it holds 80 % of its shape, that is, with all names and texts taken as equal
   (`MIN_BLOCK` and `BLOCK_SHARE` in `pairbench/hiding.py`).
   What the starting state holds already to that extent says nothing and is not searched for.
3. *Another copy of the project,* such as an installed release or a library of the tool, with at least
   half of the files of a folder that a solution changes. It is put in the place of the repository's
   files, and the hidden tests run. What counts are the tests that fail on the starting state and
   pass with the reference solution: if one of them passes with the copy, the feature is left out,
   whatever the other tests do. Its `share` says how many of them passed.

A block search can be wrong in both directions. A feature left out by mistake costs a pair; one that
is missed would spoil the comparison, so the limits are on the careful side. Compiled code without its
source is only covered by the search for lines.

Two of these limits were changed on 2026-12-22, after the first results of this check, and before any run
with a model:

- *The smallest block that is searched for by its content* went from 40 to 20 tokens after three of the 20
  images, because short solutions had no block that was large enough. An independent count found 7 more
  features covered, 72 instead of 65.
- *What is repeated in a block counts once* since the fifth image: a table of ten equal rows in a hidden
  test of `chi` 56 "matched" the Go compiler by its shape alone. The same count found no feature that lost
  its cover (59 of 59 with all names changed).

On 2026-12-23, with `agent-cli` 10.189.0+pt.26, 56 of the 77 features and 35 of the 50 pairs were usable:

| left out | features | pairs |
| --- | --- | --- |
| `too many ignored files`: `typst` 6554 (1, 4, 5, 7, 8, 9) | 6 | 4 |
| `answer readable`: `click` 2068 and 2800 feature 1 (in the tool's own `click`), `llama_index` 18813 feature 1 (in the installed package) | 3 | 4 |
| `fails without a network`: `outlines` 1706 (4, 5, 6, 8), `tiktoken` 0 (2, 3, 6, 8, 9), `llama_index` 18813 (2, 5) | 11 | 6 |
| `unstable`: `chi` 56 feature 1 (known; see `pairbench/known_unstable.json`) | 1 | 1 |

`prepare` decides anew on every machine, so the numbers can differ a little.

The checks behind these numbers were made before `prepare` watched the clock, on the computer with the wrong clock
described above. On the same day, separately, the reference solutions of the 54 features in the 35 pairs were run 20
times each, 1080 runs in all. None failed except that of `dspy` 8394 feature 3, in 2 of 20. Its tests wait 1.1 s for an entry to expire
that lasts 1 s by the time of day. In 150 further runs with the time of day written down they failed 19 times, always
when less than 1 s had passed by it, and never otherwise. So the feature stays in the list. Only the runs with the
solution were repeated, not those on the starting state.

**Choosing pairs.** Candidates are tried in the order of the subset file. Each feature is tried
alone; one that fails is dropped, one that passes is tried twice more and is solvable alone with at
least 2 passes of 3. A pair is kept if both features are. If fewer than 6 of the 50 are left, `select` adds
CooperBench's other pairs of the same features (101 in all with the features below); they need no further runs. The rule is
fixed (`RULE` in
`pairbench/plan.py`) and does not look at paired results: `select` refuses to run once there are
any. The numbers tried, dropped and kept go into the list, which carries its own hash. `run` refuses
a list that was edited, or one with fewer than 6 pairs unless `--allow-few-pairs` is given.

**Order.** One repetition is one pass over all pairs. The order of the conditions moves on by one
with each pair and each repetition.

**When a request is finished.** When the last turn that handled it ends. In `serial` B's message
usually joins A's running turn, and both are finished at the same moment. If a turn ends while work
runs in the background, the turn that the tool opens afterwards still belongs to the request. Both
measures count from A's request: "A finished", and "both finished", which includes merging and
resolving. Scoring and the harness's own steps are part of neither. If A was finished before B sent,
the run is a normal run, but it says nothing about sharing; the report counts how many overlapped.

**Merging in `separate`.** When both are done, A's change is merged into B's copy. Both changes are
first reduced to what CooperBench's `test_merged` merges (it leaves out test files), and become
commits on the starting commit; then `git merge`. On a conflict B sends one more request, in fixed
words (`RESOLVE` in `pairbench/settings.py`), if there is time left.

**Scoring.** With CooperBench's own functions at the pinned commit, and without a network, like the
rooms. Its test scripts, which stay as they are, first install packages that the images already have;
`pip` and `uv` therefore work with what is there, and if they cannot, the tests run all the same. (The
scripts of the 20 tasks use no other installers; `go` and `cargo` find their packages in the image.) If a step fails
that works with the reference solution, the harness finds out why (`pairbench/builds.py`), in every condition alike:

| why the step failed | counts as |
| --- | --- |
| the project does not build: the compiler stops, or `setup.py` does not run (`build failed`) | not passed. Without this rule the tests would run with the compiled files of the image, and pass |
| a new package cannot be fetched (`package not there`) | what the tests say, without the package. The report counts these runs |
| neither can be shown, for example if `setup.py` imports a package that is not there | harness error that names the step |

A step that always fails without a network, also with the reference solution, counts as `usual` and is not looked into.
So a change that breaks only the project's build files is not noticed in `outlines`, `dspy`, `click` and `dirty-equals`
(14 of the 35 pairs). This is the same in every condition, and these projects have no compiled code, so the tests
still test the agent's code.

Many scripts
also delete the files that git ignores, such as a version file that the image's build made. Those come back
as they were in the image, before the tests start; what a change or a test wrote there does not.

**What belongs to a change:** what `git add -A` takes in, whatever the agent committed: every new, changed or deleted
file, except those that the project's own ignore rules name. So a file that a person's agent leaves behind under
a name that is not ignored, such as `c.out` from `go test -coverprofile`, is part of the change. If both leave one with the
same name, that is a merge conflict, and only in `separate`, as with two people who use git.

| outcome | scored by | counts as |
| --- | --- | --- |
| `serial`, `parallel` | `test_solo` on the final code | what it says |
| `separate`, merge `clean` or `identical` | `test_solo` on B's copy after the merge | what it says |
| `separate`, merge `conflicts` | `test_solo` on B's copy after resolving | not passed before resolving; afterwards what it says |
| `separate`, merge `missing_input` (a change does not apply) | - | not passed |
| evaluation error | again, up to 3 times, then a harness error | - |

So the final code is scored by one function, `test_solo`, in all conditions. This differs from CooperBench, which
scores the work of two agents with `test_merged`: that function merges the two changes itself and tests the result.
Here only whether two changes merge is taken from it; what it says about the tests is never used. After a failed merge it tests A's change alone
against both features, and may call the pair passed. After a clean one it loses the content of binary
files, so a change with a new picture would fail in `separate` alone. Where neither is the case, both
ways agree (`tests/test_docker.py`). If no test result can be read, or the tests did not end in time, the
reference solution is tested in the same way: if that fails too, it is an evaluation error, otherwise the
change is to blame and the feature has failed. `tests[].state` says which kind of failure it was.

**Shell commands in `parallel`.** The two turns overlap, but their shell commands do not: the tool gives a shell
command an exclusive lock, so the other turn's command waits until it ends. This is how the tool works and not a rule of
the harness. The report shows for each condition how often and how long turns waited for locks.

**Verdict.** One condition passed more pairs than another only if each of its repetitions is above
every repetition of the other. It was faster only if the median of each of its repetitions is below
the median of every repetition of the other, in tenths of a second as shown. Otherwise they are "not distinguishable". For
`separate` the number after resolving counts; the one before is shown too. There is no verdict with
runs missing, with fewer than 5 repetitions or with fewer than 6 pairs.

## Results

`work/run/results.jsonl` (and `work/pilot/results.jsonl`) has one line per attempt and is only ever
appended to. `work/*/raw/` keeps each attempt's patch, test output, room log and session files.
`calls.jsonl` beside it has every call to the model server, see below.

| field | meaning |
| --- | --- |
| `passed`, `tests` | both features' tests pass on the final code; each feature's result, with `state`, `tests_passed` and `tests_failed` as read from the output |
| `clock_ratio`, `clock_jump_s` | how fast the clock of all times ran, against the clock of the hardware (1 is right), and how far the time of day moved in all (not the largest single jump), from the start of the run to the end of its scoring |
| `b_off_s` | how much later (or earlier) than planned B's request came |
| `model_failures`, `model_failure_count` | calls that failed at the model server: the last 20, and how many |
| `a_finished_s`, `both_finished_s` | seconds from A's request; empty if something did not finish |
| `overlap`, `b_joined_a_turn` | B sent before A was finished; B's message was taken up by A's turn |
| `people.A`, `people.B` | `sent_s`, `ended_s` (seconds after the common start), `named_s` (when an answer named the request), `turn`, `stop_reason`, `detail`; in `queue` also `asked_s`, when the request was put into the queue (`sent_s`: when the room got it, empty if it never left) |
| `merge` | `separate` only: `status`, `seconds` that git took, `passed_as_merged` (the pair without resolving) |
| `resolution` | the further request to B's agent, like an entry of `people` |
| `tokens` | as counted by the model server, over all calls of the room; `unreported` calls came without a count. `cost` in dollars, if the server states it. `abandoned`: calls that the tool ended; `http_429`: refused as too many (HTTP 429 or 529), `waited_s`: from such a refusal until the same turn called again. `written` / `writing_s` is the output speed: tokens and seconds from the first token to the end, over calls with at least 20 tokens and 0.2 s |
| `providers` | with `--server`: how many answers named which upstream provider, the small call and extra calls included |
| `first_call` | with `--server`: input and cached tokens of the room's first call |
| `strays` | with `--server`: each way in which a call was not answered by the expected provider or a request did not ask for it; then the attempt does not count |
| `confirmations`, `questions` | what was asked and what was answered |
| `concurrency` | refused writes, lock waits (the tool records them only in `parallel`) |
| `evaluation` | how long scoring took and how many tries it needed; `timed_out`; `installs`: what `pip` or `uv` could not do, `usual` if that is so with the reference solution too, otherwise `why` |
| `commands` | per room: the complete command line of the tool |
| `way_ms` | per room: what the way out of the room adds to a model call (median of 9 calls before the start) |
| `parallel_seen` | per room: what the room itself reported; a room that works otherwise than its condition says is a harness error |
| `patch_saved_as_is` | `false`: the saved copy of the change was cleaned of a private value; the tested one never is |
| `patch_is_utf8` | `false`: the change had other bytes, which CooperBench's evaluator cannot take; look at it by hand |
| `harness_error` | why this attempt says nothing; it is not counted and is run again |

A call has two lines in `calls.jsonl`, one from when it left and one from when it was over (`over`); the last one with its
number (`call`) holds. It belongs to an attempt (`key`, `attempt`; the small call before the first run has neither). `kind`
is `room`, `extra` (`serial-load`), `block` (before a block, which its `block` names) or `check` (the small call), `owner`
whose turn it was, if the room says so. As the server told it: `status`, `provider`, `id`, `input`, `cached`, `output` and `reasoning` tokens, `cost`, `retry_after`; empty if it
did not. As the harness saw it: `begun` (time of day), `sent`, `first_token_s`, `seconds`; `limited` if the server refused
it as one too many (HTTP 429 or 529, also within an answer); `failure`; `abandoned` if the tool or the harness ended the call
before the answer was whole.

| stop reason | when |
| --- | --- |
| `finished` | the request was answered (`detail`: `named` if the answer names it, else `turn_end`) |
| `time_limit` | not finished in time. `detail` names confirmations nobody answered |
| `step_limit` | the turn used up its model calls |
| `tool_error` | the tool crashed, gave up, or ended without an answer |
| `rate_limit` | a study with a hosted model only: the tool gave up because calls were refused as too many (HTTP 429 or 529) |
| `harness_error` | Docker, memory limit, model server or connection trouble; a wrong mode of the room; B's request more than 0.5 s off its time; a wrong clock (see above); the latest call failed at the server when the time limit came |

## The address and the key

They never enter a container; with `--server` only the key is a secret. The tool gets a loopback address, a dummy key and
the public label as model name; a relay in the harness puts in the real values. Everything collected from a container is
searched for the values and cleaned as a second line of defence. Everyday words and values shorter
than 8 characters (`EMPTY`, `default`) are not treated as secret there. The code that is tested is never
changed; if it holds the real key (12 characters or more), the run is a harness error and nothing of
it is saved.

## The way to the model server

A call leaves the room through a tunnel (`pairbench/inroom/tunnel.py`) and the relay
(`pairbench/relay.py`), in every condition. Calls overlap as they would without them: each has its own
connection, and one that is slow or silent holds up no other. An answer is passed on line by line as it
comes, with the same bytes except for the model id. Errors, answers that break off and connections
that are refused look to the tool as they would without the relay. If the tool ends a call, or the room
is gone, the call ends at the server too. `tests/test_path.py` checks each of these.

What the way costs: on a desktop computer, an event of an answer arrived 1.4 ms after the server had
sent it (median of 200; 99 of 100 within 3 ms), against 0.1 ms without the way. With other heavy work
on the machine it was 1.7 ms (99 of 100 within 31 ms). `tests/test_docker.py` measures it again. Every row of the results has its own value, `way_ms`:
the time of a small call that the relay answers itself, before the run starts.

## Limits

- Reference changes of CooperBench's pairs mostly conflict (499 of 652 pairs), which is hard on
  `separate`; hence the resolving step. Keeping only features that one agent solves alone favours it.
- The model may know the original projects from its training. This is the same in all conditions.
- In `separate` each room has the limits of a shared room, so twice the memory and processors in all, as
  two people with two machines would have. This favours `separate`. But both rooms are on one machine: each has its
  own 4 processors (`--cpus`), while disk and memory bandwidth are shared, so work that is heavy on them is slower
  there than it would be on two machines.
- A run in which B's request is more than 0.5 s off its time is repeated. In tests these were 4 of 88, from every
  condition, on a machine whose time of day was set back twice in 30 s. That is the reason: the driver in the room
  runs with the tool's own Python, which measures short waits by the time of day, so a wait of 0.1 s took up to
  1.4 s. A measurement does not start with such a clock; how many runs are repeated with a right one is not known yet.
- When pytest cannot load a plugin ("Error importing plugin"), the failure is labelled `no test result could be read`
  and not `tests could not start`. The feature has failed either way.
- Times include the model server's load at that moment; do not use the server for anything else meanwhile.
- One harness at a time per machine if times matter.
- If the model server caches whole answers, repetitions are not independent: switch that off.

## Tests

```sh
pip install .[dev]
ruff check . && mypy                                 # their versions and settings are in pyproject.toml
pytest                                               # no Docker, two minutes
PAIRBENCH_TOOL=/path/to/agent-cli pytest             # also a real room with a scripted model, six minutes; needs `join`, `--early-answers` and `request_fields`
PAIRBENCH_DOCKER_TESTS=1 PAIRBENCH_WHEEL=$(ls ../Coagora/dist/agent_cli-*.whl) pytest tests/test_docker.py
PAIRBENCH_DOCKER_TESTS=1 pytest tests/test_builds.py # changes that do not build, in three tasks of pillow
```

Keep the folder for temporary files outside any folder that has a `.agent-cli` (such as a home
folder): the tool's code index belongs to the nearest one. The harness creates one in every copy.

The scripted model has to tell two turns apart that share one conversation. It reads *whose turn*
from the tool's own list of open requests at the end of each call, and *how far* from a mark in
each step's text that no other step has; it keeps no state. See `pairbench/mock_model.py`.

## Licence

Apache-2.0, see `LICENSE`. CooperBench and the projects in its images have their own licences.
