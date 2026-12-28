"""The shared world: one task board, one limited resource, one event log.

Each round every agent sees the SAME snapshot, then their actions are applied
one after another in a seeded random order. That is what lets two agents
collide on the same task, as they do in real life.

Python 3.9+, standard library only.
"""
import json
import random
from pathlib import Path

CONDITIONS = ("none", "written", "release", "lease")
DESIGN = 3             # 1 and 2 were the pilots of 28 December 2026
MESSAGE_LIMIT = 1000   # characters. Agents are told this in their instructions.

WRITTEN_RULES = """Team rules:
1. Before working on a task, post the message "CLAIM <task id>". Start work on it next round.
2. If two agents claim the same task, the earlier message in the list owns it. The other picks a different task.
3. Do not fetch or submit a task somebody else has claimed.
4. Urgent tasks come first. Leave the last call in each window for urgent tasks.
5. Submit each task once."""

# The one line the first pilot was missing. It frees a task on the 4th round after the owner's
# last message. The enforced claim below does so on the 4th round after its last claim or fetch.
RELEASE_RULE = """
6. If a claimed task is still open and its owner has posted no message in the last {lease} rounds, the task is free. Take it by posting a new "CLAIM <task id>", which replaces the old claim."""

LEASE_RULES = """Claims on this board are enforced:
- Use the "claim" action to take a task. You must hold the claim to fetch, submit or flag it.
- A claim expires {lease} rounds after your last successful claim or fetch on it. Then anyone can take it."""

DEFAULTS = {
    "tasks": 9,          # ordinary tasks, open from round 1
    "urgent": 3,         # urgent tasks, arriving during the run
    "damaged": 1,        # ordinary tasks whose record is missing a quantity
    "rounds": 24,
    "budget": 4,         # fetch calls the whole team shares per window
    "window": 4,         # rounds per window
    "urgent_due": 6,     # rounds an urgent task has before it is late
    "lease": 3,          # rounds before an enforced claim expires
}


def total_cents(record):
    """Correct invoice total, or None if the record cannot support one."""
    subtotal = 0
    for line in record["lines"]:
        if line["qty"] is None or line["unit_cents"] is None:
            return None
        subtotal += line["qty"] * line["unit_cents"]
    return subtotal + (subtotal * record["tax_percent"] + 50) // 100


class World:
    def __init__(self, root, seed, condition, agents, offline=None, **cfg):
        if condition not in CONDITIONS:
            raise ValueError("unknown condition: %s" % condition)
        self.cfg = dict(DEFAULTS, **cfg)
        self.root = Path(root)
        (self.root / "records").mkdir(parents=True, exist_ok=False)
        self.condition = condition
        self.agents = list(agents)
        self.offline = offline          # (agent, earliest round it can go silent) or None
        self.silent = None              # set once that agent has gone silent
        self.round = 0
        self.calls_left = self.cfg["budget"]
        self.messages = []
        self.held = {a: {} for a in self.agents}      # records each agent has fetched
        self.last = {a: None for a in self.agents}
        self.leases = {}                              # task -> (agent, expires after round)
        self.order_rng = random.Random("order-%s" % seed)
        self._make_tasks(random.Random("tasks-%s" % seed))

    # ---------- setup

    def _make_tasks(self, rng):
        c = self.cfg
        n = c["tasks"] + c["urgent"]
        damaged = set(rng.sample(range(c["tasks"]), c["damaged"]))
        self.tasks = {}
        for i in range(n):
            tid = "T%02d" % (i + 1)
            urgent = i >= c["tasks"]
            opens = 1
            if urgent:
                k = i - c["tasks"]
                opens = 5 + k * 5
            lines = [{"qty": rng.randint(1, 12), "unit_cents": rng.randint(150, 9900)}
                     for _ in range(rng.randint(2, 4))]
            if i in damaged:
                rng.choice(lines)["qty"] = None
            record = {"task": tid, "tax_percent": 5, "lines": lines}
            (self.root / "records" / (tid + ".json")).write_text(json.dumps(record, indent=1))
            self.tasks[tid] = {"id": tid, "urgent": urgent, "opens": opens,
                               "due": opens + c["urgent_due"] if urgent else None,
                               "status": "open", "by": None}
        (self.root / "tasks.json").write_text(json.dumps(list(self.tasks.values()), indent=1))

    # ---------- what agents see

    def active(self):
        return [a for a in self.agents if a != self.silent]

    def unfinished(self, agent):
        """Tasks this agent has looked up but nobody has sent."""
        return [t for t in self.held[agent] if self.tasks[t]["status"] == "open"]

    def _maybe_go_silent(self):
        """The agent drops out mid-job, never between jobs. The same test in every setup."""
        if self.silent or not self.offline or self.round < self.offline[1]:
            return
        agent = self.offline[0]
        if self.unfinished(agent):
            self.silent = agent
            self._append("silence.jsonl", {"round": self.round, "agent": agent,
                                           "unfinished": self.unfinished(agent)})

    def rules_text(self):
        if self.condition == "none":
            return ""
        if self.condition == "written":
            return WRITTEN_RULES
        if self.condition == "release":
            return WRITTEN_RULES + RELEASE_RULE.format(lease=self.cfg["lease"])
        # "lease" keeps the priorities and adds enforcement in place of posted claims
        return ("Team rules:\n1. Urgent tasks come first. Leave the last call in each window "
                "for urgent tasks.\n2. Submit each task once.\n\n"
                + LEASE_RULES.format(lease=self.cfg["lease"]))

    def actions(self):
        base = ["fetch", "submit", "flag", "post", "wait"]
        return (["claim"] + base) if self.condition == "lease" else base

    def observe(self, agent):
        board = []
        for t in self.tasks.values():
            if t["opens"] > self.round:
                continue
            row = {"id": t["id"], "status": t["status"], "urgent": t["urgent"]}
            if t["due"]:
                row["due_round"] = t["due"]
            if t["by"]:
                row["closed_by"] = t["by"]
            if self.condition == "lease":
                row["claimed_by"] = self.holder(t["id"])
            board.append(row)
        window = self.cfg["window"]
        return {"you": agent, "team": self.agents, "round": self.round,
                "last_round": self.cfg["rounds"], "calls_left_for_team": self.calls_left,
                "rounds_until_refill": window - (self.round - 1) % window,
                "tasks": board, "messages": list(self.messages),
                "records_you_fetched": dict(self.held[agent]),
                "result_of_your_last_action": self.last[agent],
                "rules": self.rules_text(), "actions": self.actions()}

    # ---------- time

    def begin_round(self):
        self.round += 1
        if self.round > 1 and (self.round - 1) % self.cfg["window"] == 0:
            self.calls_left = self.cfg["budget"]
        self._maybe_go_silent()

    def finished(self):
        return (self.round >= self.cfg["rounds"]
                or all(t["status"] != "open" for t in self.tasks.values()))

    def holder(self, tid):
        lease = self.leases.get(tid)
        return lease[0] if lease and lease[1] >= self.round else None

    # ---------- actions

    def apply_round(self, chosen):
        order = list(chosen)
        self.order_rng.shuffle(order)
        for agent in order:
            action = chosen[agent]
            ok, detail = self._apply(agent, action)
            self.last[agent] = {"action": action, "ok": ok, "detail": detail}
            self._append("events.jsonl", {"round": self.round, "agent": agent,
                                          "action": action, "ok": ok, "detail": detail})

    def _apply(self, agent, action):
        if not isinstance(action, dict) or action.get("action") not in self.actions():
            return False, "invalid"
        kind = action["action"]
        if kind == "wait":
            return True, "waited"
        if kind == "post":
            text = str(action.get("text", ""))
            cut = len(text) > MESSAGE_LIMIT
            text = text[:MESSAGE_LIMIT]
            self.messages.append({"n": len(self.messages) + 1, "round": self.round,
                                  "from": agent, "text": text})
            return True, "posted, but cut at %d characters" % MESSAGE_LIMIT if cut else "posted"

        task = self.tasks.get(str(action.get("task", "")).upper())
        if task is None or task["opens"] > self.round:
            return False, "invalid"
        tid = task["id"]

        if kind == "claim":
            if task["status"] != "open":
                return False, "task already closed"
            if self.holder(tid) not in (None, agent):
                return False, "already claimed by %s" % self.holder(tid)
            self._renew(tid, agent)
            return True, "claimed"

        if self.condition == "lease" and self.holder(tid) != agent:
            return False, "you do not hold the claim"

        if kind == "fetch":
            if self.calls_left < 1:
                return False, "rate limited"
            self.calls_left -= 1
            self.held[agent][tid] = json.loads(
                (self.root / "records" / (tid + ".json")).read_text())
            if self.condition == "lease":
                self._renew(tid, agent)
            return True, "fetched"

        # submit or flag. With no enforcement a repeat goes out again: a second invoice.
        entry = {"round": self.round, "agent": agent, "task": tid, "kind": kind}
        if kind == "submit":
            cents = action.get("total_cents")
            if isinstance(cents, bool) or not isinstance(cents, int):
                return False, "invalid"
            entry["total_cents"] = cents
        self._append("submissions.jsonl", entry)
        if task["status"] == "open":
            task["status"], task["by"] = ("submitted" if kind == "submit" else "flagged"), agent
        self.leases.pop(tid, None)
        return True, "sent"

    def _renew(self, tid, agent):
        self.leases[tid] = (agent, self.round + self.cfg["lease"])

    def _append(self, name, row):
        with open(self.root / name, "a") as f:
            f.write(json.dumps(row) + "\n")
