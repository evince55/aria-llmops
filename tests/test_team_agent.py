"""How the team starts Claude and reads its answer."""
import json
import sys

import pytest

if sys.platform == "win32" or sys.version_info < (3, 11):
    pytest.skip("the runner needs macOS or Linux and Python 3.11", allow_module_level=True)

from team import agent
from team.shell import clean_env, sh

SCHEMA = agent.form_schema("backend", ["backend"], ["backend", "qa"])


def answer(monkeypatch, tmp_path, output="", code=0, error=None):
    seen = {}

    def fake(args, **options):
        seen.update(options, args=args)
        if error:
            raise error
        return type("Done", (), {"stdout": output, "stderr": "", "returncode": code})()
    monkeypatch.setattr(agent, "sh", fake)
    who = agent.load("backend")
    return agent.ask(who, "Build it.", SCHEMA, tmp_path / "repo", tmp_path, ["backend/*.sh"], 2.0, 5), seen


def result(**changes):
    return json.dumps({"subtype": "success", "is_error": False, "total_cost_usd": 0.42,
                       "structured_output": {"status": "done"}, "modelUsage": {}, **changes})


def test_a_good_answer(monkeypatch, tmp_path):
    got, seen = answer(monkeypatch, tmp_path, result())
    assert (got.form, got.cost, got.error) == ({"status": "done"}, 0.42, "")
    assert seen["stdin"] == "Build it." and seen["cwd"] == tmp_path / "repo"
    assert seen["env"]["FORCE_PROMPT_CACHING_5M"] == "1"      # the one-hour cache costs more to write


def test_agents_get_no_shell_and_only_their_folders(monkeypatch, tmp_path):
    _, seen = answer(monkeypatch, tmp_path, result())
    args = seen["args"]
    assert args[args.index("--tools") + 1] == "Read,Grep,Glob,Edit,Write"
    assert args[args.index("--permission-mode") + 1] == "dontAsk" and "--safe-mode" in args
    assert f"Edit(/{tmp_path}/repo/Services/**)" in args and f"Edit(/{tmp_path}/repo/backend/*.sh)" in args
    reviewer = agent.command(agent.load("reviewer"), {}, tmp_path, tmp_path, [], 1, "id")
    assert reviewer[reviewer.index("--tools") + 1] == "Read,Grep,Glob" and "--allowedTools" not in reviewer
    nothing_protected = agent.command(agent.load("backend"), {}, tmp_path, tmp_path, [], 1, "id")
    assert "--disallowedTools" not in nothing_protected       # Claude refuses the option without a value


@pytest.mark.parametrize("changes, error", [
    ({"is_error": True, "result": "Not logged in"}, "Not logged in"),        # subtype still says success
    ({"subtype": "error_max_budget_usd", "is_error": True}, "budget"),
    ({"structured_output": None, "result": "hello"}, "hello"),
])
def test_failed_runs_keep_their_cost(monkeypatch, tmp_path, changes, error):
    got, _ = answer(monkeypatch, tmp_path, result(**changes))
    assert got.error == error and got.cost == 0.42


@pytest.mark.parametrize("options", [{"error": TimeoutError("slow")}, {"output": "crash", "code": 1}])
def test_a_run_with_unknown_cost_counts_as_its_whole_budget(monkeypatch, tmp_path, options):
    got, _ = answer(monkeypatch, tmp_path, **options)
    assert got.cost == 2.0 and got.error


def test_commands_dont_inherit_keys(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    assert not {"ANTHROPIC_API_KEY", "GITHUB_TOKEN"} & set(clean_env())


def test_a_slow_command_is_stopped_with_everything_it_started(tmp_path):
    with pytest.raises(TimeoutError):
        sh(["sh", "-c", f"(sleep 1; touch {tmp_path}/late) & sleep 5"], minutes=0.005)
    sh(["sleep", "1.2"])
    assert not (tmp_path / "late").exists()
