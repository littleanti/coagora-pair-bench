# Plan: is it the instruction, and does it hold with another company's model?

**State of 2027-01-02: step 1 is done.** The design of both parts and the questions and delays of part A are frozen by the commit that
writes this line, before any counted run; part A's trial is [below](#record). The plan is frozen in two steps:

1. **The design of both parts,** with the pairs, questions and delays of part A (`questions-deepseek.json`), by one commit before the
   first counted run of part A. After that only dated additions, marked as such, are made.
2. **The questions and delays of part B** (`questions-luna.json`), by a dated commit before the first counted run of part B. They follow from
   rules that step 1 fixes: the order of the pairs from the seed, the questions from the images, the delays from the solo runs.

So part A can start before part B is ready. Nobody looks at its results for that: see [below](#no-look-before-the-end).

## Why a follow-up

In the [main study](../study-deepseek/PLAN.md) people who ask into a running turn get their answers much sooner in
`serial` than in `serial-late`. Two questions are open:

1. **Is it the instruction?** `serial` differs from `serial-late` in two things at once: the tool lets an answer come
   before the end of the turn without taking it for the end, and it asks the agent to answer each request as soon as it can. Which of them brings the
   early answer?
2. **Is it this model?** All 280 runs were made with one model of one company.

**We have seen the results of the main study,** and this plan is made because of them. Time to the answer, median ratio
over 35 pairs with its 95 % interval:

| main study | code question (C) | progress question (D) |
| --- | --- | --- |
| `serial` / `serial-late` | 0.19 [0.08, 0.31] | 0.19 [0.10, 0.84] |
| `serial` / `queue` | 0.08 [0.04, 0.26] | 0.10 [0.05, 0.17] |

Both features were finished in 0.89 [0.75, 0.99] of the time with `parallel` against `serial`, and in 0.93 [0.74, 1.11] against `serial-late`.
C's file was first named after 0.61 [0.23, 0.75] of the time with `serial` against `serial-late`. Part A uses the same pairs and questions
with the same model. So it repeats `serial` on known material and is no independent confirmation of the main study; what is
new in it is `serial-plain`. In part B the model is new, and the pairs and questions are not.

## The new condition

`serial-plain` joins a running turn like `serial`, and the tool is started with `--early-answers plain`. An answer can come
before the end of the turn exactly as in `serial`, but the agent is told nothing about when to give it beyond the general rule
to end with an answer. The room writes down which of the three it works with (`early_answers`: `true`, `false` or
`"plain"`), and a run in which this is not what the condition says does not count.

With several requests open, the difference in the text is this (`...`: left out here, the same in both):

| | `serial` | `serial-plain` |
| --- | --- | --- |
| list of open requests | "close each one when it is ready; the run goes on with the rest" | "close each one; the run goes on with the rest" |
| below it | "you already have the answer to one of these? Send it now, before any other call: `complete` with only its id ... It is delivered at once and the run goes on with the rest; do not keep a finished answer for the end" | "to answer one of these: `complete` with only its id ... It is delivered at once and the run goes on with the rest" |
| reminder when something is left open | "Close each one when it is ready: `complete` again with `answers` for the items it covers." | "Close each one: `complete` again with `answers` for the items it covers." |
| description of `complete` | "Call this tool when the task is done — the last call. The one exception: while `## Open Items` lists several user requests (`u-…`), answer each with its own `complete` as soon as you have that answer, and go on with the rest." | "Call this tool to answer. While `## Open Items` lists several user requests (`u-…`), answer each with its own `complete`; the run goes on with the rest." |

With one request open, `serial` says that `complete` "is always the last step", and `serial-plain` does not.

**What stays in every condition:** "When the task is done, end with a `complete` call carrying your final answer"; after the newest result of
a tool "(If nothing remains to do, call `complete`.)"; and, if the agent wants to `wait` while somebody has just written, "Answer the user now
with `complete`" (or "Answer now with `complete`"). The last one does say when. The report counts by condition the runs that met it; in the main study
none of the 280 did.

**`serial` and `serial-plain` differ only in the words on when to answer, and these are two things:** to answer soon, and the general rule
that `complete` comes last. `serial-plain` is not the bare mechanics: it still asks for one `complete` per request and says that the answer
is delivered at once. `serial-plain` against `serial-late` does not isolate the rule of the tool: `--early-answers
off` leaves out the instruction and the rule that an early answer does not count as an attempt to finish the turn, but its
text also says "always the last step", and not "answer each with its own `complete`".

## Two parts

| | part A, `followup-deepseek` | part B, `followup-luna` |
| --- | --- | --- |
| question | is it the words on when to answer? | do the directions hold with another company's model? |
| model | DeepSeek V4.1 Flash 1214, `deepseek/deepseek-v4.1-flash-1214` | GPT-6 Luna, `openai/gpt-6-luna` |
| service | OpenRouter, pinned to Baidu, no fallback | OpenRouter, pinned to OpenAI, no fallback, `service_tier: "default"` |
| reasoning | `{"effort": "high"}`, as in the main study | `{"effort": "medium"}`, the service's default for this model |
| conditions | `serial`, `serial-late`, `serial-plain` | `serial`, `serial-late`, `serial-plain`, `parallel` |
| pairs | the 35 of the main study | the same 35 |
| questions | those of the main study, word for word | made by the same rule from the same images; the harness refuses if a pair, a question or an image is not the main study's |
| delays of B, C, D | those of the main study: 30, 60, 90 s | by the main study's rule, from solo runs with this model |
| repetitions | 2 | 1 |
| runs | 210 | 140 |
| seed (order of pairs, intervals) | 20270101 | 20270102 |
| files | `profile-deepseek.json`, `server-deepseek.json` | `profile-luna.json`, `server-luna.json` |

What OpenRouter says of GPT-6 Luna (model list and documentation, read on 2027-01-01): context 1,050,000 tokens, at most
128,000 out; tools and reasoning effort are supported, temperature is not; reasoning is on by default, with medium effort.
Dollars per million tokens: 0.10 in, 0.50 out, 0.01 read from the cache, 0.125 written to it (above 272,000 tokens in a
prompt: 0.20, 0.75, 0.02, 0.25). The pin to `openai` alone would also allow the provider's cheaper and its faster tier,
which differ in speed; `service_tier: "default"` leaves both out. The price counts as the service reports it with each answer.

The tool is a newer one than in the main study, because that one has no `serial-plain`. Therefore `serial` is run again in
part A, and **no run of the main study is compared with one of this study.** Everything else in part A has to be the same as
then; the harness refuses to start if it is not.

**Order.** A block is a pair in all conditions of the part, back to back. Part A goes through all six orders of its three conditions, so that each is equally often in every place and right after every other one (70 blocks
are not a multiple of six: a condition comes first 23 or 24 times), and a pair has another order in its second repetition.
In part B the four orders are a balanced Latin square: each condition is once in every place and once right
after every other one. Part B's trial and solo runs may come before, between or after the runs of part A, but never at the same time (one work folder
takes one command at a time), and only between two blocks of part A (`--limit` in multiples of 3). Before each block the six
calls of one size are made as in the main study; the reports call what they show "the condition of H4" (does this service
slow down calls that overlap?), as there.

## Measures, grading and analysis

Those of the main study: the same measures, the same blind second reading of all answers, what never came counts as the
longest, two conditions compared by the median over pairs of the ratio of times with the Hodges-Lehmann estimate beside
it, tests that flip the signs of whole tasks, intervals that draw tasks, "sooner" only if both estimates lie on the same side.

**Four primary comparisons,** corrected together by Holm's method at a level of 0.05:

- **A1**, **A2**: time to C's and to D's answer, `serial` against `serial-plain`, part A;
- **B1**, **B2**: time to C's and to D's answer, `serial` against `serial-late`, part B.

They are corrected over both parts because both belong to one plan and one claim: that an agent answers early because it is
asked to, and that this is not a matter of one model. So the report of a part needs the other part. If a part is not made, or
ends before 24 pairs are complete, the two comparisons of the other one are corrected alone, and the report says so.

Described with intervals, without a test: part A's `serial` against `serial-late`, a repetition of the main study on its own pairs, and
`serial-plain` against `serial-late`; part B's `serial` against `serial-plain`; when C's file is first named; time until both
features are finished (in part B also `parallel` against `serial` and against `serial-late`); passing runs, right answers,
calls, tokens and dollars.

**Power,** simulated with the main study's spread, two repetitions in part A and one in part B:

| | A1 | A2 | B1 | B2 |
| --- | --- | --- | --- | --- |
| A: half of the main study's effect (log scale); B: all of it | 84 % | 47 % | 100 % | 84 % |
| A: half; B: half | 77 % | 34 % | 68 % | 32 % |
| A: a quarter; B: all | 25 % | 12 % | - | - |

**So A2 can easily miss a difference that is there,** and that none is shown is not enough to say that there is none. What we write about A1
and A2, each question for itself, is fixed here, before any run:

- **"Sooner" (or "later")** if the corrected test shows it. If the whole interval lies between 0.5 and 2 all the same, we add that
  the instruction changes the time by less than a factor of two.
- **"The times differ, but the direction is not clear"** if the test shows a difference, and the median and the Hodges-Lehmann estimate lie on
  different sides of 1.
- **"No relevant difference"** only if none is shown *and* the 95 % interval of `serial` / `serial-plain` excludes every ratio of
  0.5 or less and every ratio of 2 or more. Then the words on when to answer are not needed for that question.
- **"Not shown"** otherwise, with the interval, and nothing more: whether these words are needed stays open.

Why 0.5: it is about half of the main study's effect on the log scale (the square root of its ratios is 0.44 for the median and, for D's Hodges-Lehmann estimate of 0.28,
0.53), and a person waits half as long or twice as long. The report applies this rule itself. In two simulations from the scatter in the
main study, one by the author of the harness and one by its reviewer, the interval fulfils it in 93 to 100 % of the cases if the true ratio is 1, in 91 to 97 % if it is 0.8, and in
34 to 51 % if it is 0.6. **If the true ratio is 0.5, the rule is wrong in about 4 % of the cases.** This takes for granted that `serial-plain` scatters no more than `serial`; if it does, "not shown" becomes more
likely.

## What would count against us

- **No relevant difference between `serial-plain` and `serial`** (by the rule above): then the words on *when* to
  answer are not needed, and the paper says so wherever it now speaks of asking the agent to answer early. Whether the tool's mechanics alone
  are enough, without asking for one `complete` per request, stays open, and the paper says that, too.
- **`serial-plain` answers sooner than `serial`**: the instruction does harm, and the paper says so.
- **B1 or B2 shows no difference, or one the other way**: early answers are then shown with one model only, and the abstract says
  so. No difference shown is called "not shown with this model", not "no effect".
- Fewer right answers or fewer passing runs in `serial` than in `serial-plain` (part A) or than in `serial-late` (part B), or both
  features take clearly longer: the limits are those of the main study, and the report has the table.
- **The main study's third finding, `parallel` against `serial` for both features, in part B** (no test): if the whole 95 % interval lies below 1,
  it is seen with this model, too; if the whole interval lies above 1, it goes the other way with this model, and the abstract says so; otherwise it is "not shown with this
  model", which is not "no effect".

**All results are published,** also those against the tool, with raw data, excluded attempts and costs.

## Exclusions, and if it ends early

Those of the main study, and its rules for 429s and 529s. If a part ends early, its complete blocks are tested if they
are of at least 24 pairs, otherwise described.

## No look before the end

Until **both** parts are over, also while part B is still being prepared, neither the screen nor a report gives a time or an outcome by condition for either of them, apart from the trials. The
sheets for the second reading are written when a part is over, and hold neither conditions nor the code's grades.

## The trials, and when the study is made

Each part has a trial in all of its conditions with two pairs that are in no study: `outlines` task1655 6+10 and `dspy`
task8394 4+5, those of the main study's trial. In part A, B, C and D ask after 30, 60 and 90 s, in part B after 40, 80 and 120 s, as in the main
study's trial, because its delays are not known yet. Then follow the solo runs of part B, one of each of the 56 features. None of this is data.

**A part is made only if all of these hold for it:**

- no request of its trial or its solo runs ended because of 429s or 529s, and fewer than 5 % of the calls met one;
- in the trial, the pin held in every call, and every room worked with early answers as its condition says;
- part B: at least half of the solo runs pass, and the delays from them give B at least 10 s;
- **the forecast stays below three bounds: 60 hours for both parts with their trials and solo runs, $16 for the whole of part B, and the
  spending limit for everything.** If part B has no trial or not all solo runs yet when part A is frozen, its $16 are counted in full and its hours not at all; they are
  looked at, together with those of part A, before part B is frozen.

The harness does not freeze a part's questions if the forecast is above 60 hours or $16, and so makes no counted run of it. The authors then decide anew and
write down here what and why. The number of repetitions is not changed by itself. If one part is not made, the other one can still be; the reason is written down here.

**Spending limit: $30** for everything since 2026-12-30, of which about $4 was spent before this study. So
`spending_limit` is $26 in both server files, and as both parts are in one work folder, it holds for them together: the harness
adds up what all calls of the folder have cost and starts no run once the limit is reached, so it can be passed by the cost of one run. The forecast before the trials is $11 to $16 (part A about
$1.80, part B $9 to $14) and 35 hours, `prepare` not counted. At the limit the authors raise it or end the study as above; no outcome has been shown until then.

**If the service does not stream Luna's reasoning,** the first token comes after it, and the time to the first token and the tokens per second mean something else than in the
main study. This is decided by part B's trial alone: in the 20 calls of its rooms with the most reasoning tokens, the time to the first token is, in the
median, more than half of the call's whole time (in the main study it was 8 % in the calls with 1,000 reasoning tokens or more). Then the time to the first token, the tokens per second and the look at blocks of even speed
are not reported for part B: they stay in the generated report, with a note above it, and nothing is concluded from them. The decision is written down here when part B is frozen.

## The commands

They need the harness of this commit, the tool's wheel with `--early-answers plain` (agent-cli 10.189.0+pt.40, commit `b75fc7db` of `littleanti/Coagora`, sha256
`864c36e1fe3fea89c791c51ef8ea474ce05511b969a68e47ccbc67838870d44a`; the harness prints which of its packages differ from the main study's), and the key in `OPENROUTER_API_KEY`.

```sh
W=~/pairbench/study9; F=study-followup
A="--model-label deepseek-v4.1-flash-1214 --model-profile $F/profile-deepseek.json --server $F/server-deepseek.json"
B="--model-label gpt-6-luna --model-profile $F/profile-luna.json --server $F/server-luna.json"
T="--pair dottxt_ai_outlines_task/task1655:6+10 --pair dspy_task/task8394:4+5"

# about 3 hours: with a new tool every feature and pair is checked again
pairbench prepare --work $W --wheel agent_cli-*.whl

# part A: trial, and what the authors decide by
pairbench mixed questions --work $W --study followup-deepseek --trial a $T
pairbench mixed run --work $W --study followup-deepseek --trial a $A --b-delay 30
pairbench summary --work $W --trial a --server $F/server-deepseek.json
# freeze the design and part A: copy $W/followup-deepseek/questions.json to $F/questions-deepseek.json and commit
pairbench mixed questions --work $W --study followup-deepseek --same-as study-deepseek/questions.json --after-trial a --repetitions 2
pairbench mixed run --work $W --study followup-deepseek $A

# part B, whenever no other command is running in $W: trial, solo runs, and what the authors decide by
pairbench mixed questions --work $W --study followup-luna --trial b $T
pairbench mixed run --work $W --study followup-luna --trial b $B --b-delay 40
pairbench pilot --once --work $W $B
pairbench summary --work $W --trial b --server $F/server-luna.json
# is the reasoning streamed? the share of a call's time before its first token
python -c '
import sys; from pathlib import Path; from statistics import median; from pairbench import costs
calls = [c for c in costs.calls(Path(sys.argv[1])) if c["kind"] == "room" and c.get("first_token_s") and c.get("seconds")]
print(median(c["first_token_s"] / c["seconds"] for c in sorted(calls, key=lambda c: -(c.get("reasoning") or 0))[:20]))' $W/trial-b/calls.jsonl
# freeze part B: copy $W/followup-luna/questions.json to $F/questions-luna.json and commit, with the date
pairbench mixed questions --work $W --study followup-luna --same-as study-deepseek/questions.json --after-trial b --repetitions 1
pairbench mixed run --work $W --study followup-luna $B

# when both are over: the second reading and the reports
pairbench mixed audit --work $W --study followup-deepseek --output audit-deepseek.json
pairbench mixed audit --work $W --study followup-luna --output audit-luna.json
pairbench mixed report --work $W --study followup-deepseek --audit audit-deepseek.json --output report-deepseek.md
pairbench mixed report --work $W --study followup-luna --audit audit-luna.json --output report-luna.md
```

A part that is not made: `pairbench mixed report --work $W --study NAME --ended "the reason"`. No run is added to it after that.

## Record

- **2027-01-02, part A's trial, and step 1.** Six runs, two in each condition, and all six count. No call was refused, all 287 answers came from the pinned
  provider, and every room worked with early answers as its condition says. Forecast: 33.6 hours for part A, as the trial's pairs are among the longest (by the main
  study's times about 20), and $19.94 for everything, with part B's $16 counted in full. So all criteria that can be looked at now are met.
  The sixth run was begun three times: twice the harness was ended from outside, once as the session that had started it was closed and once at an
  author's request. Unfinished runs leave no result; the calls they made are in the costs.
- **2027-01-02, before the first counted run: when part A goes on.** Part A was started at 00:37. 45 of its first 46 small calls, all made before a run, met a 429
  ("rate-limited upstream"; the limit is that of the provider's pool, which many customers share, not ours). In the main study and the trial no call had. It was
  ended at 00:42 while the room for the first run was being set up; no run counts. From now on part A is made three blocks (nine runs)
  at a time, and each time only after ten small calls, 5 s apart, have all been accepted. This looks at refusals alone and treats all
  conditions alike. What the plan says of 429s within a run stays as it is: they are results and are reported. Meanwhile part B's trial and
  solo runs are made, as its provider is another one. The calls before the first block stay in the records as refused.
- **2027-01-02, part B: the first trial was ended, and its requests get another form.** All of this was decided before any solo or counted run of part B.
  - **The ended trial.** Trial `b` was ended by hand after two complete runs (`serial` and `serial-late`, `outlines`); a third was broken off after one call. The
    profile asked for calls as JSON text (`json_fc`, as with DeepSeek), and 34 of Luna's 46 replies held no call that the tool could use.
    One of the two runs failed for that reason. Its folder stays in the records and its $0.10 count. The new trial has the name `b2`.
  - **The try-out.** Ten runs on the trial's two pairs, which are in no study, with both forms; an eleventh was stopped before its room began (one small call, $0). Together with the two runs above, `json_fc` had 67 of 106 replies that could not be used in
    4 runs, of which 3 passed; `native_fc`, in which the service gets the tools as function schemas and returns calls of its own form, had 0 of 250 in 8 runs, and all passed.
  - **So part B uses `native_fc`.** This was chosen by the form of the replies alone. The times of these runs were on the screen, too, some of them by condition (a few
    runs each), but they had no part in the choice. Part B's claim is now: with another company's model, called in the form that its service has for this. Part A keeps `json_fc`.
  - **Changed words.** The words on when to answer are the same in both forms. The general rule is not: what this plan quotes as "When the task is done, end with a `complete` call carrying your
    final answer" is in `native_fc` "When the task is done, call `complete` with your final answer as `result`." It is the same in all conditions of part B.
  - **A promise instead of an answer.** In two of the eight `native_fc` runs `complete` was called with a mere announcement: once to C ("I'll locate `wrap_program` and report its file path.",
    after 3.5 s), and twice to A, whose task it closed while the work went on (the time until A and B are finished is
    not touched by this: it ends with their turn). The rule stays: the time ends with the first answer that names the request, right or wrong, and the reader marks a
    promise as a wrong answer. New, for both parts: **a second look in which a wrong answer counts as the longest time.** It is described, not tested, and has no say in any verdict. The same
    table can be made for the main study, there after the fact.
  - **If the second look disagrees.** This rule is set before any counted run of either part. It holds for each of A1, A2, B1 and B2: if the median of the second look does not lie on the same side of 1 as that of the
    result, or if its 95 % interval includes 1 and that of the result does not, or if the result is "no relevant difference" (by the rule above) and the 95 % interval of the second look does not lie wholly between
    0.5 and 2, the paper says so in the same sentence as the result, and also in the abstract if the result stands there. The report prints this sentence by itself. If only the second look shows a difference,
    nothing is concluded from it.
  - **The harness marks the cache, the tool does not.** OpenAI keeps a prompt only up to its newest message, and the tool's newest message (open requests, state) is another one in every call.
    So only about 4,000 tokens of each call were read from the cache. In part B the relay now sets a mark (`prompt_cache_breakpoint`) at the end of the last message that stays, in
    all conditions alike (`cache_mark` in `server-luna.json`). The text that the model gets is the same. In one room with it 96 % of the input came from the cache and the run cost $0.11; the same
    tokens would have cost $0.75 without it (calculated with the list prices, which gave the billed sum of each of the ten runs). **So part B's dollars are not what the tool costs by itself with this
    service;** the report says so and gives the sum without the mark beside them. The times may differ from those without the mark, too; this was not measured. Part A's server file has no mark, and a test shows that its requests stay byte for byte the same.
  - **Forecast for the whole of part B:** $8 with the mark ($4 to $12), $43 without it ($18 to $65), rough, from two pairs. The bound of $16 stays.
  - **A new criterion: no limit of our account below what `parallel` needs.** OpenRouter allows a new account 20 calls a minute for this model (on 2027-01-02 at 01:45 KST 20 of 30 calls were accepted,
    the others refused as `openrouter_new_account`). `parallel` made up to 36 calls within 60 s in the main study (more than 20 in 39 of its 70
    runs, more than 30 in 7) and up to 28 in the try-out, so the limit would slow down this condition more than the others. Therefore 60 small calls within 55 s must all be accepted right before part B's trial,
    its solo runs and each start of its counted runs. The solo runs wait, too: in the try-out a run with one agent at a time made up to 19 calls within 60 s, one below the limit, and in the main study up to 30.
    Part A's refusals are something else: at 01:46 all 30 calls were refused as `upstream_provider_shared_pool`, the provider's pool, and none because of our account.
  - **Calls written as text** are not counted for part B, as they are recognised by a mark of DeepSeek's only; the report says so instead of giving 0.
  - **The commands above, for part B:** the trial is `b2` instead of `b` in all of them (`--trial b2`, `--after-trial b2`, `$W/trial-b2/calls.jsonl`), and before the trial, the solo runs and the counted runs
    comes the check of the limit. Everything else in them stays. The trial that decides about streamed reasoning ("part B's trial alone") is `b2`, too. The check of 60 calls is made by the
    authors' scripts, not by the harness; who uses the commands has to make it first.
  - **Seen in the try-out, before `b2`:** with `native_fc` Luna needed 0.34 (`outlines`) and 0.39 (`dspy`) of DeepSeek's time, so a solo median of about 40 to 46 s is expected (117 s in the main study). That gives B the minimum delay of 10 s; below a median
    of 30 s the criterion is not met. The first token came after 53 to 76 % of a call's time (as the plan counts it, the eight runs one by one), so the time to the first token and the tokens per second will probably not be reported. The
    rules for both stay.
  - **Money.** The try-out cost $1.00, so `spending_limit` is now $25 in both server files. Part A goes on from the copy of the harness that was made before its first run, and part B
    gets a copy of its own with these changes.
