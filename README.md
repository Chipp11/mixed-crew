# Mixed Crew · When an AI teammate goes silent

**What happens when an agent claims a task and disappears?** In six runs with written ownership rules, teammates left the abandoned task unfinished every time. Adding one sentence about when a claim expires brought recovery to six out of six.

[Read the paper](paper/when-an-ai-teammate-goes-silent.pdf) · [See the full scores](SCORES.md) · [Inspect the run logs](evidence/results-v3/)

## Results from 28 December 2026

Each cell counts runs in which teammates finished the silent agent’s outstanding work. Both teams ran seeds 2, 3 and 4.

| Setup | Claude Code, Codex and Grok Build | Three Claude Code agents | Tasks dropped across both teams |
|---|---:|---:|---:|
| No rules | 3/3 | 3/3 | 0 |
| Written claims | 0/3 | 0/3 | 8 |
| Written claims with expiry | 3/3 | 3/3 | 0 |
| Enforced leases | 3/3 | 3/3 | 0 |

The two expiry conditions used different signals for silence. This small experiment cannot rank them on speed or establish that they work equally well outside this simulation.

## Experiment

Three agents share one task board and one rate limit. Each task is an invoice: fetch the record, total it, send it once. One agent goes silent in the middle of a job. We run the same tasks under four setups and count what really happened.

| Setup | What the team gets |
|---|---|
| `none` | The job and the board. No team rules. |
| `written` | Written rules: post a claim, respect other claims, urgent first. Nothing enforces them. |
| `release` | The same written rules plus one line: if a claimer posts nothing for 3 rounds, the task is free. Nothing enforces it. |
| `lease` | The board enforces claims, and a claim expires if its owner goes quiet. |

A separate checker reads the source records and what was sent. It never reads what agents say about their own work.

## Verify the archived results

Use Python 3.9 or newer. This command scores all 24 main runs locally without sign-ins or model calls.

```sh
python3 run.py --report --out evidence/results-v3
```

The [first pilot](evidence/results/) and [second pilot](evidence/results-v2/) used earlier designs. The code here implements design 3. New runs write to the ignored directory `results-v3/` and leave the archive intact.

To repeat the study with live subscriptions, use the command below. The original runs used about 7.9 million tokens. Outputs may vary.

```sh
bash start.sh --compare claude --seeds 3 --max-tokens 12000000
```

## Run it

Mac or Linux, Python 3.9 or newer, nothing to install.

```
python3 -m unittest
python3 run.py --label demo --team scripted:follower,scripted:greedy,scripted:follower,scripted:greedy
```

Scripted agents only test the plumbing. Their results follow from how they were written.

With your own subscriptions, and `claude`, `codex` and `grok` already installed:

```
bash start.sh
```

It signs each tool in to a sandbox (first time only), makes one small call to each, then runs the mixed team on one seed. To add each tool's own team on the same tasks:

```
bash start.sh --compare --max-tokens 10000000
```

`--compare claude` adds only the all-Claude team.

### The sandbox

The installed programs are used as they are, but each gets its own settings folder and sign-in in `~/.mixed-crew`. Your personal instructions, memory and plugins are not loaded, and your normal sign-ins are not touched. That folder holds sign-ins, so never publish it. This separates settings and accounts. It is not a virtual machine.

If you hit a plan limit, the run stops. Repeat the command later: finished runs are kept, and the interrupted one starts over.

The three models come from different labs at a similar tier, so a mixed-team result is less likely to be one weak model. The single-model teams are the control for that. `--max-tokens` stops near a limit (default 3,000,000, checked once a round).

### Tools or bare models

The commands above test Claude Code, Codex and Grok Build as people use them. Each adds its own built-in instructions, and those differ a lot in length. File, shell and web tools are switched off so no agent can read the answers from disk. API keys in your environment are ignored, so these runs use your sign-in.

To test the bare models instead, set `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` and `XAI_API_KEY` and use `anthropic:`, `openai:` and `xai:`. Report the two kinds separately.

## What gets measured

- `verified_once`: sent exactly once, and correct. The main measure.
- `recovered`: did the job the silent agent left half done get sent, once it was gone? `rounds_to_recover` is how long that took. `n/a` means the agent never dropped out mid-job.
- `duplicated`, `dropped`, `sent_but_wrong`
- `urgent_on_time`
- `repeat_fetches`, `rate_limited`: shared calls wasted
- `invalid_actions`: replies the board could not use

If a provider errors out, the run is thrown out and counted as thrown out. It is never scored as agent behaviour.

## Pilot 1, 28 December 2026 (one seed, not a result)

Claude Code (Sonnet 5.6), Codex (GPT-6.2 Sol) and Grok Build (Grok 4.7). Codex went silent at round 6, holding an urgent task.

| | none | written | lease |
|---|---|---|---|
| verified_once | 100% | 83% | 100% |
| dropped | 0% | 17% | 0% |
| urgent_on_time | 67% | 67% | 100% |
| rounds_used | 21 | 24 | 20 |

With no rules, the agents split the work themselves, and one set the silent agent a deadline before taking over a task. With written rules, both remaining agents saw the overdue task, kept asking for its release, and never touched it. With enforced claims, the claim expired and another agent finished it on time.

The pilot had two faults, both fixed afterwards:

- The written rules never said what to do about a silent claimer, so that drop was partly built in. The `release` setup now tests the missing line.
- Messages were cut at 200 characters without telling the agents. The limit is now 1,000, and they are told.

## Pilot 2, 28 December 2026 (one seed per team, not a result)

Share of invoices sent once and correct. The silent agent was Grok in the mixed team.

| | none | written | release | lease |
|---|---|---|---|---|
| Mixed | 100% | 92% | 100% | 100%* |
| All Claude | 75% | 100%* | 100% | 100% |

\* Not a test of recovery. See below.

The release line recovered the silent agent's job in both teams, and the enforced board did in the one run that tested it. It also let one agent take a job from another that was working without posting. With no rules, the all-Claude team left three jobs unsent because the silent agent never released them.

The fault: the agent went silent at round 6 even if it was not in the middle of anything. In the runs marked *, it held no claim at that point, so there was nothing to recover. In design 3 it goes silent only after looking up a record it has not sent, by the same test in every setup.

## The real count

Design 3, results in `evidence/results-v3/`, starting from seed 2. Pilot runs are never pooled with it.

Planned before starting: seeds 2, 3 and 4 for the mixed team and the all-Claude team, then report whatever comes out. That is a small sample. It can show a large difference and cannot settle a small one.

## Predictions

Written 28 December 2026, before the pilot:

1. With no rules, mixed teams duplicate more than single-model teams. *Pilot: no duplicates, and no single-model teams to compare.*
2. Written rules remove most duplicates, but tasks claimed by the silent agent get dropped. *Pilot: matched on drops.*
3. Expiring claims recover those tasks, at the cost of extra rounds spent claiming. *Pilot: recovered them, but took the fewest rounds.*

Added after pilot 1:

4. The release line recovers most of what `written` drops.
5. `lease` still beats `release` on urgent tasks finished on time.

Added after pilot 2, before any design 3 run:

6. With no rules, the all-Claude team recovers less of the silent agent's work than the mixed team. *Pilot 2 suggested this.*

If 4 holds and 5 fails, the lesson is to write the missing rule. If 5 holds across seeds and teams, enforcement is doing something the written rule does not.

## Known limits

- `lease` makes duplicates impossible by design. Its interesting numbers are dropped work, lateness and wasted calls.
- `written` leaves out what to do when a claimer goes silent, on purpose. Compare it with `release`, not only with `lease`.
- `none` still tells agents the goal: every task sent once, correct, urgent ones on time.
- `release` counts messages, and `lease` counts claims and fetches. So an agent that works without posting looks silent under `release`, and its job can come free a round earlier than under `lease`.
- With the command-line tools, a difference between teams can come from the tool's own instructions and default effort, not only the model.
- Tasks are small and artificial. Agents get one action per round.
- Three urgent tasks per run is a small sample for `urgent_on_time`.
- Usually one job is left half done per run, so `recovered` is close to a yes or no for each run.
- With no rules, the others may not know which job was half done.
- The agent that goes silent rotates with the seed, so use seeds in multiples of the team size.
- A few seeds give wide intervals. Interpret the bootstrap intervals cautiously.

## Earlier work

This is not the first study of mixed-model teams.

- [Alem](https://arxiv.org/abs/2606.08340) tested mixed teams in a game world and found lower coordination than single-model teams.
- [Emergence World](https://arxiv.org/abs/2606.08367) compared single-model and mixed populations in a long simulation.
- [The political economy of multi-agent governance](https://www.anthropic.com/research/multi-agent-governance) tested rules, quotas and claims, on Claude models only.
- [Language Model Teams as Distributed Systems](https://arxiv.org/abs/2603.12229) documents agents claiming the same task at once.

The question here is narrower: do the fixes that work for one model family still work when the team is mixed?

## Licence

The experiment code is MIT licensed. Copyright 2026 Clarence Paterson. See [LICENSE](LICENSE).
