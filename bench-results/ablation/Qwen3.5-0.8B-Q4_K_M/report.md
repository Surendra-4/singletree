# Switch ablation for `Qwen3.5-0.8B-Q4_K_M`

30 tasks, 2 repeats of each, per configuration.

Baseline: pass rate 10.0% (95% interval 4.3% to 21.7%), pass@2 16.7%, pass^2 3.3%. Per attempt: 13.2 steps, 40,664 tokens, 129.9 s.

Each row changes one switch and is compared with the baseline on the same tasks and repeats. The difference is in percentage points of pass rate; steps, tokens and seconds are changes per attempt. Brackets hold a bootstrap interval over tasks. The intervals hold jointly at 95% over the 4 comparisons (each alone is a 98.75% interval), so a verdict of helps or hurts is one that chance is unlikely to explain.

| switch | pass rate | difference | steps | tokens | seconds | verdict |
|---|---|---|---|---|---|---|
| `grounding=off` | 10.0% | +0.0 (-8.3 to +10.0) | -0.8 (-2.4 to +0.5) | -4,103 (-10,622 to +2,176) | -4.6 (-73.6 to +60.8) | no clear difference |
| `protocol=native` | 3.3% | -6.7 (-18.3 to +3.3) | -10.2 (-12.5 to -8.2) | -32,712 (-42,325 to -24,490) | +481.4 (+369.1 to +606.9) | no clear difference |
| `repair=false` | 1.7% | -8.3 (-21.7 to +0.0) | -9.9 (-11.8 to -8.1) | -31,340 (-40,178 to -22,904) | +497.0 (+437.8 to +559.5) | no clear difference |
| `env_brief=false` | 5.0% | -5.0 (-15.0 to +5.0) | -9.4 (-12.0 to -7.3) | -30,548 (-39,715 to -22,361) | +411.4 (+327.4 to +485.4) | no clear difference |

A true difference under about 14.8 points would probably go unseen with this design (80% power). Twice the repeats would bring that to 10.7 points, twice the tasks to 10.2 points.

Profile: no change helped; the defaults stand.
