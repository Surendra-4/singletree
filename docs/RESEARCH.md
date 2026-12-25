# What exists, what is proven, and why Singletree is built this way

Research date: 25 December 2026. Six research passes read primary sources where they could
(official docs, changelogs, source files, arXiv abstracts). A claim marked *(unverified)* was seen
only in a secondary source or a search snippet. Nothing here is a benchmark we ran ourselves;
our own measurements are in `docs/RESULTS.md`.

## 1. What a harness is made of

| Part | What leading harnesses do | What Singletree does |
|---|---|---|
| Agent loop | One loop: model step, tool calls, repeat. A source study of 11 harnesses found none built on an agent framework ([arXiv 2609.00006](https://arxiv.org/abs/2609.00006)). | One loop, written as a pure `decide(state)` over an event log. |
| Action format | Native tool-call API (Claude Code, Codex, OpenCode); text or XML (Cline, Terminus); code actions (Pi Codemode, OpenCode Code Mode). | Native tool calls, or one schema-constrained JSON action, chosen from what the model server can enforce. |
| Tools | From one `bash` tool (Freehand) to dozens. | Six fixed tools. |
| Context management | Self-summarising compaction, tool-result clearing, memory files. | Elide old tool outputs first, summarise only if needed, never touch user messages. |
| Sandbox and permissions | OS sandbox plus rules or a classifier (Claude Code, Codex); containers (OpenHands); none (Pi, Freehand). | A container per session, fail closed, three permission modes. |
| Session persistence | Checkpoints (LangGraph), event streams (OpenHands), an external append-only log (Claude Managed Agents). | An append-only log outside the worker and the sandbox. |
| Rewind and fork | Claude Code `/rewind` (100 checkpoints), Pi `/tree`, assistant-ui branches. | Fork from any event, with the workspace restored from a snapshot. |
| Many users | OpenHands Enterprise and Coder Agents (self-hosted, commercial tiers); Managed Agents, AgentCore (hosted). | Tenants, keys, quotas and leases in the one self-hosted server, with no paid tier. |
| Local inference | Treated as one more provider. | Scheduled as a scarce resource: slots, real context window, fairness. |
| Measuring itself | Separate eval frameworks (Inspect, Harbor). | A built-in bench that ablates each feature and writes a per-model profile. |

## 2. The landscape in December 2026

Coding and terminal harnesses, with what changed since mid-2026:

- **Claude Code**: background subagents and forks by default, auto mode as the default permission
  mode, self-hosted environments for cloud sessions (beta). Not an open-source multi-tenant server.
  [what's new](https://code.claude.com/docs/en/whats-new.md)
- **Codex CLI** 0.179-0.180: a reviewer agent approves writes in `workspace-write`, the app-server
  gained reusable SQLite storage. [changelog](https://learn.chatgpt.com/docs/changelog?type=codex-cli)
- **OpenCode** 2.x: client/server with an HTTP API, Code Mode, nested subagents. Its server is one
  trust domain: work is scoped by directory and credentials are server-wide.
  [changelog](https://opencode.ai/changelog), [server docs](https://opencode.ai/docs/server/)
- **Pi** 1.x: Codemode; its experimental server packages were removed in 1.2.0.
  [changelog](https://unpkg.com/@earendil-works/pi-coding-agent@1.5.2/CHANGELOG.md)
- **OpenHands Enterprise**: Helm chart, Keycloak, organisations, quotas, audit log (commercial).
  [release notes](https://docs.openhands.dev/enterprise/release-notes.md)
- **Microsoft Freehand** (alpha): a 200-word prompt and one `bash` tool; its README says weaker
  models do better in traditional harnesses. [repo](https://github.com/microsoft/FreeHand)
- **Coder Agents** (GA September 2026): the agent loop runs in a self-hosted control plane.
  [announcement](https://coder.com/blog/coder-agents-ga)
- Aider is dormant; Roo Code was shut down *(unverified)*.

Platforms built for many users use one of a few patterns:

- **Append-only session log, stateless harness** (Anthropic Managed Agents): the session is a log
  outside the harness and the sandbox; every tool is `execute(name, input) -> string`; after a
  crash a new harness calls `wake(sessionId)` and continues from the last event; credentials never
  enter the sandbox. Reported effect: p50 time to first token down about 60%, p95 down over 90%.
  [post](https://www.anthropic.com/engineering/managed-agents)
- **Checkpoint per step plus a durable queue** (LangGraph Agent Server): Postgres holds threads,
  runs, checkpoints and the queue; Redis only signals. Streams resume with `Last-Event-ID`, with
  events kept 120 seconds by default. [docs](https://docs.langchain.com/langsmith/agent-server)
- **Journal and replay** (Temporal, Restate, DBOS, Inngest), **actor per session** (Cloudflare
  Agents), **microVM per session** (AgentCore: 5,000 active sessions per account in two regions).

Singletree takes the first pattern, self-hosted. The research found it only in hosted products.

## 3. What the evidence says matters

Ranked by strength of evidence, from 2026 papers that measured harness effects:

| Finding | Number | Source |
|---|---|---|
| Models differ more than harnesses overall, but among the top five models the harness matters more | median spread 47.9 points across models, 8.3 across harnesses; top five: 7.9 against 9.6 | [ShellBench](https://arxiv.org/abs/2611.32946) |
| Weaker models are far more sensitive to the harness | 5.0-9.5 points for nine models, 39.2 for a 27B Qwen | [Harness-Bench](https://arxiv.org/html/2605.27922) |
| Context management decides outcomes when the window is tight | 43 to 72 tasks solved at a 20k window by shortening old tool results and reacting to stalls | [arXiv 2608.26218](https://arxiv.org/abs/2608.26218) |
| Rule-based elision before any LLM summary is the most efficient | no numbers in the abstract | [arXiv 2609.20804](https://arxiv.org/abs/2609.20804) |
| Summaries drop rules | the first summary loses about a third of the user's rules | [arXiv 2610.31778](https://arxiv.org/abs/2610.31778) |
| A minimal tool set costs less for the same success | Claude Code costs 2.1x Pi with no detectable gap; subagents 3.0x with no gain | [HarnessTax](https://arxiv.org/abs/2612.05657) |
| Per-model harness settings help | +10 to +20 points, hand-written profiles | [LangChain](https://www.langchain.com/blog/tuning-deep-agents-different-models) |
| One run is noise | single-run noise 2.2-6.0 points; detecting 2 points needs 2-13 runs | [arXiv 2602.07150](https://arxiv.org/html/2602.07150v2) |
| Planning tools help weak models only; loop detection and completion gates are widely shipped but have no controlled ablation | | [arXiv 2609.20804](https://arxiv.org/abs/2609.20804) |

What we took from this: six tools and no subagents; elide before summarising and never compact
user messages; per-model profiles; and a bench that repeats every task and reports paired
differences, so the weakly evidenced features (stall guard, completion checks) can be measured
instead of assumed.

## 4. Small local models

The gap a harness has to close is over many turns. On BFCL v4 (April 2026 data), Qwen3 models
score 72-88% on single-turn calls but 3.6% (0.6B), 11.0% (1.7B) and 22.1% (4B) on multi-turn
([data](https://gorilla.cs.berkeley.edu/data_overall.csv)).

What users report when they run today's harnesses on small local models, most common first:

1. Tool calls printed as text (`<tool_call>`, `<function=read>`) and the turn ends with nothing
   run. OpenCode closed these as configuration issues
   ([issue](https://github.com/anomalyco/opencode/issues/62765)).
2. Ollama's default context of 2-4K tokens silently drops the system prompt and tool definitions.
3. The prompt and tool schemas take 3-10K tokens before the first message.
4. Structured-output settings break tool calls.
5. Malformed JSON loops, invented file paths, broken diffs on models around 3B.

Constrained decoding: with the prompt and format matched it does not hurt and is consistently
better ([arXiv 2610.35328](https://arxiv.org/abs/2610.35328)); it can lower correctness on
reasoning-heavy answers, and the mitigation is to let the model reason first, then constrain
([arXiv 2603.03305](https://arxiv.org/abs/2603.03305)). That is why the JSON action puts
`thought` first.

## 5. Security

- Ubuntu 24.04 restricts unprivileged user namespaces, so bubblewrap fails without a root-installed
  AppArmor profile. Claude Code runs commands unsandboxed in that case unless told to fail
  ([docs](https://code.claude.com/docs/en/sandbox-troubleshooting.md)). Singletree fails closed.
- Shared-kernel sandboxes (containers, bubblewrap) do not stop kernel bugs. In one vendor-sponsored
  study models escaped 8 of 9 misconfigured containers while hardened runc and gVisor held
  ([report](https://www.helpnetsecurity.com/2026/12/08/escape-tech-ai-agent-container-escapes/)).
  gVisor itself had a default-configuration escape chain in December 2026.
- Prompt-injection defences that depend on a model are weak: adaptive attacks beat twelve of them,
  mostly above 90% ([arXiv 2510.09023](https://arxiv.org/abs/2510.09023)). Small local models will
  be weaker still, so Singletree relies on deterministic controls: no network in the sandbox by
  default, no secrets in the sandbox, permission modes, and an audit log.

What v0.1 does not do: a microVM or gVisor driver, an egress proxy with an allow-list, per-tenant
disk quotas, SSO. `docs/SECURITY.md` states the residual risks.

## 6. Chat interfaces

Patterns adopted: one-line tool traces instead of JSON cards
([Tracecat](https://github.com/TracecatHQ/tracecat/pull/3830)); a visible queue with delivery
modes (Zed); scroll that follows only at the bottom (the most reported complaint across Claude
Code, Cursor and ChatGPT); SSE with the event sequence number as the id and replay from the
last event the client has (`after` or `Last-Event-ID`); the token stream kept out of ARIA live
regions. The most common rewind complaint is rewind that is turn-granular and loses file state.
So every recorded step of the work opens the files as they were after it, and a new session can
be forked from that step with those files.

## 7. Where Singletree is new, better, or standard

| Feature | Closest prior work | Honest status |
|---|---|---|
| Arguments constrained while decoding to references the environment has shown | ToolDec (a fixed FSM over tool names and types, [arXiv 2310.07075](https://arxiv.org/abs/2310.07075)); a theory paper on state-dependent validators with a null result ([arXiv 2608.08282](https://arxiv.org/abs/2608.08282)) | Two independent searches found no harness that harvests ids and paths from tool results into per-step schemas. It cannot fix choosing the wrong valid value. |
| A shipped command that runs paired ablations and writes a per-model profile | Hand-written profiles (LangChain); research-only ablations (Harness-Bench, HarnessTax) | Not found as a product feature. |
| Fork from any event with the workspace restored | Replay and fork tools exist (Chronicle, reeltime, agent-replay, cagent cassettes) but do not restore sandbox state | Replay itself is not new. Restoring files at the fork point, in a multi-tenant server, is the part not found. |
| Tenant-fair scheduling of a local server's slots with session affinity | Fleet routers with prefix affinity (llm-d, DLPM research); proxycache saves llama.cpp slots to disk for one backend | New only as an integrated, tenant-aware part of a harness. llama.cpp's own RAM and disk prompt caches do the restoring. |
| Append-only log with a stateless worker, self-hosted | Hosted only (Managed Agents) | Standard design, open implementation. |
| Recovery of text-form tool calls and schema repair | Scattered downstream patches | Better defaults, not a new idea. |

## Sources

Every link above was collected on 25 December 2026. Items marked *(unverified)* rest on one
secondary source.
