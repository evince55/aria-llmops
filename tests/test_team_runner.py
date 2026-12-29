"""The agent team's runner, with a real git repo and a fake Claude, Jira and GitHub."""
import subprocess
import sys
from pathlib import Path

import pytest

if sys.platform == "win32" or sys.version_info < (3, 11):
    pytest.skip("the runner needs macOS or Linux and Python 3.11", allow_module_level=True)

import tomllib

from team import agent as agents
from team import run
from team.aria import PLIST, Aria
from team.shell import Paused, Stop
from telemetry import schema

CONFIG = tomllib.loads((Path(run.__file__).parent / "team.toml").read_text())
ADDRESS = "100.70.1.2"
SETTINGS = {"test_address": ADDRESS, "jira_email": "owner@example.com",
            "private": ["claude@example.com"], "simulator": "none"}


def git(repo, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


class Jira:
    def __init__(self):
        self.tickets, self.drafts = {}, []

    def add(self, key, text="Do it.", status="Ready"):
        self.tickets[key] = {"title": f"Ticket {key}", "text": text, "status": status, "comments": []}

    def ready(self):
        return [k for k, t in self.tickets.items() if t["status"] == "Ready"]

    def read(self, key):
        return {**self.tickets[key], "comments": list(self.tickets[key]["comments"])}

    def move(self, key, column):
        self.tickets[key]["status"] = column

    def comment(self, key, text):
        comments = self.tickets[key]["comments"]
        comments.append((str(len(comments) + 1), text.replace("- ", "* ")))      # as Jira does
        return comments[-1][0]

    def draft(self, title, text):
        self.drafts.append(title)
        return f"ARIA-{100 + len(self.drafts)}"


class World:
    """What GitHub, the tests and the agents will do. Each list is used up from the front."""

    def __init__(self, tmp):
        self.home, self.origin = tmp / "home", tmp / "origin"
        self.jira, self.calls = Jira(), []
        self.plan = {"steps": ["backend"], "checks": ["it works"], "followups": []}
        self.script = {}          # agent name -> list of functions(repo) -> changes to its form
        self.suites, self.ui, self.github = [], [], []
        self.pulls, self.crash, self.cost = {}, None, 0.5
        self.home.mkdir()
        self.origin.mkdir()
        git(self.origin, "init", "-q", "-b", "main")
        for name, text in {"backend/app.py": "one\n", "backend/setup.sh": "x\n", "Views/A.swift": "a\n",
                           "UITests/Smoke.swift": "t\n", PLIST: "192.0.2.1\n", ".gitignore": "junk/\n"}.items():
            (self.origin / name).parent.mkdir(exist_ok=True)
            (self.origin / name).write_text(text)
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-q", "-m", "start")
        git(self.origin, "config", "receive.denyCurrentBranch", "ignore")

    def ask(self, who, task, form, repo, folder, protected, budget, minutes):
        self.calls.append((who.name, task, budget))
        if self.crash == who.name:
            self.crash = None
            (repo / "backend/half-done.py").write_text("x")
            raise KeyboardInterrupt
        answer = {"status": "done", "summary": f"{who.name} did it", "details": "", "findings": [],
                  "update_test": False, "phone_test": ["play a song"], "deploy": "none", **self.plan}
        steps = self.script.get(who.name, [])
        extra = (steps.pop(0)(repo) if steps else None) or {}
        error = extra.pop("error", "")
        used = {who.model: {"inputTokens": 1000, "outputTokens": 100}}
        return agents.Answer({**answer, **extra}, extra.get("cost", self.cost), used, "session", error)

    def team(self):
        world = self

        class App(Aria):
            def suites(self, names):
                return world.suites.pop(0) if world.suites else {}

            def ui_tests(self, update, shots):
                return world.ui.pop(0) if world.ui else (True, "passed")

            def owner_checkout(self):
                return ""

            def pull(self, number):
                return world.pulls[number]

            def gh(self, *args, stdin=""):
                if args[:2] == ("pr", "create"):
                    world.pulls[7] = {"number": 7, "state": "OPEN", "body": stdin}
                return '[{"number": 7}]' if 7 in world.pulls else "[]"

            def github_errors(self, number, commit, wait=0):
                assert git(world.origin, "rev-parse", self_branch(self)) == commit
                return world.github.pop(0) if world.github else ""

        def self_branch(app):
            return git(app.repo, "branch", "--show-current")

        team = run.Team(self.home, CONFIG, SETTINGS, self.jira, ask=self.ask, ledger=self.home / "ledger.jsonl",
                        make_app=lambda folder: App(folder, SETTINGS, CONFIG, source=str(self.origin)))
        team.notify = lambda text: None
        return team

    def go(self):
        self.team().run_once()

    def names(self):
        return [name for name, _, _ in self.calls]

    def state(self, key="ARIA-1"):
        return run.State(self.home / key)

    def said(self, key="ARIA-1"):
        return "\n".join(text for _, text in self.jira.tickets[key]["comments"])


@pytest.fixture
def world(tmp_path, monkeypatch):
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{name}_NAME", "t")
    # The runner starts git with a clean environment, so the identity has to come from HOME.
    (tmp_path / ".gitconfig").write_text("[user]\nname = t\nemail = t@example.com\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    world = World(tmp_path)
    world.jira.add("ARIA-1")
    return world


def write(name, text="new\n", **form):
    def step(repo):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
        return dict(form)
    return step


def finding(blocks=True, fixer="backend", problem="it breaks"):
    return {"findings": [{"file": "backend/app.py", "problem": problem, "blocks": blocks, "fixer": fixer}]}


def test_a_normal_ticket_ends_as_a_pull_request(world):
    world.script["backend"] = [write("backend/app.py")]
    world.go()
    assert world.names() == ["pm", "backend", "qa", "qa", "reviewer"]
    assert world.jira.tickets["ARIA-1"]["status"] == "Needs You"
    assert "pull/7" in world.said() and "play a song" in world.said()
    assert git(world.origin, "show", "team/aria-1:backend/app.py") == "new"
    assert git(world.origin, "show", "main:backend/app.py") == "one"
    assert ADDRESS in (world.home / "ARIA-1/repo" / PLIST).read_text()
    assert ADDRESS not in git(world.origin, "show", f"team/aria-1:{PLIST}")


def test_steps_run_in_the_configured_order(world):
    world.plan["steps"] = ["frontend", "architect", "backend"]
    world.script["frontend"] = [write("Views/A.swift")]
    world.go()
    assert world.names()[:4] == ["pm", "architect", "backend", "frontend"]


def test_every_run_reaches_the_ledger_with_its_own_id(world):
    world.script["backend"] = [write("backend/app.py")]
    world.go()
    events = schema.read_events(world.home / "ledger.jsonl")
    assert len(events) == len(world.calls) and all(e["imputed_usd"] > 0 for e in events)
    assert world.state()["cost"] == 0.5 * len(world.calls)


def test_qa_and_review_problems_share_one_fix_round(world):
    world.script = {"backend": [write("backend/app.py"), write("backend/app.py", "fixed\n")],
                    "qa": [None or (lambda repo: {}), lambda repo: finding(problem="from qa")],
                    "reviewer": [lambda repo: finding(problem="from review")]}
    world.go()
    assert world.names().count("backend") == 2
    fix = [task for name, task, _ in world.calls if name == "backend"][1]
    assert "from qa" in fix and "from review" in fix
    assert world.state()["rounds"] == 1 and world.state()["stage"] == "ready"
    second_review = [task for name, task, _ in world.calls if name == "reviewer"][1]
    assert "fixes.diff" in second_review


def test_a_fix_can_go_to_a_developer_the_plan_skipped(world):
    world.script = {"backend": [write("backend/app.py")],
                    "reviewer": [lambda repo: finding(fixer="frontend")]}
    world.go()
    assert "frontend" in world.names()


def test_it_stops_after_two_fix_rounds(world):
    world.script = {"backend": [write("backend/app.py")], "reviewer": [lambda repo: finding()] * 3}
    world.go()
    assert world.names().count("reviewer") == 3
    assert world.state()["stage"] == "question" and "after the last fix round" in world.said()
    assert not world.pulls


def test_problems_that_dont_block_become_at_most_three_drafts(world):
    many = {"findings": [finding(blocks=False, problem=f"idea {n}")["findings"][0] for n in range(5)]}
    world.script = {"backend": [write("backend/app.py")], "reviewer": [lambda repo: many]}
    world.go()
    assert world.jira.drafts == ["idea 0", "idea 1", "idea 2"]


def test_a_developer_gets_the_errors_and_three_tries(world):
    world.script["backend"] = [write("backend/app.py", f"{n}\n") for n in range(3)]
    world.suites = [{}] + [{"server": "boom"}] * 6
    world.go()
    tasks = [task for name, task, _ in world.calls if name == "backend"]
    assert len(tasks) == 3 and "boom" in tasks[1]
    assert "in 3 tries" in world.said()


def test_an_unreliable_test_stops_the_ticket(world):
    world.script["backend"] = [write("backend/app.py")]
    world.suites = [{}, {"app": "sometimes"}, {}]
    world.go()
    assert "unreliable" in world.said() and world.state()["stage"] == "question"


def test_it_doesnt_start_when_the_tests_already_fail(world):
    world.suites = [{"app": "broken"}] * 2
    world.go()
    assert world.calls == [] and "already fail" in world.said()


@pytest.mark.parametrize("path", ["Views/A.swift", "backend/setup.sh", "junk/x", "Aria.xcodeproj/project.pbxproj"])
def test_an_agent_outside_its_folders_stops_the_ticket(world, path):
    world.script["backend"] = [write(path)]
    world.go()
    assert path in world.said() and world.state()["stage"] == "question"
    assert git(world.home / "ARIA-1/repo", "status", "--porcelain", "--ignored") == ""


@pytest.mark.parametrize("secret", [ADDRESS, "100.101.102.103", "ghp_" + "a" * 36, "owner@example.com"])
def test_private_text_in_the_code_is_never_pushed(world, secret):
    world.script["backend"] = [write("backend/app.py", f"x = '{secret}'\n")]
    world.go()
    assert "something private" in world.said() and not world.pulls
    assert git(world.origin, "branch", "--list", "team/*") == ""


def test_private_text_in_a_report_is_removed(world):
    world.script["backend"] = [write("backend/app.py", summary=f"Tried {ADDRESS} and Claude@Example.com")]
    world.go()
    assert ADDRESS not in world.said() and "Claude@" not in world.said()
    assert world.said().count("[removed]") >= 2


def test_after_a_crash_only_the_unfinished_step_runs_again(world):
    world.script["backend"] = [write("backend/app.py")]
    world.crash = "backend"
    with pytest.raises(KeyboardInterrupt):
        world.go()
    world.go()
    assert world.names() == ["pm", "backend", "backend", "qa", "qa", "reviewer"]
    assert world.state()["stage"] == "ready"
    assert "half-done" not in git(world.origin, "ls-tree", "-r", "--name-only", "team/aria-1")
    assert world.said().count("Project manager:") == 1


def test_a_comment_posted_just_before_a_crash_isnt_posted_twice(world):
    world.script["backend"] = [write("backend/app.py", summary="- it's done")]
    comment, lost = world.jira.comment, []

    def post(key, text):
        number = comment(key, text)
        if text.startswith("Backend:") and not lost:
            lost.append(number)
            raise KeyboardInterrupt
        return number
    world.jira.comment = post
    with pytest.raises(KeyboardInterrupt):
        world.go()
    world.go()
    assert world.said().count("Backend:") == 1 and world.state()["stage"] == "ready"


@pytest.mark.parametrize("question", [False, True])
def test_a_crash_during_the_hand_over_only_repeats_the_hand_over(world, question):
    world.script["backend"] = [write("backend/app.py")]
    if question:
        world.script["pm"] = [lambda repo: {"status": "blocked", "summary": "Which list?"}]
    move = world.jira.move

    def broken(key, column):
        if column == "Needs You":
            world.jira.move = move
            raise Paused("Jira is down")
        move(key, column)
    world.jira.move = broken
    with pytest.raises(Paused):
        world.go()
    calls = len(world.calls)
    world.go()
    assert len(world.calls) == calls
    assert world.said().count("Which list?" if question else "Ready for a phone test") == 1
    assert world.jira.tickets["ARIA-1"]["status"] == "Needs You"


def test_a_claude_error_pauses_and_the_next_run_goes_on(world):
    world.script["backend"] = [lambda repo: {"error": "usage limit reached"}, write("backend/app.py")]
    with pytest.raises(Paused):
        world.go()
    assert world.jira.tickets["ARIA-1"]["status"] == "In Progress"
    world.go()
    assert world.state()["stage"] == "ready" and world.names().count("pm") == 1


def test_the_cost_limit_stops_a_ticket_and_ready_gives_it_more(world):
    world.script["backend"] = [write("backend/app.py"), write("backend/app.py")]
    world.cost = 7.4
    world.go()
    assert "$15 limit" in world.said() and world.state()["at_limit"]
    assert world.calls[-1][2] <= 7.6                    # never more than what is left
    world.cost = 0.5
    world.jira.move("ARIA-1", "Ready")
    world.go()
    assert world.state()["stage"] == "ready" and world.state()["limit"] > 29


def test_a_ticket_that_comes_back(world):
    world.script["backend"] = [write("backend/app.py"), write("backend/app.py", "two\n")]
    world.go()
    repo = world.home / "ARIA-1/repo"
    (repo / "Views/A.swift").write_text("the owner tried this\n")
    world.jira.comment("ARIA-1", "The song stops.")
    world.jira.move("ARIA-1", "Ready")
    world.go()
    ticket = (world.home / "ARIA-1/ticket.md").read_text()
    assert "The song stops." in ticket and "Project manager:" not in ticket
    patch = (world.home / "ARIA-1/owner-changes-1.patch").read_text()
    assert "the owner tried this" in patch and ADDRESS not in patch
    assert git(world.origin, "show", "team/aria-1:Views/A.swift") == "a"
    assert git(world.origin, "show", "team/aria-1:backend/app.py") == "two"
    assert world.state()["sent_back"] and len(world.pulls) == 1


def test_a_failed_github_check_is_a_fix_round(world):
    world.script["backend"] = [write("backend/app.py"), write("backend/app.py", "two\n")]
    world.github = ["GitHub check failed: iOS"]
    world.go()
    assert world.state()["rounds"] == 1 and world.state()["stage"] == "ready"


def test_an_existing_pull_request_gets_new_commits_on_its_branch(world):
    git(world.origin, "checkout", "-q", "-b", "fix/import")
    (world.origin / "backend/app.py").write_text("fix\n")
    git(world.origin, "commit", "-qam", "owner's fix")
    git(world.origin, "checkout", "-q", "main")
    world.pulls[91] = {"number": 91, "state": "OPEN", "isCrossRepository": False, "headRefName": "fix/import"}
    world.jira.tickets["ARIA-1"]["text"] = "Check it.\n\nPull request: https://github.com/evince55/Aria/pull/91"
    world.plan["steps"] = []
    world.script["qa"] = [write("UITests/Import.swift")]
    world.go()
    assert world.names() == ["pm", "qa", "qa", "reviewer"] and list(world.pulls) == [91]
    assert git(world.origin, "log", "--format=%s", "fix/import").splitlines()[1] == "owner's fix"
    assert git(world.origin, "show", "fix/import:UITests/Import.swift") == "new"


def test_a_conflict_with_main_goes_to_the_owner(world):
    def clash(repo):
        write("backend/app.py", "mine\n")(repo)
        (world.origin / "backend/app.py").write_text("theirs\n")
        git(world.origin, "commit", "-qam", "meanwhile")
    world.script["backend"] = [clash]
    world.go()
    assert "conflicts with origin/main in: backend/app.py" in world.said()


def test_merged_and_closed_pull_requests_move_their_tickets(world):
    world.script["backend"] = [write("backend/app.py")]
    world.go()
    world.pulls[7]["state"] = "MERGED"
    world.go()
    assert world.jira.tickets["ARIA-1"]["status"] == "Done"
    assert not (world.home / "ARIA-1/repo").exists() and (world.home / "ARIA-1/reviewer.md").exists()
    assert "clean" in run.report(world.home)
    world.jira.add("ARIA-2", "It broke again.\nMissed by: ARIA-1")
    world.pulls.clear()
    world.go()
    assert "missed a bug" in run.report(world.home)


def test_an_agent_can_ask_a_question(world):
    world.script["pm"] = [lambda repo: {"status": "blocked", "summary": "Which list?"}]
    world.go()
    assert "Which list?" in world.said() and world.names() == ["pm"]
    world.jira.comment("ARIA-1", "The first one.")
    world.jira.move("ARIA-1", "Ready")
    world.script["backend"] = [write("backend/app.py")]
    world.go()
    assert world.state()["stage"] == "ready" and not world.state()["sent_back"]


def test_qa_can_fix_its_own_test_but_not_forever(world):
    world.script = {"backend": [write("backend/app.py")],
                    "qa": [write("UITests/A.swift", f"{n}") for n in range(9)]}
    world.ui = [(False, "red")] * 9
    world.go()
    assert world.names().count("qa") == CONFIG["qa_tries"] + 1 and "couldn't get reliable UI tests" in world.said()


def test_qa_gets_its_own_last_report_after_the_first_turn(world):
    world.script["backend"] = [write("backend/app.py")]
    world.go()
    first, second = [task for name, task, _ in world.calls if name == "qa"]
    assert "Your last report" not in first and "Your last report is qa.md" in second


def test_a_ui_test_that_passes_by_luck_stops_the_ticket(world):
    world.script["backend"] = [write("backend/app.py")]
    world.ui = [(False, "red"), (True, "green")]
    world.go()
    assert "passed with no change" in world.said()


def test_tests_that_failed_while_the_mac_slept_run_again(world, monkeypatch):
    world.script["backend"] = [write("backend/app.py")]
    world.suites = [{"app": "asleep"}]
    world.ui = [(False, "asleep")]
    # Each result that says "asleep" took 15 minutes of sleep.
    monkeypatch.setattr("team.shell.time_asleep", lambda: -900 * str(world.suites + world.ui).count("asleep"))
    world.go()
    assert world.state()["stage"] == "ready"
    assert "asleep" not in "".join(task for _, task, _ in world.calls)


def test_it_refuses_to_push_to_main(world):
    app = world.team().make_app(world.home / "ARIA-1")
    with pytest.raises(Stop):
        app.publish("abc", "main", "t", "b", None)


def test_a_model_without_a_price_is_refused(world):
    load = lambda name: agents.Agent(name, "claude-unknown", 1, "")
    with pytest.raises(Paused, match="no price"):
        run.Team(world.home, CONFIG, SETTINGS, world.jira, load=load)


def test_a_ticket_moved_out_of_ready_isnt_started(world):
    world.jira.ready = lambda: ["ARIA-1"]             # Jira's search is out of date
    world.jira.move("ARIA-1", "Backlog")
    world.go()
    assert world.calls == []
