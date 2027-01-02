# Measured results

Unless a section names another machine, everything on this page was measured from 25 to 27
December 2026 on one shared server: 16 CPU
cores, 58 GB of memory, no GPU, Ubuntu 24.04, with other people's jobs running. The load on the
box is stated next to each number because it changes them. Nothing here is a claim about other
hardware.

**The system prompt has changed since.** On 27 December 2026 the wording of the base system prompt
changed slightly: "lines marked [harness]" became "lines that start with [harness]". A message that
the user sends during a run is now introduced by the line "[harness] The user says:". Measured with
a real model after the change: the second stall measurement and its repeat with a bounded answer,
under "Asking for the answer on the second stall" (the 0.8B model at 2 threads, on a machine whose
CPU the host limited); a two-turn session in the web interface, described under "One session through
the whole stack"; and the smoke checks of the compose deployment, under "Deployment" (27 December,
an image built from 3f37e11, the 0.8B model at 2 threads). The numbers of the task suite and of both
ablations are from before it, so what the change does to them is not known. Running the graded tasks
and both ablations with the new wording is still open: it needs a machine that is not limited in
CPU.

## Real models

llama.cpp build b13368, CPU only, 8192 tokens of context per slot, and 8 threads where a number
does not say otherwise. The task suite is the 30 tasks in `bench/`, each with a hidden grader.

| Model | Tasks | Passed | Notes |
|---|---:|---:|---|
| Qwen3.5-4B (Q4_K_M) | 12 (two per category) | 10 | Both failures are multi-file edits, and both are the model's. |
| Qwen3.5-0.8B (Q4_K_M) | 30 | 3 | Run before the fixes below. 22 failures are the model's (mostly repeating a step), 5 were harness faults. |

One attempt per task, so these are a first look and not a comparison. The paired ablation of the
0.8B model is under "Switch ablation of the 0.8B model" below.

What the logs of those runs show:

- **Prompt cache.** 87.4% (0.8B) and 80.8% (4B) of all prompt tokens were served from the
  server's cache, because the prompt only grows at its end and a session keeps its slot.
- **Time to first token** on this CPU: median 1.25 s, 90th percentile 3.2 s (0.8B); median
  6.2 s, 90th percentile 23 s (4B).
- **Schema-constrained calls.** With the JSON action enforced by the server, none of the 437
  tool calls across both models needed repair. 13 of them, all from the 0.8B model, were well
  formed but invalid: `timeout_s: 0`. Such a value now falls back to the default. Without
  enforcement, in a
  separate 20-call test of the 0.8B model, 4 replies needed repair and none was unreadable.
- **Reference grounding.** In a live test the 0.8B model asked for a file that did not exist,
  and decoding forced the name onto one that did. No run in the suite failed because grounding
  refused a valid path.
- **The stall guard is weak on a tiny model.** Of 35 notes telling the 0.8B model it was
  repeating itself, 10 were followed by a different call.

Harness faults these runs found, all fixed with tests: an unbounded `thought` could eat the
whole output limit (now capped at 600 characters); four full tool outputs overflowed an 8K
window (old outputs are now elided down to the newest before giving up); the note after a
failed completion check was empty when the check printed nothing.

### Asking for the answer on the second stall

The first stall note asks the model to try something else. With `final_on_stall` on, the default,
the second one takes the tools away for a step and asks for the final answer. With it off, the
second is like the first, and a third ends the run as stalled. Qwen3.5-0.8B ran a two-turn session
(create `notes.txt` with one line and read it, then add a second line and say how many lines the
file has) with seeds 1 to 12, each seed once with the switch off and once with it on: 24 runs per
arm, a run being one turn.

Conditions: 27 December 2026, 07:43 to 12:31 UTC, commit 3f37e11; llama.cpp build b13368, CPU only,
2 threads, one slot of 8,192 tokens, a model server started anew for each arm of each seed; the
Docker sandbox; 16 steps and 1,800 s per run. Odd seeds ran the arm without the switch first, even
seeds the arm with it. The host held back 9% to 49% of the CPU during the runs, and the load average
was 0.04 to 21 (median of the runs' medians 2.3). The model server wrote 3.4 to 6.7 tokens a second.

| | Switch off | Switch on |
|---|---:|---:|
| Completed with an answer | 9 | 23 |
| Ended as stalled | 14 | 0 |
| Ended at the step limit | 1 | 1 |
| Got a second stall note | 14 | 14 |
| File right after the first turn | 12 of 12 | 12 of 12 |
| File right after the second turn | 7 of 12 | 5 of 12 |
| Steps per run, mean | 8.4 | 7.2 |
| Tokens per run, mean, prompt and written | 22,000 | 18,500 |
| Tokens written, all runs | 21,700 | 25,500 |
| Seconds per run, mean | 281 | 310 |

A full stop at the end of a line counts as right. The logs of all 24 sessions replayed identically
with `singletree replay`.

**What followed the second note.** The two arms of a seed made the same model steps up to the first
step without tools, so a difference between them starts there. The same 14 runs, by seed and turn,
got a second note in both. Without the switch all 14 ended as stalled, after three or four more
steps each. With it all 14 ended with an answer from the step without tools:

- 6 were cut off at the 1,024-token output limit, in a text that had begun to repeat itself. Each
  began with a true statement about the file and took three to five minutes to write.
- 2 gave a line count of two for a file of one line.
- 1 only repeated the request.
- 5 answered what was asked, 2 of them going on to say what the model would do next.

In 6 of the 14 runs the file was not what had been asked for, and none of the 14 answers said that
anything asked for had not been done, although the note asks the model to say so.

**An answer is not the same as correct work.** The file was right after fewer second turns with the
switch on, 5 of 12 against 7. Of the 11 second turns that ended with an answer there, the file was
right after 4. The step without tools cannot change a file, and in the other arm no step after a second
note changed one. The two turns of difference are in seeds 7 and 12, where the first turn had ended
with a cut-off answer in one arm and as stalled in the other, so the second turn began from a
different history. In the 8 seeds where it began from the same history, the file was right after 4
in both arms. Two seeds cannot show whether a long, repeating answer in the history leads the next
turn astray or whether this is chance.

**The prompt cache.** Where the server enforces the JSON schema, the step without tools now keeps
the prompt as it was (`docs/ARCHITECTURE.md`, "Stall guard"). In the 14 such steps, 1,990 to 4,659
of 2,155 to 4,871 prompt tokens came from the server's cache, 40,962 of 43,874 in all: the whole
prompt of the step before but its last 4 tokens.

**With the answer bounded.** After this measurement the `final` text of the step without tools was
bounded to 1,000 characters where the server enforces the schema (`docs/ARCHITECTURE.md`, "Stall
guard"). The ten seeds that have such a step were run again with the switch on; seeds 6 and 10 have
none, so the bound cannot change them, and they were not run again. Conditions: 27 December 2026,
22:25 to 23:51 UTC, commit bd25074, everything else as above. The load average was 0.1 to 10 and the
host held back 9% to 21% of the CPU, less than in the runs compared with (9% to 44%), so the times
of whole runs say nothing about the bound. In all ten seeds the model steps and requests up to the
first step without tools were the same as before, and that step had the same number of prompt tokens
and of cached ones, so each new run is paired with an old one.

| Ten seeds, switch on | Unbounded | Bounded |
|---|---:|---:|
| Steps without tools | 14 | 14 |
| Answers that ended on their own, 40 to 254 characters | 8 | 7 |
| Cut off at the output limit, 3,241 to 4,843 characters | 6 | 0 |
| Cut at the bound, 998 to 1,000 characters | 0 | 7 |
| Tokens written in those 14 steps | 7,100 | 3,100 |
| Runs completed with an answer, of 20 | 20 | 20 |
| File right after the first turn | 10 of 10 | 10 of 10 |
| File right after the second turn | 4 of 10 | 6 of 10 |
| Steps per run, mean | 7.4 | 7.3 |
| Tokens per run, mean, prompt and written | 18,900 | 18,000 |

The six answers that had run to the output limit took 186 to 282 s each. At the same seeds and turns
the bounded ones took 58 to 102 s and 274 to 428 tokens. The seven answers that ended on their own
this time are the same, character for character, as before.

The bound shortens a repeating answer and does not stop the repeating. The seven cut answers repeat
themselves as the long ones did, and are cut off wherever the bound falls, with no mark to say so.
Some end in something odd, such as "the 1." or two Chinese characters: what still fitted. In the
four runs of these steps that left a wrong file the answer did not say so, and in seed 2 it said
that the file had two lines when it had four. The answer of 998 characters is a cut one too, as far
as the reply shows: seven times before, its text had gone on from `'singletree` with ` works.'`,
and the eighth time, at 996 characters, it wrote `'.` and ended, as it would if the next token no
longer fitted (the tokenizer was not consulted). Since this run a step whose answer is exactly at
the bound is recorded as cut, and the interface says under every answer that the guard asked for
that it was asked for; not measured again, since nothing a model does changes.

In six seeds (1, 3, 5, 8, 9 and 11) no answer reached the bound, and the whole session was the same,
step for step, as before. Seed 4's cut answer was the last step of its session. In seeds 2, 7 and 12
the first turn's answer was cut, so the second turn began from a shorter history. Seeds 7 and 12,
which had left a wrong file, left the right one, and seed 12's second answer, which had ended on its
own after 173 characters, now repeated itself up to the bound. Seed 2 went wrong again, in another
way: the model appended the second line four times, the first of them onto the end of the first
line, which had no newline. Three cases are too few to say whether the shorter history made the
difference. All ten logs replayed identically with `singletree replay`. Ten seeds of one session are
a small sample.

**The earlier run** was made with the older engine and wording: seeds 1 to 7, 4 threads at
`nice 10`, 600 s per run, on an overloaded machine (load average 20 to 58, a second model server on
8 threads, 0.4 to 8 generated tokens a second). Without the switch 9 of 14 runs completed with an
answer and 5 ended as stalled; with it 13 and 1. A second note came in 5 runs without the switch,
all of which stalled, and in 9 with it, of which 8 answered and the ninth wrote to the output limit
and left nothing readable. The file was right after 12 and after all 14 of the runs. A run took 6.2
steps and 13,000 tokens on average without the switch, 6.9 steps and 14,900 tokens with it. The step
without tools got 0 to 1,821 of its 1,289 to 3,531 prompt tokens from the cache, because its system
prompt no longer listed the tools. All 7 logs recorded with the switch on replayed identically.

More runs stalled this time without the switch: 14 of 24 against 5 of 14, and 8 of 14 on the same
seeds 1 to 7. This measurement cannot say whether the new wording of the system prompt, the engine
changes, the 2 threads or chance did it, because all of them changed at once. Twelve seeds of one
session are a small sample, and the switch has not been measured on the graded tasks of the suite.

### Switch ablation of the 0.8B model

`singletree bench ablate` compared the default switches with four single changes: reference
grounding off, native tool calls, repair off, and no workspace listing. The conditions:

- Qwen3.5-0.8B (Q4_K_M), llama.cpp with 8 threads at `nice 10` and two slots of 8,192 tokens,
  two attempts at once, the Docker sandbox.
- All 30 tasks, 2 repeats, 5 configurations: 60 attempts each, 300 in all.
- The code at commit 069d77c, which is older than this page and has no `final_on_stall`.
- The sandbox image of that day, which had `python3` but no `python` command and no pytest. The
  image has both now.
- Started on 25 December at 04:25 UTC. The server was restarted at 09:02, after 150 attempts. The
  job went on at 09:57 with `--resume` and ended at 23:07.

| Configuration | Passed | Difference in points (interval) | Stopped by the time limit | No model step at all |
|---|---:|---|---:|---:|
| Baseline | 6 of 60 (10.0%) | | 1 | 0 |
| `grounding=off` | 6 of 60 (10.0%) | +0.0 (-8.3 to +10.0) | 2 | 0 |
| `protocol=native` | 2 of 60 (3.3%) | -6.7 (-18.3 to +3.3) | 32 | 27 |
| `repair=false` | 1 of 60 (1.7%) | -8.3 (-21.7 to +0.0) | 43 | 39 |
| `env_brief=false` | 3 of 60 (5.0%) | -5.0 (-15.0 to +5.0) | 36 | 34 |

The differences are paired with the baseline on the same tasks and repeats. The intervals are
bootstrap intervals over tasks and hold jointly at 95%. Every one of them includes zero, so no
difference was shown for any of the four switches.

The last three rows are not a fair test of their switch. The configurations ran one after the
other, and from the third on the model server was often too slow for a run to finish within its
time limit (600 s, or 900 s for three of the tasks). In the first 120 attempts one model call got
no answer within 600 s; in the other 180 it was 109. The likely reason is the other work on the
box: the load average was 47 at 18:54 UTC and 77 at 19:12. So the fewer steps, the fewer tokens
and the longer times that the report shows for these three cannot be read as effects of the switch
either. They have to be run again on a quieter machine.

The bench was changed because of this run. An attempt that the machine ended (no model step, a
failing model server or sandbox, the time limit) is now recorded as inconclusive, tried again,
and left out of the paired comparison. The configurations of a task run back to back in a
shuffled order, so a busy hour falls on all of them. A comparison that keeps fewer than 80% of
its pairs gets no verdict and no place in the profile. Read again under that rule, this run's
`grounding=off` comparison keeps 57 of its 60 pairs and shows no clear difference; the other
three keep 14, 9 and 18 pairs, which is not enough for a verdict. A new run from the current
code, with `final_on_stall=false` as a fifth change, has not been made yet. It waits for a machine
that is not limited in CPU.

The sample is small as well. By the report's own estimate, a true difference under about 14.8
points would probably go unseen with 2 repeats of 30 tasks. The baseline solved 5 tasks at least
once and 1 task both times.

The report is in `bench-results/ablation/Qwen3.5-0.8B-Q4_K_M/`. The model's profile,
`profiles/Qwen3.5-0.8B-Q4_K_M.toml`, names no switch: a server that loads it gives this model the
defaults, as it would without it. The log of every attempt is not in the repository.

### Switch ablation of the 4B model, stopped part way

The same job went on to Qwen3.5-4B (Q4_K_M) with one repeat: the same code (commit 069d77c), the
same sandbox image, llama.cpp with 8 threads and two slots, one attempt at a time. It started on
25 December at 23:07 UTC and was stopped on 26 December at 12:46 UTC, after 104 of its 150
attempts, because the machine was overloaded for most of that day and was then limited to about
four processors. The configurations ran one after the other, so the later ones took the load.
Its attempts were read again with the bench as it is now, which leaves out the attempts the
machine ended:

| Configuration | Conclusive attempts | Passed (95% interval) | Paired difference in points (interval) | Verdict |
|---|---:|---|---|---|
| Baseline | 28 of 30 | 78.6% (60.5% to 89.8%) | | |
| `grounding=off` | 29 of 30 | 72.4% (54.3% to 85.3%) | -3.6 (-14.3 to +0.0), 28 pairs | no clear difference |
| `protocol=native` | 17 of 30 | 94.1% (73.0% to 99.0%) | +5.9 (+0.0 to +29.4), 17 pairs | not enough conclusive pairs |
| `repair=false` | 0 of 14 | | | not enough conclusive pairs |
| `env_brief=false` | not run | | | |

So this run says one thing with some weight: on these 30 tasks the 4B model with the default
switches passed 22 of the 28 attempts that the machine let finish. It shows no clear effect of
reference grounding, and it cannot say anything about the other switches. The pass rate of the
`protocol=native` row is over the 17 tasks that got through and is not comparable with the
baseline's. One repeat of 30 tasks would probably miss a true difference under about 12 points.
The report is in `bench-results/ablation/Qwen3.5-4B-Q4_K_M/`. No profile was written for this
model.

### January 2027: two baselines, and three defects in the action protocol

Measured on 1 and 2 January 2027, not on the shared server. The code is `main` at 49ac582
(0.2.1 and one later repair) unless a line says otherwise. Every run: llama.cpp build b13368,
the Q4_K_M files, one slot, 16,384 tokens of context, the 30 tasks of `bench/` with their hidden
graders, the tasks' time limits multiplied by four, attempt number N made with seed N.

**Baselines on a CPU.** GitHub's hosted runners: 4 processors, 16 GB, no GPU, 4 threads, the
sandbox image under Docker. Two attempts per task.

| Model | Attempts | Passed | Failed how |
|---|---:|---:|---|
| Qwen3.5-2B | 60 | 21 (35%) | 24 finished with a wrong result, 14 ran out of steps, 1 stalled |
| Qwen3.5-4B | 60 | 49 (82%) | 11 attempts on 6 tasks |

No attempt was inconclusive. The model time was about 90 minutes for the 2B and 2.6 hours for
the 4B.

**The same code and seed do not repeat on these runners.** Twenty attempts of the 2B were made
twice, on different runners of the same kind: 17 got the same verdict and 4 took the same steps
and tokens. A difference of a few passes between two runs of this size on these machines is
therefore noise.

**What the 39 failed attempts of the 2B showed.** All were read. Three causes were defects of
the harness and not of the model:

1. *A thought ended at its first double quote.* Under the schema the model wrote
   `"thought":"The test expects that after cache.put("` and the string was closed there: 40 of
   591 steps, in 15 attempts. The step after a cut thought repeated an earlier call 52% of the
   time, against 27% after a whole one.
2. *A file made by a command could not be named.* Reference grounding offered only the paths the
   harness had seen in tool results, so after `sha256sum ... > SHA256SUMS` the model could not
   read its own file back and was given another file in its place.
3. *Line numbers copied from `read_file` into an edit were refused*, five times.

**The repairs** (0.2.2): the schema gives `thought` a pattern under which a bare double quote
cannot be written and the string closes only after `.`, `!` or `?`, with escaped quotes and line
breaks still allowed; a workspace snapshot now adds the files a step created or changed to the
references the model may name; `edit_file` leaves out line numbers copied from `read_file` and
says so.

**Before and after, on a GPU.** One Kaggle session each: a Tesla T4, the 2B, four attempts per
task with the same seeds in both arms. There is no Docker there, so commands ran as a separate
user with no network, with Python 3.13 and pytest 8.3.5 in place of the sandbox image.

| | Before (49ac582) | After (2248564) |
|---|---:|---:|
| Passed, of 120 | 30 | 38 |
| Thoughts cut short, of all thoughts | 109 of 1,249 | 0 of 1,145 |
| Thoughts with a line break | | 75 |
| Attempts that made one call three times or more | 53 | 42 |
| Notes from the stall guard | 52 | 39 |
| Edits accepted with line numbers left out | | 7 |
| Files made by a step and added to the references | | 22 |

Eighteen attempts passed only after the repairs and ten only before; a sign test on those 28
gives p = 0.19. So the pass rate did not get worse and may have improved; 120 pairs cannot say
which. What the run does show is that each repair does what it was written to do.

**The same two arms on a CPU.** GitHub's runners as for the baselines, four attempts per task:
the unrepaired code passed 34 of 119 (one attempt was not made) and the repaired code 37 of 120;
nine attempts passed only after and six only before (p = 0.61). The stall guard gave 69 notes
before and 40 after. On these machines that difference in passes is within the noise described
above; it points the same way as the GPU run, and both together are 64 of 239 before and 75 of
240 after.

**The 4B model, before 0.2.2 was tagged.** The repairs were found with the 2B model, so the 4B was
run to see that they do not cost it anything. On GitHub's runners, two attempts per task as for its
baseline: 49 of 60 with the unrepaired code and 53 of 60 with the repaired code. Five tasks gained
an attempt or two (`edit-parse-duration` went from 0 of 2 to 2 of 2) and one lost one. On these
machines the same code does not repeat attempt for attempt, so this says "not worse" and no more.
On the GPU the repaired code passed 97 of 120 (four attempts per task). `shell-conf-archive`
failed every attempt of the 4B in all three runs.

A first version of the pattern also kept the backslash out of a thought, and with it line breaks
and escaped quotes. On the first 40 attempts of a CPU run it passed 8 where the unrepaired code
passed 12: on two reading tasks the model had been listing the matching lines in a thought of
several lines before writing its answer, and no longer could. That version was withdrawn before
the run ended.

**What still fails after the repairs**, from the 82 failed attempts of the second arm: in 22 the
file the request asked for did not exist at the end (the answer was given as text, or the file
was written in another folder); 36 made the same call three times or more; in 4 (7 in the first
arm) the model did not close a long string, mostly the new text of an edit, and wrote on until
the output limit. None of these is repaired yet.

### Sorted keys in the schemas of optional tools

Since 0.2.1 the schemas of the optional tools reach the model with their keys sorted. Whether the
order changes what a model does was measured on the shared server on 1 and 2 January 2027, with the
code of 0.2.1: ten tasks that each need one optional tool, the same seeds in both arms, and a
pass when the tool was called with the right arguments.

| Model | Attempts per arm | Sorted keys | The authors' order | Sign test |
|---|---:|---:|---:|---|
| Qwen3.5-4B | 60 | 55 | 54 | p = 1 |
| Qwen3.5-0.8B | 100 | 48 | 57 | p = 0.20 |

The 0.8B called the tool at all in 53 attempts with sorted keys and 64 with the authors' order
(p = 0.07). So there is no measurable effect on the 4B, and a lean towards the authors' order on
the 0.8B that 100 pairs cannot confirm. Nothing was changed.

### One session through the whole stack

After the last merge, a session was run over HTTP against the real stack: llama.cpp with
Qwen3.5-0.8B, one server process (API and worker), SQLite, and the Docker sandbox. Two turns:
"create notes.txt with this line, read it and tell me what it says", then "add a second line
and tell me how many lines it has". Both runs completed in three steps each (33.5 s and
27.1 s). Every call was a schema-enforced JSON action and none needed repair; the path
arguments of the second and later calls were restricted to the files the session had seen. In
the second turn 5,256 of 5,813 prompt tokens came from the cache. The exported log (38 events)
replayed identically with `singletree replay`.

**The session in the README's pictures** was held in the web interface on 27 December 2026, at commit
3f37e11: llama.cpp build b13368 with Qwen3.5-0.8B (Q4_K_M), CPU only, 2 threads, one slot of 8,192
tokens, one server process, SQLite, and the Docker sandbox. The machine's CPU was limited by its host
and other jobs ran on it (one-minute load average 1.8 to 9.7, read before and after each of the two
attempts). Right before, the model server read 22 tokens a second and wrote 5. The first message asked
for `wordcount.py`, two unittest tests for it and a run of them, the second for one more test and
another run. The completion check was `python3 -m unittest -q`.

| Run | Steps | Time | Prompt tokens | From the cache | Written |
|---|---:|---:|---:|---:|---:|
| First | 7 | 445.3 s | 11,410 | 9,350 (81.9%) | 1,575 |
| Second | 5 | 146.5 s | 12,603 | 11,714 (92.9%) | 445 |

Both runs completed, and the check passed in both. The server enforced the JSON schema in every model
call, and none of the model's 9 tool calls needed repair. One reply could not be used: the model wrote
until the 1,024-token limit, which took 229 s of the first run, and the harness asked it again. Three
commands failed, and the model went on after each. Its work has faults that the check does not see.
The test file holds a copy of `count_words` and does not import `wordcount.py`. The model added a test
for an empty list that nobody had asked for, and when it failed made it the same as the one for an
empty string. Its last answer speaks of two tests where there are four.

It was the second of two attempts. In the first, the same message ended as stalled after 13 steps and
672.7 s: the test file did not import the function, and the model sent the same edit nine times, one
that changes nothing. Both exported logs (75 and 86 events) replayed identically.

Both ran with the wording that the system prompt has had since 27 December. The second shows that a
session works from end to end with it. Two attempts are not a measurement: they do not show whether
the model does better or worse than before.

## Load

A scripted model that emits 30 tokens a second and 45 tokens per run (so a run takes 1.5 s when
nothing waits), real HTTP, one stream per user, server processes at `nice 10`. The load
generator used at most 0.21 cores, so it was not the limit.

SQLite, one process:

| Users | Runs/s | First output p50 / p95 | Completed p95 | Errors | Memory | Box load |
|---:|---:|---|---|---:|---:|---:|
| 50 | 31.1 | 93 ms / 192 ms | 1.8 s | 0 | 82 MB | 7 |
| 300 | 47.2 | 1.6 s / 3.8 s | 11.4 s | 0 | 117 MB | 10 |
| 2,000 | 24.8 | not recorded | not recorded | 0 | 194 MB | 11 |

At 2,000 users every stream stayed open and no request failed. One event loop tops out near
45 to 50 runs a second, which is about 2,000 streamed tokens a second.

PostgreSQL, API and worker processes on one database (memory is per API process):

| Processes | Users | Runs/s | First output p50 / p95 | Completed p95 | Errors | Memory | Box load |
|---|---:|---:|---|---|---:|---:|---:|
| 1 api + 2 workers | 100 | 49.4 | 323 ms / 608 ms | 2.2 s | 0 | 107 MB | 20 |
| 1 api + 2 workers | 1,000 | 33.7 | 8.0 s / 16.1 s | 24.5 s | 684 answered 503 | 163 MB | 16 |
| 3 api + 3 workers | 1,000 | 96.4 | 1.2 s / 3.5 s | 13.3 s | 0 | 120 MB | 23 |
| 3 api + 3 workers | 2,000 | 88.6 | 3.0 s / 11.3 s | 30.2 s | 0 | 147 MB | 25 |
| 4 api + 2 workers | 2,000 | 65.0 | 5.8 s / 13.8 s | 35.7 s | 0 | 128 MB | 23 |

One API process is past its limit at 1,000 users: its event loop is saturated while the
database sits idle. It now degrades instead of breaking: requests it cannot serve get 503 with
`Retry-After`, and streams end between frames and resume from the client's last event. Adding
processes removes the limit: three API and three worker processes served 2,000 users with no
errors and no dropped streams. In that run every process used about 0.6 of a core, so the box
was the limit, not the design. Each process opens up to 15 database connections.

With one tool call per turn at 100 users: 18.5 runs/s on SQLite and 33.7 on PostgreSQL, no
errors. With 4 inference slots and two tenants of 30 and 10 users, each tenant completed 51
runs in the same time: the scheduler shares slots by tenant, not by request count.

Fixes that came out of profiling: SQLite appends now run as one call per transaction (first
output at 100 users went from 1,192 ms to 496 ms at equal box load); counting a tenant's active
sessions uses a partial index (1.9 ms to 15 µs at 20,000 sessions); the PostgreSQL bus sends one
statement per batch of deltas where it sent one per token.

## Scheduling (simulation)

Four slots, two seconds per call. Tenant A submits 40 calls at once; tenants B to F submit one
call each a second later.

| Policy | Wait of B to E | Wait of F | Wait of A, p50 / max |
|---|---:|---:|---|
| First come, first served | 19 s | 21 s | 8 s / 18 s |
| Singletree | 1 s | 3 s | 12 s / 22 s |

Twelve sessions of three tenants taking turns on four slots, 200 calls, mean of 40 seeds. A hit
means the call got the slot whose cache still holds that session:

| Pause between a user's turns | Any free slot | Singletree |
|---|---:|---:|
| 10 to 40 s | 17% | 32% |
| 30 to 90 s | 30% | 70% |
| 60 to 180 s | 37% | 79% |

When every slot is always busy both policies score 0%: affinity only helps when there is a
choice. The simulation is `uv run python -m tests.scheduler.simulation`.

## Sandbox and store

- Docker sandbox: first command of a session (container start included) 526 ms median; later
  commands 208 ms median, 255 ms at the 95th percentile, of which 148 ms is `docker exec` itself.
- Snapshot of a 2,000-file workspace: 603 ms the first time, 86 ms when nothing changed.
- Single-event appends: 1,600 to 3,300 a second on SQLite; 340 to 1,360 a second on one
  PostgreSQL connection and 1,600 to 5,300 a second across 64 sessions. These varied a lot with
  the box's load.

## Crash and resume

Two end-to-end tests kill the server process with SIGKILL, once while the model is answering
and once while a shell command is running, and start it again. In both the run finishes, the
client that reconnects with its last event id receives the rest of the log with no gap and no
repeat, and the command that was running is not run a second time: the model is told it was
interrupted.

## Deployment

The image in `deploy/Dockerfile` was built and the compose stack was started with the scripted
model in place of llama.cpp. Health and readiness answered, a tenant and key were created with
the CLI, a tool call ran in a session container as a non-root user with no network, and deleting
the session removed the container. The llama.cpp service of the compose file was not started in
that check.

It was started on 27 December 2026, by the steps of `docs/OPERATIONS.md`: PostgreSQL 17, the image
built from commit 3f37e11, and `ghcr.io/ggml-org/llama.cpp:server` as it was that day
(sha256:997afcc08f53, created 27 December) with `unsloth/Qwen3.5-0.8B-GGUF:Q4_K_M` from Hugging Face.
The model server had 2 threads, one slot of 8,192 tokens and a container limited to 2 CPUs. The
machine was the one above, limited in CPU by its host, with a load average of 2 to 7. The images were
pulled before. `docker compose up -d` returned after 23 s, with the model downloaded and loaded in that
time, and `/readyz` answered 200 after 32 s.

`singletree smoke --timeout-s 900` passed three times out of three:

| | Run | What the model did |
|---|---:|---|
| First, nothing cached | 381.5 s | called tools although the message says not to, and once wrote until the 1,024-token limit |
| Second, straight after | 6.6 s | not looked at |
| Third, after the model server was replaced | 54.6 s | answered in one call of 53.8 s |

The first would have failed with the default limit of 300 s. In the third, the model server read its
1,187 prompt tokens at 25 a second and wrote 33 at 5 a second.

The start showed one thing to change. llama.cpp also fetched the part of the model that reads images
(207 MB), which Singletree never uses. The compose file now turns that off, and the third check ran
that way: the model server took 389 MB after loading, where it had taken 621. A `LLAMA_THREADS`
setting was added for the run. After `docker compose down -v` no container, volume or network of the
project was left.

### The upgrade from 0.1.0 to 0.2.0, and the new tools on a running instance

29 December 2026, on the same machine: one server process on SQLite, started with `uv run`, not under
the compose file, with the scripted stand-in model. No real model took part.

A backup was made with 0.1.0 (schema 7). The process was stopped, the code and the built interface
replaced by those of 0.2.0, and the dependencies installed. The first start brought the schema to 12.
`/readyz` answered ready and the one session from before was listed. A second instance, with 48
tenants and 11 sessions, was upgraded the same way.

Then, with web fetching, memory and one MCP server turned on in the configuration, one session called
each new tool once by directive:

| Call | Result |
|---|---|
| `remember` | saved a note; a session made afterwards was shown it before its first step, and `recall` found it |
| `web_fetch` of `https://example.com/`, written in the user's message | the page's title and text |
| `web_fetch` of `http://169.254.169.254/...`, written in the user's message | refused before any request: not on the public web |
| a tool of an MCP server (the stdio server of the test suite, as a process on the host) | its answer |
| `delegate` | a nested conversation that listed the workspace, and its answer |

The session's log held one `tools.offered` with the eight tools it was given. This shows that the
parts are wired together on a running server. It says nothing about how a model uses them. An address
that the session was never shown could not be tried this way, because a directive is itself a user's
message; the test suite covers that case. Not tried: PostgreSQL, the compose file, a real SearXNG, a
third-party MCP server, a real identity provider.

### The upgrade from 0.2.0 to 0.2.1

1 January 2027, the same instance: one server process on SQLite, started with `uv run`, with the
scripted stand-in model. No real model took part.

The process was stopped and a backup made with the 0.2.0 code (schema 12: 1 tenant, 3 sessions,
139 events, 1 note, 5 files). The code and the built interface were replaced by those of 0.2.1. The
first start brought the schema to 13 and filled the two new columns of the one tenant. `/readyz`
answered ready with `mcp:demo` true, `/v1/meta` gave the version 0.2.1 and `limits.max_note_chars`,
and the 3 sessions and the note were listed.

Looked at afterwards, the same day:

- **The admin page's routes**, on this instance and on a second one with 48 made-up tenants that
  was upgraded the same way (schema 12 to 13, 48 names and 47 addresses filled). A one-time link
  signed in and did not work a second time. The overview, the series and one user's page
  answered. The users list was walked in pages of 7 in each of its ten orders (five sort keys,
  both directions): every walk returned all 48 users once, in order. A search returned what a
  filter over all users gives, over ten pages for the widest one.
- **The tenant a sign-in gets**, on a copy of that second database as 0.2.0 left it. After the
  migration, each of its 47 addresses found its tenant, also written in capitals and with spaces
  around it, and no tenant was made. A new address made one tenant, and a second sign-in with it
  in capitals found that one. SQLite's plan for the lookup is a search of `tenants_by_email`.
  This is the store's part of a sign-in; the whole sign-in against a stand-in provider is what
  the browser suite runs on every commit of `main`.
- **The interface at phone size**, on this instance, in Chromium at 360 px and in WebKit as an
  iPhone 15: the new-session page, the three sessions with their work opened, and the Memory
  page. No page was wider than its screen and the console had no error. Each web address in a
  step or work line took one line (6 in Chromium, 5 in WebKit, 4 of them cut), and no row took
  more than two. On the Memory page the limit came from the server (400), a note of 500
  characters brought the warning and a disabled Add, and a short one enabled it again.

Not looked at after this upgrade: a sign-in through a real provider, an MCP server that dies, and
a real phone. Not tried: PostgreSQL and the compose file.
