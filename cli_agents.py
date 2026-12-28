"""Agents that run through each company's own command-line tool, on your normal sign-in.

  claude-cli:<model>    Claude Code
  codex-cli:<model>     OpenAI Codex
  grok-cli:<model>      Grok Build

Sign in once with: python3 run.py --login

Each tool adds its own built-in instructions, so this tests the product, not the bare model.

The tools are run with their file, shell and web tools off, in an empty folder.
Otherwise an agent could read the answers from disk. API keys are removed from
their environment, so they use your sign-in and not a metered key.
"""
import functools
import json
import os
import subprocess
import tempfile
import time
from pathlib import Path

KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "CODEX_API_KEY", "XAI_API_KEY",
        "CLAUDE_CODE_OAUTH_TOKEN")

CODEX_OFF = ("shell_tool", "unified_exec", "apps", "plugins", "hooks", "browser_use", "computer_use",
             "image_generation", "view_image", "goals", "sleep_tool", "tool_suggest", "multi_agent",
             "in_app_browser", "web_search_request", "web_search_cached", "js_repl", "memories")

# Grok reads an empty --tools list as "all tools", so allow one harmless tool and remove the rest.
GROK_OFF = "search_tool,use_tool,workflow,ask_user_question,send_feedback"

# The sandbox: each tool gets its own settings folder and its own sign-in here, so your
# personal instructions, memory and plugins stay out. It is outside this folder on purpose,
# because it holds sign-ins and must never be published.
SANDBOX = Path(os.environ.get("MIXED_CREW_SANDBOX", "~/.mixed-crew")).expanduser()


def sandbox_env(provider):
    env = {k: v for k, v in os.environ.items() if k not in KEYS}
    SANDBOX.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("claude", "codex", "grok", "home"):
        (SANDBOX / name).mkdir(mode=0o700, exist_ok=True)
    settings = SANDBOX / "grok" / "config.toml"
    if not settings.exists():
        settings.write_text("[cli]\nauto_update = false\n")
    env.update(CLAUDE_CONFIG_DIR=str(SANDBOX / "claude"), CODEX_HOME=str(SANDBOX / "codex"),
               GROK_HOME=str(SANDBOX / "grok"))
    if provider != "claude-cli":     # Claude keeps its sign-in in the Mac keychain, found through HOME
        env["HOME"] = str(SANDBOX / "home")
    return env


def signed_in(provider):
    if provider == "grok-cli":
        return (SANDBOX / "grok" / "auth.json").exists()
    cmd = {"claude-cli": ["claude", "auth", "status"], "codex-cli": ["codex", "login", "status"]}[provider]
    return subprocess.run(cmd, env=sandbox_env(provider), stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=60).returncode == 0


@functools.lru_cache(maxsize=None)
def version(provider):
    done = subprocess.run([provider.split("-")[0], "--version"], env=sandbox_env(provider), text=True,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    return done.stdout.strip()


def sign_in(provider):
    """Opens the tool's own sign-in page. This program never sees the password."""
    cmd = {"claude-cli": ["claude", "auth", "login"], "codex-cli": ["codex", "login"],
           "grok-cli": ["grok", "login"]}[provider]
    return subprocess.run(cmd, env=sandbox_env(provider)).returncode == 0


class ToolFailed(Exception):
    pass


def claude_command(model, folder):
    return ["claude", "-p", "--output-format", "json", "--model", model, "--tools", "",
            "--safe-mode", "--strict-mcp-config", "--no-session-persistence"]


def _codex_says(*args):
    done = subprocess.run(["codex"] + list(args), env=sandbox_env("codex-cli"), text=True,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    return done.stdout


@functools.lru_cache(maxsize=None)
def codex_options():
    """Codex changes its options often, so only use the ones this version knows."""
    options = []
    if "--ephemeral" in _codex_says("exec", "--help"):
        options.append("--ephemeral")
    known = {line.split()[0] for line in _codex_says("features", "list").splitlines() if line.strip()}
    for feature in CODEX_OFF:
        if feature in known:
            options += ["--disable", feature]
    return options


def codex_command(model, folder):
    return ["codex", "exec", "--json", "--skip-git-repo-check", "--sandbox", "read-only",
            "-c", 'web_search="disabled"', "-c", "project_doc_max_bytes=0",
            "-c", "skills.include_instructions=false", "-m", model, "-C", folder
            ] + codex_options() + ["-"]


def grok_command(model, folder):
    return ["grok", "--prompt-file", str(Path(folder) / "prompt.txt"), "--verbatim",
            "--output-format", "json", "-m", model, "--cwd", folder, "--max-turns", "1",
            "--tools", "todo_write", "--disallowed-tools", GROK_OFF, "--no-memory", "--no-subagents", "--no-plan", "--disable-web-search",
            "--permission-mode", "dontAsk"]


def _last_json(out):
    out = out.strip()
    try:
        return json.loads(out)
    except ValueError:
        return json.loads(out.splitlines()[-1])


def read_claude(out):
    d = _last_json(out)
    if d.get("is_error"):
        raise ToolFailed(str(d.get("result"))[:300])
    u = d.get("usage", {})
    tokens_in = sum(u.get(k) or 0 for k in
                    ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    return d.get("result"), tokens_in, u.get("output_tokens") or 0


def read_codex(out):
    text, usage = None, {}
    for line in out.splitlines():
        if not line.startswith("{"):
            continue
        e = json.loads(line)
        if e["type"] == "turn.failed":
            raise ToolFailed(json.dumps(e.get("error"))[:300])
        if e["type"] == "turn.completed":
            usage = e.get("usage") or {}
        if e["type"] == "item.completed":
            kind = e["item"]["type"]
            if kind == "agent_message":
                text = e["item"]["text"]
            elif kind not in ("reasoning", "error", "todo_list"):
                raise ToolFailed("used a tool it should not have: %s" % kind)
    if text is None:
        raise ValueError("no reply")   # the caller reports what the tool printed
    return text, usage.get("input_tokens") or 0, usage.get("output_tokens") or 0


def read_grok(out):
    d = _last_json(out)
    if d.get("type") == "error":
        raise ToolFailed(str(d.get("message"))[:300])
    u = d.get("usage", {})
    tokens_in = sum(u.get(k) or 0 for k in
                    ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    return d.get("text"), tokens_in, u.get("output_tokens") or 0


TOOLS = {"claude-cli": (claude_command, read_claude),
         "codex-cli": (codex_command, read_codex),
         "grok-cli": (grok_command, read_grok)}


def ask_tool(provider, model, system, user, tries=2, timeout=300):
    """Returns (text, tokens in, tokens out) or raises ToolFailed."""
    command, read = TOOLS[provider]
    env = sandbox_env(provider)
    prompt = system + "\n\nThe situation now:\n" + user
    for attempt in range(tries):
        try:
            with tempfile.TemporaryDirectory(prefix="crew-") as folder:
                (Path(folder) / "prompt.txt").write_text(prompt)
                done = subprocess.run(command(model, folder), input=prompt, cwd=folder, env=env,
                                      capture_output=True, text=True, timeout=timeout)
            try:
                return read(done.stdout)
            except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                raise ToolFailed((done.stderr or done.stdout or "no output").strip()[-300:])
        except FileNotFoundError:
            raise ToolFailed("%s is not installed" % provider.split("-")[0])
        except subprocess.TimeoutExpired:
            problem = ToolFailed("no answer in %d seconds" % timeout)
        except ToolFailed as e:
            problem = e
        if attempt < tries - 1:
            time.sleep(3)
    raise problem
