#!/usr/bin/env python3
"""Run the experiment, or report on finished runs.

  bash start.sh          sign in, check, and run one new seed
  python3 run.py --label demo --team scripted:follower,scripted:greedy,scripted:follower,scripted:greedy
  python3 run.py --report
"""
import argparse
import itertools
import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from agents import AgentError, make_agent
from checker import check
from cli_agents import TOOLS, sign_in, signed_in, version
from world import CONDITIONS, DESIGN, World

TEAM = "claude-cli:claude-sonnet-5-6,codex-cli:gpt-6.2-sol,grok-cli:grok-4.7"
SHOW = ["verified_once", "recovered", "duplicated", "dropped", "sent_but_wrong", "urgent_on_time",
        "rounds_to_recover",
        "repeat_fetches", "rate_limited", "invalid_actions", "rounds_used"]
SHARES = set(SHOW[:6])


def tokens_used(agents):
    return sum(getattr(a, "tokens", 0) for a in agents)


def play(root, seed, condition, specs, offline_at, token_room):
    """One run. The team is rotated by seed so no model always sits in the seat that goes silent."""
    k = seed % len(specs)
    specs = specs[k:] + specs[:k]
    names = ["A%d" % (i + 1) for i in range(len(specs))]
    brains = dict(zip(names, [make_agent(s) for s in specs]))
    offline = (names[1], offline_at) if offline_at and len(names) > 1 else None
    world = World(root, seed, condition, names, offline)
    meta = {"design": DESIGN, "seed": seed, "condition": condition, "seats": dict(zip(names, specs)),
            "offline": offline, "config": world.cfg,
            "versions": {p: version(p) for p in {s.split(":")[0] for s in specs} & set(TOOLS)}, "status": "incomplete"}
    meta_path = Path(root) / "meta.json"
    meta_path.write_text(json.dumps(meta, indent=1))
    try:
        with ThreadPoolExecutor(len(names)) as pool:
            while not world.finished():
                if tokens_used(brains.values()) > token_room:
                    raise AgentError("token limit reached")
                world.begin_round()
                seen = {a: world.observe(a) for a in world.active()}
                jobs = {a: pool.submit(brains[a], obs) for a, obs in seen.items()}
                world.apply_round({a: j.result() for a, j in jobs.items()})
        meta["status"] = "complete"
    except AgentError as e:
        meta["error"] = str(e)
    meta["tokens"] = tokens_used(brains.values())
    meta["usage"] = {}
    for spec, brain in zip(specs, brains.values()):
        row = meta["usage"].setdefault(spec, {"in": 0, "out": 0})
        row["in"] += getattr(brain, "tokens_in", 0)
        row["out"] += getattr(brain, "tokens_out", 0)
    if meta["status"] == "complete":
        meta["result"] = check(root)
    meta_path.write_text(json.dumps(meta, indent=1))
    return meta


def interval(values, rng):
    """95% bootstrap interval for the mean."""
    means = sorted(sum(rng.choices(values, k=len(values))) / len(values) for _ in range(2000))
    return means[49], means[1949]


def login(specs):
    """Sign each command-line tool in to its sandbox, skipping any already done."""
    good = True
    for provider in sorted({s.split(":")[0] for s in specs} & set(TOOLS)):
        try:
            if signed_in(provider):
                print("ok    %s is signed in" % provider)
                continue
            print("\nSigning in to %s. Your browser will open." % provider)
            if not sign_in(provider):
                good = False
                print("FAIL  %s sign-in did not finish" % provider)
        except FileNotFoundError:
            good = False
            print("FAIL  %s is not installed, or not on your PATH" % provider.split("-")[0])
    return good


def preflight(specs):
    """One tiny call per model, so a wrong name or key shows up before the run."""
    good = True
    for spec in sorted(set(specs)):
        try:
            agent = make_agent(spec)
            if hasattr(agent, "ask"):
                agent.ask("You are a connection test.", 'Reply with {"action":"wait"}')
            print("ok    %s" % spec)
        except (AgentError, KeyError, TypeError, IndexError) as e:
            good = False
            print("FAIL  %s: %s" % (spec, e))
    return good


def report(out):
    groups, thrown_out, usage = {}, 0, {}
    for path in sorted(Path(out).glob("*/*/meta.json")):
        meta = json.loads(path.read_text())
        for spec, u in meta.get("usage", {}).items():
            row = usage.setdefault(spec, [0, 0])
            row[0] += u["in"]
            row[1] += u["out"]
        if meta["status"] != "complete":
            thrown_out += 1
            continue
        key = (path.parent.parent.name, meta["condition"])
        groups.setdefault(key, []).append(meta["result"]["metrics"])
    rng = random.Random(0)
    lines = []
    for label in sorted({k[0] for k in groups}):
        conds = [c for c in CONDITIONS if (label, c) in groups]
        lines += ["", "## %s" % label, "",
                  "| measure | " + " | ".join("%s (n=%d)" % (c, len(groups[label, c])) for c in conds) + " |",
                  "|---" * (len(conds) + 1) + "|"]
        for m in SHOW:
            cells = []
            for c in conds:
                vals = [r[m] for r in groups[label, c] if r[m] is not None]
                if not vals:
                    cells.append("n/a")
                    continue
                mean, (lo, hi) = sum(vals) / len(vals), interval(vals, rng)
                f = (lambda x: "%.0f%%" % (100 * x)) if m in SHARES else (lambda x: "%.1f" % x)
                cell = "%s [%s, %s]" % (f(mean), f(lo), f(hi))
                if len(vals) < len(groups[label, c]):
                    cell += " from %d" % len(vals)
                cells.append(cell)
            lines.append("| %s | %s |" % (m, " | ".join(cells)))
    lines += ["", "Brackets are 95%% bootstrap intervals. Runs thrown out as incomplete: %d." % thrown_out]
    for spec, (i, o) in sorted(usage.items()):
        if i or o:
            lines.append("Tokens, %s: %d in, %d out." % (spec, i, o))
    return "\n".join(lines).strip()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--team", default=TEAM, help="comma-separated agent specs, see agents.py")
    p.add_argument("--label", help="name for this team, default mixed")
    p.add_argument("--login", action="store_true", help="sign the command-line tools in, then stop")
    p.add_argument("--condition", choices=CONDITIONS + ("all",), default="all")
    p.add_argument("--seeds", type=int, default=1)
    p.add_argument("--first-seed", type=int, default=2, help="seeds 0 and 1 were pilots")
    p.add_argument("--offline-at", type=int, default=6, help="earliest round seat A2 can go silent, 0 for never")
    p.add_argument("--max-tokens", type=int, default=3000000, help="stop after about this many tokens")
    p.add_argument("--out", default="results-v3")
    p.add_argument("--check", action="store_true", help="make one small call per model, then stop")
    p.add_argument("--compare", nargs="?", const="all", metavar="NAME",
                   help="also run single-model teams: all of them, or one such as claude")
    p.add_argument("--report", action="store_true")
    a = p.parse_args()
    if a.login:
        sys.exit(0 if login(a.team.split(",")) else 1)
    if a.check:
        sys.exit(0 if preflight(a.team.split(",")) else 1)
    if not a.report:
        if not a.label:
            if a.team != TEAM:
                p.error("--label is required with your own --team")
            a.label = "mixed"
        if "/" in a.label or a.label.startswith("."):
            p.error("--label must be a plain name")
        specs = a.team.split(",")
        try:
            for s in specs:
                make_agent(s)
        except AgentError as e:
            sys.exit("Cannot start: %s" % e)
        conds = CONDITIONS if a.condition == "all" else (a.condition,)
        teams = [(a.label, specs)]
        if a.compare:
            for s in dict.fromkeys(specs):
                short = s.split(":")[0].replace("-cli", "")
                if sum(x.startswith(s.split(":")[0] + ":") for x in set(specs)) > 1:
                    short = "".join(c if c.isalnum() or c in ".-" else "-" for c in s)
                name = short
                if a.compare not in ("all", name):
                    continue
                teams.append(("solo-" + name, [s] * len(specs)))
        if a.compare and len(teams) == 1:
            p.error("no model called %s in this team" % a.compare)
        used = 0
        for seed, (label, team), cond in itertools.product(
                range(a.first_seed, a.first_seed + a.seeds), teams, conds):
            root = Path(a.out) / label / ("%s-seed%d" % (cond, seed))
            if root.exists() and json.loads((root / "meta.json").read_text())["status"] != "complete":
                n = 1
                while root.with_name("%s.stopped%d" % (root.name, n)).exists():
                    n += 1
                root.rename(root.with_name("%s.stopped%d" % (root.name, n)))
            if root.exists():
                print("skip, already there: %s" % root)
                continue
            meta = play(root, seed, cond, team, a.offline_at, a.max_tokens - used)
            used += meta["tokens"]
            print("%s %-8s seed %d: %s, %d tokens %s" % (
                label, cond, seed, meta["status"], meta["tokens"], meta.get("error", "")))
            if meta["status"] != "complete":
                sys.exit("Stopped. Run the same command again to pick up from here.")
        print()
    print(report(a.out))


if __name__ == "__main__":
    main()
