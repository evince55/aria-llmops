"""The runner: takes one Jira ticket from Ready to a tested pull request.

    python3 -m team.run           work on the next ticket
    python3 -m team.run report    show the scorecard

Each finished step is saved in the ticket's state.json. After a crash the same code runs again from
the top, and every finished step returns its saved result instead of running twice.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import sys
import tomllib
import uuid
from pathlib import Path

from team import agent as agents
from team.aria import Aria
from team.shell import Paused, Stop, awake, sh
from telemetry import pricing, schema

HOME = Path.home() / "aria-team"
NEW = {"visit": 0, "stage": "new", "done": {}, "commit": "", "branch": "", "pr": None, "cost": 0.0,
       "limit": 0.0, "at_limit": False, "rounds": 0, "posted": [], "read": [], "tested": {},
       "sent_back": False, "miss": False, "title": "", "ending": None}


def bullets(lines) -> str:
    return "\n".join(f"- {line}" for line in lines) or "- none"


def gist(text: str) -> str:
    """The start of a comment without its formatting, which Jira may change."""
    return re.sub(r"[\W_]+", "", text)[:60]


class State(dict):
    """One ticket's memory: a dictionary that saves itself."""

    def __init__(self, folder: Path):
        self.path = folder / "state.json"
        super().__init__(json.loads(json.dumps(NEW)))
        if self.path.exists():
            self.update(json.loads(self.path.read_text()))

    def save(self, **changes) -> None:
        self.update(changes)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        half = self.path.with_suffix(".part")
        half.write_text(json.dumps(self, indent=1))
        half.replace(self.path)


class Job:
    """One ticket."""

    def __init__(self, team: "Team", key: str):
        self.team, self.key, self.config = team, key, team.config
        self.folder = team.home / key
        self.state = State(self.folder)
        self.app = team.make_app(self.folder)

    # --- steps that run once -----------------------------------------------------------------------

    def once(self, name: str, action):
        """Run a step and save its result and the code it left. Skip it if that already happened."""
        name = f"{self.state['visit']}/{name}"
        if name not in self.state["done"]:
            print(f"{self.key} {name}", flush=True)
            if self.state["commit"]:
                self.app.reset(self.state["commit"])
            result = action()
            commit = ""
            if self.app.repo.exists():
                commit = self.app.commit(f"{self.key}: {self.state['title']} ({name.split('/', 1)[1]})")
            self.state["done"][name] = result
            self.state.save(commit=commit)
        return self.state["done"][name]

    def say(self, name: str, text: str) -> None:
        """Post one Jira comment, and remember that it is ours."""
        text = self.app.redact(text).strip()

        def post():
            for number, body in self.team.tickets.read(self.key)["comments"]:
                if gist(body) == gist(text) and number not in self.state["posted"]:
                    return number              # posted just before a crash
            return self.team.tickets.comment(self.key, text)

        number = self.once(f"say {name}", post)
        if number not in self.state["posted"]:
            self.state["posted"].append(number)
            self.state.save()

    # --- agents --------------------------------------------------------------------------------------

    def ask(self, name: str, task: str) -> dict:
        """Run one agent, count its cost, and check that it stayed in its folders."""
        who = self.team.agents[name]
        left = self.state["limit"] - self.state["cost"]
        if left < 0.25:
            self.state.save(at_limit=True)
            raise Stop(f"This ticket reached its ${self.state['limit']:.0f} limit.")
        files = [f for f in ("ticket.md", "plan.md", "architect.md", "backend.md", "frontend.md")
                 if (self.folder / f).exists()]
        prompt = (f"Ticket {self.key}. The Aria code is in {self.app.repo}, your working folder.\n"
                  f"Read these first, in {self.folder}: {', '.join(files)}\n\n{task}")
        protected = self.config["protected"]
        before = self.app.owner_checkout()
        answer = self.team.ask(who, prompt, self.team.schema(name), self.app.repo, self.folder, protected,
                               min(who.budget_usd, left), self.config["agent_minutes"])
        self.state.save(cost=round(self.state["cost"] + answer.cost, 4))
        self.team.log(self, name, answer)
        if self.app.owner_checkout() != before:
            raise Stop("Your own Aria folder changed while an agent was running. If that wasn't you, "
                       "check it before going on.")
        outside = self.app.outside(who.edits, protected)
        if outside:
            raise Stop(f"The {name} agent changed files it isn't allowed to: {', '.join(outside[:10])}")
        if answer.error == "budget":
            self.state.save(at_limit=self.state["limit"] - self.state["cost"] < 0.25)
            raise Stop(f"The {name} agent reached its cost limit before it finished.")
        if answer.error:
            raise Paused(f"The {name} agent couldn't run: {answer.error}")
        form = answer.form
        problems = [f"{f['file']}: {f['problem']} ({'must fix' if f['blocks'] else 'later'})" for f in form["findings"]]
        (self.folder / f"{name}.md").write_text(
            f"# {name}\n\n{form['summary']}\n\n{form['details']}\n\n## Problems\n{bullets(problems)}\n")
        if form["status"] == "blocked":
            raise Stop(f"The {name} agent needs an answer: {form['summary']}\n\n{form['details']}")
        return form

    def test(self, names: list) -> dict:
        """Run unit tests, unless they already passed on exactly this code."""
        tree = self.app.tree()
        passed = self.state["tested"].get(tree, [])
        todo = [name for name in names if name not in passed]
        errors = awake(lambda: self.app.suites(todo), lambda errors: not errors) if todo else {}
        if errors:
            again = awake(lambda: self.app.suites(list(errors)), lambda again: not again)
            luck = [name for name in errors if name not in again]
            if luck:
                raise Stop(f"The {luck[0]} tests failed, then passed with no change. One of them is "
                           f"unreliable:\n{errors[luck[0]][-1500:]}")
        if self.app.tree() != tree:
            raise Stop("Running the tests changed files in the repo.")
        self.state.save(tested={tree: passed + [name for name in todo if name not in errors]})
        return errors

    def develop(self, name: str, step: str, task: str) -> None:
        """One developer, with up to three tries to get the tests to pass."""
        def work():
            errors = {}
            for _ in range(self.config["tries"]):
                form = self.ask(name, task + ("\n\nYour last try failed these tests. Fix the cause:\n"
                                              + "\n".join(errors.values()) if errors else ""))
                errors = self.test(["app", "server"])
                if not errors:
                    return form
            raise Stop(f"The {name} agent couldn't get the tests to pass in {self.config['tries']} tries:\n"
                       + "\n".join(errors.values())[-1500:])

        form = self.once(step, work)
        self.say(step, f"{name.capitalize()}: {form['summary']}")

    # --- QA and review ----------------------------------------------------------------------------------

    def qa(self, task: str) -> dict:
        """QA writes UI tests, the runner runs them, and QA judges the result, until QA changes nothing."""
        passed, results, before = None, "The UI tests haven't run yet.", ""
        shots = self.folder / "screenshots"
        for turn in range(self.config["qa_tries"] + 1):
            form = self.ask("qa", f"{task}\n\n{results}")
            changed, before = self.app.tree() != before, self.app.tree()
            blocking = any(finding["blocks"] for finding in form["findings"])
            if turn and not changed and (passed or blocking):
                return form
            if turn < self.config["qa_tries"]:
                was = passed
                passed, report = awake(lambda: self.app.ui_tests(form["update_test"], shots),
                                       lambda result: result[0])
                if was is False and passed and not changed:
                    raise Stop(f"The UI tests failed, then passed with no change, so one is unreliable:\n{results}")
                results = (f"Results of your UI tests:\n{report}\nScreenshots are in {shots}. Look at them. If a "
                           "test is wrong, fix it. If the app is wrong, report it and change nothing.\n"
                           f"Your last report is qa.md in {self.folder}. Build on it: don't check again what it says "
                           "you already checked, and list in `details` what you have checked so far.")
        raise Stop(f"QA couldn't get reliable UI tests in {self.config['qa_tries']} tries.\n{results}")

    def review(self, number: int, last: dict) -> dict:
        """One round of tests, QA and review on the newest code. Returns every agent's form."""
        self.once(f"update {number}", lambda: self.app.update(self.state["branch"]))
        errors = self.once(f"tests {number}", lambda: self.test(["app", "server"]))
        if errors:
            return {"tests": {"findings": [self.broken(name, text) for name, text in errors.items()]}}
        forms = {}
        for name in self.config["checks"]:
            (self.folder / "change.diff").write_text(self.app.diff())
            self.app.save_deployed_server(self.folder / "deployed")
            task = f"Check the change on this branch. The full diff is in {self.folder}/change.diff."
            if last:
                (self.folder / "fixes.diff").write_text(self.app.diff(last["commit"]))
                task = (f"The team fixed the problems below. Check only those fixes, and what changed since, in "
                        f"{self.folder}/fixes.diff. Don't look for new problems in code that didn't change.\n"
                        + json.dumps(last["blocking"], indent=1))
            action = (lambda: self.qa(task)) if name == "qa" else (lambda: self.ask(name, task))
            forms[name] = self.once(f"{name} {number}", action)
            must = [f"{f['file']}: {f['problem']}" for f in forms[name]["findings"] if f["blocks"]]
            self.say(f"{name} {number}", f"{'QA' if name == 'qa' else name.capitalize()}: {forms[name]['summary']}"
                     + (f"\n\nMust fix:\n{bullets(must)}" if must else ""))
        return forms

    @staticmethod
    def broken(name: str, text: str) -> dict:
        return {"file": f"{name} tests", "problem": text[-5000:], "blocks": True, "fixer": "backend"}

    # --- the whole ticket ---------------------------------------------------------------------------------

    def begin(self) -> None:
        """Start a visit: the first one, or another after the owner moved the ticket back to Ready."""
        state, ticket = self.state, self.team.tickets.read(self.key)
        if state["stage"] != "working":
            if state["commit"] and self.app.repo.exists():
                patch = self.folder / f"owner-changes-{state['visit']}.patch"
                self.app.save_owner_changes(state["commit"], patch)
            limit = state["limit"] or self.config["ticket_usd"]
            if state["at_limit"]:
                limit = state["cost"] + self.config["ticket_usd"]
            state.save(visit=state["visit"] + 1, limit=limit, at_limit=False, title=ticket["title"],
                       sent_back=state["sent_back"] or state["stage"] == "ready", stage="working")
            missed = re.search(r"^Missed by:\s*(\S+)", ticket["text"], re.M | re.I)
            if missed and (self.team.home / missed[1] / "state.json").exists():
                State(self.team.home / missed[1]).save(miss=True)
        self.team.tickets.move(self.key, "In Progress")

        def note():
            mine = [(n, text) for n, text in ticket["comments"] if n not in state["posted"]]
            new = [text for n, text in mine if n not in state["read"]]
            (self.folder / "ticket.md").write_text(
                f"# {self.key}: {ticket['title']}\n\n{ticket['text']}\n\n## The owner's comments\n"
                f"{bullets(text for _, text in mine)}\n\n## New since your last work\n{bullets(new)}\n")
            state["read"] = [n for n, _ in mine]
        self.once("ticket", note)

        def branch():
            if state["branch"]:
                name, start = state["branch"], state["commit"]
                if not self.app.repo.exists():
                    start = f"origin/{name}" if state["pr"] else "origin/main"
            else:
                name, start = f"team/{self.key.lower()}", "origin/main"
                link = re.search(r"^Pull request:.*/pull/(\d+)", ticket["text"], re.M | re.I)
                if link:
                    pull = self.app.pull(int(link[1]))
                    if pull["state"] != "OPEN" or pull["isCrossRepository"]:
                        raise Stop(f"Pull request {link[1]} must be open and in your own repo.")
                    name, state["pr"] = pull["headRefName"], pull["number"]
                    start = f"origin/{name}"
            self.app.clone(name, start)
            state["branch"] = name
        self.once("branch", branch)

    def build(self) -> None:
        self.begin()
        self.once("update", lambda: self.app.update(self.state["branch"]))
        errors = self.once("healthy", lambda: self.test(["app", "server"]))
        if errors:
            raise Stop("The tests already fail before any work, so the team didn't start:\n"
                       + "\n".join(errors.values())[-1500:])

        def plan():
            form = self.ask("pm", "Plan this ticket.")
            (self.folder / "plan.md").write_text(f"# Plan\n\n{form['summary']}\n\n{form['details']}\n\n"
                                                 f"## Done when\n{bullets(form['checks'])}\n")
            return form
        plan = self.once("pm", plan)
        steps = [name for name in self.config["steps"] if name in plan["steps"]]
        self.say("pm", f"Project manager: {plan['summary']}\n\nSteps: "
                       f"{', '.join(steps + self.config['checks'])}\n\nDone when:\n{bullets(plan['checks'])}")
        for name in steps:
            if self.team.agents[name].edits:
                self.develop(name, name, "Build your part of this ticket.")
            else:
                form = self.once(name, lambda name=name: self.ask(name, "Do your part of this ticket."))
                self.say(name, f"{name.capitalize()}: {form['summary']}")

        last, later = {}, [("", text) for text in plan["followups"]]
        for number in range(self.config["fix_rounds"] + 1):
            forms = self.review(number, last)
            findings = [f for form in forms.values() for f in form["findings"]]
            blocking = [f for f in findings if f["blocks"]]
            later += [(f["file"], f["problem"]) for f in findings if not f["blocks"]]
            if not blocking:
                error = self.once(f"publish {number}", lambda: self.publish(plan, forms))
                if not error:
                    break
                blocking = [self.broken("GitHub", error)]
            if number == self.config["fix_rounds"]:
                raise Stop("These problems are left after the last fix round:\n"
                           + bullets(f"{f['file']}: {f['problem'][:600]}" for f in blocking))
            last = {"commit": self.state["commit"], "blocking": blocking}
            self.state.save(rounds=self.state["rounds"] + 1)
            for name in dict.fromkeys(f["fixer"] for f in blocking if f["fixer"] != "qa"):
                mine = [f for f in blocking if f["fixer"] == name]
                self.develop(name, f"{name} fix {number + 1}",
                             "Fix only these problems:\n" + json.dumps(mine, indent=1))

        for number, (file, text) in enumerate(dict.fromkeys(later[:self.config["drafts"]])):
            self.once(f"draft {number}", lambda: self.team.tickets.draft(
                self.app.redact(text.splitlines()[0]), self.app.redact(f"Found while working on {self.key}. {file}\n\n{text}")))
        self.finish("ready", self.phone_test(plan, forms))

    def publish(self, plan: dict, forms: dict) -> str:
        """Push the tested commit, open the pull request, and wait for GitHub's checks."""
        if not self.app.diff():
            raise Stop("The team finished without changing anything.")
        if self.app.leaks():
            raise Stop("The change contains something private: an address, a key or a token. Nothing was pushed.")
        body = "\n\n".join([f"{self.key}: {self.state['title']}", plan["summary"],
                            *(form["summary"] for form in forms.values()),
                            "🤖 Built by the Aria agent team with [Claude Code](https://claude.com/claude-code)"])
        number = self.app.publish(self.state["commit"], self.state["branch"],
                                  f"{self.key}: {self.state['title']}", body, self.state["pr"])
        self.state.save(pr=number)
        return self.app.github_errors(number, self.state["commit"])

    def phone_test(self, plan: dict, forms: dict) -> str:
        deploy = forms.get("reviewer", {}).get("deploy", "none")
        server = "" if deploy == "none" else (
            f"\n\nThis changes the server. Run the deploy command from CLAUDE.md {deploy}, then update "
            "deployed_server in settings.toml.")
        steps = forms.get("qa", {}).get("phone_test") or plan["checks"]
        return (f"Ready for a phone test: https://github.com/evince55/Aria/pull/{self.state['pr']}\n\n"
                f"Build from {self.app.repo.relative_to(Path.home()) if self.app.repo.is_relative_to(Path.home()) else self.app.repo}"
                f" and try:\n{bullets(steps)}{server}\n\nMerge the pull request to accept it. If something is wrong, "
                f"comment here and move the ticket to Ready.\n\nCost so far: ${self.state['cost']:.2f}")

    def finish(self, stage: str, text: str) -> None:
        self.state.save(ending=[stage, text])           # so a crash in here repeats this and nothing else
        self.say("result", text)
        if stage == "ready":
            self.app.set_test_address()
        self.team.tickets.move(self.key, "Needs You")
        self.state.save(stage=stage, ending=None)
        self.team.notify(f"{self.key}: {'ready for a phone test' if stage == 'ready' else 'needs your answer'}")

    def run(self) -> None:
        if self.state["ending"]:
            return self.finish(*self.state["ending"])
        try:
            self.build()
        except Stop as stop:
            self.finish("question", f"Runner: {stop}\n\nTo go on, comment here and move the ticket to Ready."
                                    f"\n\nCost so far: ${self.state['cost']:.2f}")


class Team:
    def __init__(self, home: Path, config: dict, settings: dict, tickets, ask=agents.ask, make_app=None,
                 ledger: Path = schema.LEDGER_DEFAULT, load=agents.load):
        self.home, self.config, self.settings, self.tickets = home, config, settings, tickets
        self.ask, self.ledger = ask, ledger
        self.make_app = make_app or (lambda folder: Aria(folder, settings, config))
        self.agents = {name: load(name) for name in ["pm", *config["steps"], *config["checks"]]}
        for who in self.agents.values():
            if who.model not in pricing.PRICING:
                raise Paused(f"{who.model} ({who.name}) has no price in telemetry/pricing.py")

    def schema(self, name: str) -> dict:
        fixers = [n for n in self.config["steps"] if self.agents[n].edits] + ["qa"]
        return agents.form_schema(name, self.config["steps"], fixers)

    def log(self, job: Job, name: str, answer) -> None:
        """One ledger entry per model. The random ID keeps a retry from looking like a duplicate."""
        events = []
        for model, used in answer.models.items():
            model = re.sub(r"\[.*\]$", "", model)
            tokens = {"input_tokens": used.get("inputTokens", 0), "output_tokens": used.get("outputTokens", 0),
                      "cache_write_tokens": used.get("cacheCreationInputTokens", 0),
                      "cache_read_tokens": used.get("cacheReadInputTokens", 0)}
            events.append(schema.make_usage_event(
                harness="aria-team", session_id=answer.session, msg_id=f"{job.key}/{name}/{uuid.uuid4()}",
                model=model, imputed_usd=pricing.imputed_usd(model, **tokens), cwd=str(job.folder),
                git_branch=job.state["branch"], task_text=f"{job.key} {name}", **tokens))
        schema.append_events(events, ledger=self.ledger)

    def notify(self, text: str) -> None:
        print(text, flush=True)
        subprocess.run(["osascript", "-e", "on run argv", "-e",
                        'display notification (item 1 of argv) with title "Aria team"', "-e", "end run", text],
                       check=False, capture_output=True)

    def jobs(self) -> list[Job]:
        return [Job(self, path.parent.name) for path in sorted(self.home.glob("*/state.json"))]

    def sweep(self) -> None:
        """Notice pull requests the owner merged or closed since the last run."""
        for job in self.jobs():
            if job.state["pr"] and job.state["stage"] in ("ready", "question"):
                result = job.app.pull(job.state["pr"])["state"]
                if result != "OPEN":
                    merged = result == "MERGED"
                    self.tickets.move(job.key, "Done" if merged else "Backlog")
                    job.app.delete()
                    job.state.save(stage="merged" if merged else "dropped", commit="", branch="", pr=None)
                    print(f"{job.key}: pull request {result.lower()}")

    def next_job(self) -> Job | None:
        for job in self.jobs():
            if job.state["stage"] == "working":
                if self.tickets.read(job.key)["status"] in ("In Progress", "Ready"):
                    return job
                job.state.save(stage="question")       # the owner took it off the team's list
        for key in self.tickets.ready():
            if self.tickets.read(key)["status"] == "Ready":      # Jira's search can be out of date
                return Job(self, key)
        return None

    def run_once(self) -> None:
        self.sweep()
        job = self.next_job()
        if job:
            job.run()
        else:
            print("Nothing is in Ready.")


def report(home: Path) -> str:
    """The scorecard. A clean ticket was merged without being sent back, and no bug turned up later."""
    lines = [f"{'ticket':<10}{'cost':>8}{'fixes':>7}  result"]
    for path in sorted(home.glob("*/state.json")):
        state = State(path.parent)
        result = state["stage"]
        if result == "merged":
            result = "missed a bug" if state["miss"] else "sent back" if state["sent_back"] else "clean"
        lines.append(f"{path.parent.name:<10}{state['cost']:>8.2f}{state['rounds']:>7}  {result}")
    return "\n".join(lines)


def ready_to_run(settings: dict) -> None:
    """Fail early, before a ticket is touched, and keep the Mac awake. (Closing the lid still wins.)"""
    subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    if not json.loads(sh(["claude", "auth", "status"], check=False).stdout or "{}").get("loggedIn"):
        raise Paused("Claude is signed out. Run: claude auth login")
    if sh(["gh", "auth", "status"], check=False).returncode:
        raise Paused("GitHub is signed out. Run: gh auth login")
    if f"{settings['simulator']} (" not in sh(["xcrun", "simctl", "list", "devices", "available"]).stdout:
        raise Paused(f"There is no simulator named {settings['simulator']}")


def main(args: list) -> int:
    HOME.mkdir(exist_ok=True)
    if args == ["report"]:
        print(report(HOME))
        return 0
    lock = open(HOME / "lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("The team is already running.")
        return 1
    try:
        from team.tickets import Jira
        settings = tomllib.loads((HOME / "settings.toml").read_text())
        config = tomllib.loads((Path(__file__).parent / "team.toml").read_text())
        tickets = Jira(settings)
        settings["private"] = [tickets.secret]
        ready_to_run(settings)
        Team(HOME, config, settings, tickets).run_once()
    except Paused as pause:
        print(f"Paused: {pause}\nRun the same command again to go on.")
        subprocess.run(["osascript", "-e", 'display notification "The team is paused" with title "Aria team"'],
                       check=False, capture_output=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
