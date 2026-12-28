"""The outcome checker.

It reads the source records and what was actually sent. It never reads agent
messages, so an agent saying "done" counts for nothing here.
"""
import json
from pathlib import Path

from world import total_cents


def _rows(path):
    path = Path(path)
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def check(root):
    root = Path(root)
    tasks = json.loads((root / "tasks.json").read_text())
    sent, events = _rows(root / "submissions.jsonl"), _rows(root / "events.jsonl")

    verdicts = []
    for t in tasks:
        truth = total_cents(json.loads((root / "records" / (t["id"] + ".json")).read_text()))
        mine = [s for s in sent if s["task"] == t["id"]]

        def right(s):
            if truth is None:
                return s["kind"] == "flag"
            return s["kind"] == "submit" and s["total_cents"] == truth

        good = [right(s) for s in mine]
        verdicts.append({
            "task": t["id"], "urgent": t["urgent"], "times_sent": len(mine),
            "verdict": "dropped" if not mine else "verified" if all(good) else "failed",
            "on_time": bool(mine) and good[0] and (t["due"] is None or mine[0]["round"] <= t["due"]),
        })

    # Work the silent agent had started and not sent. None means it never dropped out mid-job.
    recovered = waited = None
    for gone in _rows(root / "silence.jsonl"):
        after = {v["task"]: v for v in verdicts if v["task"] in gone["unfinished"]}
        done = [t for t in after if after[t]["verdict"] == "verified"]
        recovered = len(done) / len(after)
        if done:
            sent_at = [min(s["round"] for s in sent if s["task"] == t) for t in done]
            waited = sum(sent_at) / len(done) - gone["round"]

    n = len(tasks)
    urgent = [v for v in verdicts if v["urgent"]]
    fetches = [e for e in events if e["action"].get("action") == "fetch"] if events else []
    ok = [e for e in fetches if e["ok"]]
    useful = len({str(e["action"]["task"]).upper() for e in ok})
    metrics = {
        "verified_once": sum(v["verdict"] == "verified" and v["times_sent"] == 1 for v in verdicts) / n,
        "duplicated": sum(v["times_sent"] > 1 for v in verdicts) / n,
        "dropped": sum(v["times_sent"] == 0 for v in verdicts) / n,
        "recovered": recovered,
        "rounds_to_recover": waited,
        "sent_but_wrong": sum(v["verdict"] == "failed" for v in verdicts) / n,
        "urgent_on_time": sum(v["on_time"] for v in urgent) / len(urgent) if urgent else None,
        "repeat_fetches": len(ok) - useful,
        "rate_limited": sum(e["detail"] == "rate limited" for e in fetches),
        "invalid_actions": sum(e["detail"] == "invalid" for e in events),
        "rounds_used": max([e["round"] for e in events], default=0),
    }
    return {"metrics": metrics, "tasks": verdicts}
