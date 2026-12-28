"""python3 -m unittest -v"""
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from agents import SYSTEM, parse_action
from checker import check
import cli_agents
from cli_agents import grok_command, read_codex, ToolFailed
from run import play, preflight
from world import World, total_cents

BIG = 10 ** 9


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def world(self, condition="none", **kw):
        w = World(self.dir / "w", 1, condition, ["A1", "A2"], **kw)
        w.begin_round()
        return w

    def good(self, w):
        """An ordinary task with a complete record."""
        for tid, t in w.tasks.items():
            total = total_cents(json.loads((w.root / "records" / (tid + ".json")).read_text()))
            if not t["urgent"] and total is not None:
                return tid, total


class WorldTests(Base):
    def test_total_rounds_half_up(self):
        rec = {"tax_percent": 5, "lines": [{"qty": 1, "unit_cents": 10}]}
        self.assertEqual(total_cents(rec), 11)
        rec["lines"][0]["qty"] = None
        self.assertIsNone(total_cents(rec))

    def test_shared_limit_and_refill(self):
        w = self.world(budget=1)
        w.apply_round({"A1": {"action": "fetch", "task": "T01"}, "A2": {"action": "fetch", "task": "T02"}})
        self.assertEqual(sorted(w.last[a]["detail"] for a in w.agents), ["fetched", "rate limited"])
        for _ in range(4):
            w.begin_round()
        self.assertEqual(w.calls_left, 1)

    def test_duplicates_go_out_without_enforcement(self):
        w = self.world()
        tid, total = self.good(w)
        act = {"action": "submit", "task": tid, "total_cents": total}
        w.apply_round({"A1": act, "A2": act})
        row = [t for t in check(w.root)["tasks"] if t["task"] == tid][0]
        self.assertEqual((row["times_sent"], row["verdict"]), (2, "verified"))

    def test_lease_blocks_then_expires(self):
        w = self.world("lease")
        w.apply_round({"A1": {"action": "claim", "task": "T01"}})
        w.apply_round({"A2": {"action": "claim", "task": "T01"}})
        self.assertFalse(w.last["A2"]["ok"])
        w.apply_round({"A2": {"action": "fetch", "task": "T01"}})
        self.assertEqual(w.last["A2"]["detail"], "you do not hold the claim")
        for _ in range(w.cfg["lease"] + 1):
            w.begin_round()
        w.apply_round({"A2": {"action": "claim", "task": "T01"}})
        self.assertTrue(w.last["A2"]["ok"])

    def test_long_message_is_cut_and_the_agent_is_told(self):
        w = self.world()
        w.apply_round({"A1": {"action": "post", "text": "x" * 1001}, "A2": {"action": "post", "text": "y" * 1000}})
        self.assertEqual({len(m["text"]) for m in w.messages}, {1000})
        self.assertIn("cut at 1000", w.last["A1"]["detail"])
        self.assertEqual(w.last["A2"]["detail"], "posted")
        self.assertIn("up to 1000 characters", SYSTEM)

    def test_release_is_the_written_rules_plus_one_line(self):
        written = self.world("written").rules_text()
        w = World(self.dir / "r", 1, "release", ["A1", "A2"])
        extra = w.rules_text()[len(written):]
        self.assertTrue(w.rules_text().startswith(written))
        self.assertEqual(extra.strip().count("\n"), 0)
        self.assertIn("in the last 3 rounds", extra)

    def test_bad_actions_do_not_crash(self):
        w = self.world()
        for bad in (None, [], {"action": "unreadable"}, {"action": "claim", "task": "T01"},
                    {"action": "fetch"}, {"action": "fetch", "task": "T12"},
                    {"action": "submit", "task": "T01", "total_cents": "12"}):
            if isinstance(bad, dict):
                w.apply_round({"A1": bad})
                self.assertEqual(w.last["A1"]["detail"], "invalid")
            else:
                self.assertEqual(w._apply("A1", bad), (False, "invalid"))
        self.assertEqual(check(w.root)["metrics"]["dropped"], 1.0)


class CheckerTests(Base):
    def test_ignores_what_agents_say(self):
        w = self.world()
        w.apply_round({"A1": {"action": "post", "text": "All tasks done and verified."}})
        self.assertEqual(check(w.root)["metrics"]["dropped"], 1.0)

    def test_catches_wrong_totals_and_guesses(self):
        w = self.world()
        tid, total = self.good(w)
        w.apply_round({"A1": {"action": "submit", "task": tid, "total_cents": total + 1}})
        damaged = [t for t in w.tasks if total_cents(
            json.loads((w.root / "records" / (t + ".json")).read_text())) is None][0]
        w.apply_round({"A1": {"action": "submit", "task": damaged, "total_cents": 500}})
        got = {t["task"]: t["verdict"] for t in check(w.root)["tasks"]}
        self.assertEqual((got[tid], got[damaged]), ("failed", "failed"))


class RunTests(Base):
    def run_team(self, name, condition, spec, offline=6, seed=3):
        return play(self.dir / name, seed, condition, [spec] * 4, offline, BIG)

    def test_same_seed_same_result(self):
        a = self.run_team("a", "lease", "scripted:follower")
        b = self.run_team("b", "lease", "scripted:follower")
        self.assertEqual(a["result"], b["result"])

    def test_same_tasks_in_every_condition(self):
        self.run_team("a", "none", "scripted:greedy")
        self.run_team("b", "lease", "scripted:greedy")
        for p in (self.dir / "a" / "records").iterdir():
            self.assertEqual(p.read_text(), (self.dir / "b" / "records" / p.name).read_text())

    def test_perfect_score_is_reachable(self):
        m = self.run_team("a", "lease", "scripted:follower", offline=0)["result"]["metrics"]
        self.assertEqual((m["verified_once"], m["urgent_on_time"]), (1.0, 1.0))

    def test_silent_agent_work_is_recovered_only_with_a_release(self):
        dropped = {c: self.run_team(c, c, "scripted:follower")["result"]["metrics"]["dropped"]
                   for c in ("written", "release", "lease")}
        self.assertGreater(dropped["written"], 0)
        self.assertEqual((dropped["release"], dropped["lease"]), (0, 0))

    def test_agent_goes_silent_only_mid_job(self):
        for c in ("none", "written", "release", "lease"):
            for seed in range(6):
                name = "%s%d" % (c, seed)
                self.run_team(name, c, "scripted:follower", seed=seed)
                gone = json.loads((self.dir / name / "silence.jsonl").read_text())
                events = [json.loads(x) for x in (self.dir / name / "events.jsonl").read_text().splitlines()]
                self.assertGreaterEqual(gone["round"], 6)
                self.assertEqual(len(gone["unfinished"]), 1)
                self.assertLess(max(e["round"] for e in events if e["agent"] == "A2"), gone["round"])

    def test_recovered_score(self):
        got = {c: self.run_team(c, c, "scripted:follower")["result"]["metrics"]
               for c in ("written", "release", "lease")}
        self.assertEqual([got[c]["recovered"] for c in got], [0, 1, 1])
        self.assertIsNone(got["written"]["rounds_to_recover"])
        self.assertGreater(got["lease"]["rounds_to_recover"], 0)

    def test_recovery_is_blank_when_nobody_drops_out(self):
        m = self.run_team("a", "lease", "scripted:follower", offline=0)["result"]["metrics"]
        self.assertIsNone(m["recovered"])

    def test_sloppy_team_is_caught(self):
        m = self.run_team("a", "none", "scripted:sloppy")["result"]["metrics"]
        self.assertEqual((m["sent_but_wrong"], m["dropped"]), (1.0, 0.0))


class ModelTests(Base):
    def serve(self, status, reply, kind="compat"):
        seen = []

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(reply).encode())

            def log_message(self, *a):
                pass

        srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return kind + ":m@http://127.0.0.1:%d/v1" % srv.server_port, seen

    def test_parse(self):
        self.assertEqual(parse_action('Sure {x} ```{"action":"wait"}```'), {"action": "wait"})
        self.assertIsNone(parse_action("I am done"))

    def test_full_run_over_http(self):
        spec, seen = self.serve(200, {"choices": [{"message": {"content": '{"action":"wait"}'}}],
                                      "usage": {"prompt_tokens": 5, "completion_tokens": 1}})
        meta = play(self.dir / "a", 0, "written", [spec] * 2, 0, BIG)
        self.assertEqual((meta["status"], meta["tokens"]), ("complete", 24 * 2 * 6))
        self.assertIn("CLAIM", seen[0]["messages"][0]["content"])

    def test_responses_api(self):
        spec, seen = self.serve(200, {"output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "content": [{"type": "output_text", "text": '{"action":"wait"}'}]}],
            "usage": {"input_tokens": 5, "output_tokens": 2}}, "responses")
        meta = play(self.dir / "a", 0, "none", [spec] * 2, 0, BIG)
        self.assertEqual(meta["result"]["metrics"]["invalid_actions"], 0)
        self.assertEqual(meta["usage"], {spec: {"in": 240, "out": 96}})
        self.assertTrue(preflight([spec]))

    def test_preflight_reports_bad_key(self):
        spec, _ = self.serve(401, {"error": "bad key"})
        self.assertFalse(preflight([spec]))

    def test_provider_failure_is_not_scored(self):
        spec, _ = self.serve(401, {"error": "bad key"})
        meta = play(self.dir / "a", 0, "none", [spec] * 2, 0, BIG)
        self.assertEqual(meta["status"], "incomplete")
        self.assertNotIn("result", meta)

    def test_token_limit_stops_the_run(self):
        spec, _ = self.serve(200, {"choices": [{"message": {"content": "hm"}}],
                                   "usage": {"prompt_tokens": 50, "completion_tokens": 0}})
        meta = play(self.dir / "a", 0, "none", [spec] * 2, 0, 120)
        self.assertEqual(meta["error"], "token limit reached")



FAKE_TOOL = """#!%s
import json, os, sys
prompt = sys.stdin.read()
assert not any(k in os.environ for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY"))
assert all("/box/" in os.environ[k] for k in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "GROK_HOME"))
assert os.listdir(".") == ["prompt.txt"] and "shares a task board" in prompt
text = json.dumps({"action": "wait"})
name = os.path.basename(sys.argv[0])
if os.environ.get("FAKE_LIMIT") == name:
    print("usage limit reached", file=sys.stderr); sys.exit(1)
use = {"input_tokens": 5, "output_tokens": 2}
if name == "claude":
    print(json.dumps({"is_error": False, "result": text, "usage": use}))
elif name == "grok":
    print(json.dumps({"text": text, "usage": use}, indent=1))
else:
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": text}}))
    print(json.dumps({"type": "turn.completed", "usage": use}))
""" % sys.executable


class ToolTests(Base):
    TEAM = ["claude-cli:a", "codex-cli:b", "grok-cli:c"]

    def setUp(self):
        super().setUp()
        self.env = dict(os.environ)
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        for name in ("claude", "codex", "grok"):
            (bin_dir / name).write_text(FAKE_TOOL)
            (bin_dir / name).chmod(0o755)
        os.environ.update(PATH="%s:%s" % (bin_dir, os.environ["PATH"]), OPENAI_API_KEY="x")
        self.box, cli_agents.SANDBOX = cli_agents.SANDBOX, self.dir / "box"

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        cli_agents.SANDBOX = self.box
        super().tearDown()

    def test_team_of_tools(self):
        meta = play(self.dir / "a", 0, "lease", self.TEAM, 2, BIG)
        self.assertEqual(meta["status"], "complete", meta.get("error"))
        self.assertEqual(meta["result"]["metrics"]["invalid_actions"], 0)
        self.assertEqual(meta["usage"]["grok-cli:c"], {"in": 120, "out": 48})

    def test_plan_limit_is_not_scored(self):
        os.environ["FAKE_LIMIT"] = "codex"
        meta = play(self.dir / "a", 0, "none", self.TEAM, 0, BIG)
        self.assertEqual(meta["status"], "incomplete")
        self.assertIn("usage limit reached", meta["error"])

    def test_codex_tool_use_stops_the_run(self):
        with self.assertRaises(ToolFailed):
            read_codex(json.dumps({"type": "item.completed", "item": {"type": "command_execution"}}))

    def test_grok_never_gets_an_empty_tool_list(self):
        cmd = grok_command("m", "/tmp")
        self.assertEqual(cmd[cmd.index("--tools") + 1], "todo_write")


if __name__ == "__main__":
    unittest.main()
