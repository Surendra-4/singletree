# Switch ablation for `Qwen3.5-4B-Q4_K_M`

30 tasks, 1 repeat of each, per configuration. The attempts were made on 25 and 26 December 2026
by the code at commit 069d77c, one configuration after the other, and read again on 26 December
with the bench at commit 79a32ff.

The ablation was stopped before its end: 104 of 150 attempts are recorded.

Baseline: pass rate 78.6% (95% interval 60.5% to 89.8%) over 28 conclusive attempts of 30, pass@1 78.6%, pass^1 78.6% (over the tasks with every repeat conclusive). Per attempt: 7.1 steps, 16,869 tokens, 371.1 s.

An attempt is inconclusive when the machine decided how it ended and not the model. It counts as neither a pass nor a failure: pass rates are over the conclusive attempts. The speeds are medians over the same attempts. They show whether the configurations ran under comparable conditions and decide nothing.

| configuration | conclusive | pass rate (95% interval) | tokens/s | first token |
|---|---|---|---|---|
| `baseline` | 28 of 30 | 78.6% (60.5% to 89.8%) | not recorded | not recorded |
| `grounding=off` | 29 of 30 | 72.4% (54.3% to 85.3%) | not recorded | not recorded |
| `protocol=native` | 17 of 30 | 94.1% (73.0% to 99.0%) | not recorded | not recorded |
| `repair=false` | 0 of 14 | - | not recorded | not recorded |
| `env_brief=false` | 0 of 0 | - | not recorded | not recorded |

Inconclusive attempts, which `--resume` makes again:

- `baseline`: stopped by the wall clock (2): edit-parse-duration.0, shell-region-totals.0
- `grounding=off`: stopped by the wall clock (1): edit-parse-duration.0
- `protocol=native`: stopped by the wall clock (3): edit-parse-duration.0, ground-module-fix.0, read-log-errors.0
- `protocol=native`: no model step completed (10): read-price-quote.0, retry-ambiguous-edit.0, retry-export-flag.0, retry-migration-order.0, retry-second-bug.0, shell-conf-archive.0, shell-region-totals.0, shell-sha256sums.0, shell-top-words-script.0, shell-unique-emails.0
- `repair=false`: no model step completed (13): edit-low-stock.0, edit-lru-cache.0, edit-median.0, edit-paginate.0, edit-parse-duration.0, edit-slugify.0, ground-config-env.0, ground-module-fix.0, ground-ticket-close.0, ground-user-record.0, multi-add-currency.0, multi-error-code.0, multi-moved-import.0
- `repair=false`: stopped by the wall clock (1): multi-config-key.0

Each row changes one switch and is compared with the baseline on the same tasks and repeats. A pair with an inconclusive side is left out, and a comparison that keeps less than 80% of its 30 pairs gets no verdict. The difference is in percentage points of pass rate; steps, tokens and seconds are changes per attempt. Brackets hold a bootstrap interval over tasks. The intervals hold jointly at 95% over the 4 comparisons (each alone is a 98.75% interval), so a verdict of helps or hurts is one that chance is unlikely to explain.

| switch | pairs | difference | steps | tokens | seconds | verdict |
|---|---|---|---|---|---|---|
| `grounding=off` | 28 of 30 | -3.6 (-14.3 to +0.0) | -0.4 (-1.3 to +0.0) | -1,257 (-3,787 to -4) | -22.8 (-60.8 to +1.2) | no clear difference |
| `protocol=native` | 17 of 30 | +5.9 (+0.0 to +29.4) | -0.4 (-2.2 to +0.9) | +418 (-5,055 to +4,777) | +14.7 (-67.2 to +108.6) | not enough conclusive pairs |
| `repair=false` | 0 of 30 | - | - | - | - | not enough conclusive pairs |
| `env_brief=false` | 0 of 30 | - | - | - | - | not enough conclusive pairs |

A true difference under about 12.1 points would probably go unseen with this design (80% power). Twice the repeats would bring that to 12.1 points, twice the tasks to 8.4 points.

Profile: none was written, because the ablation was stopped.
