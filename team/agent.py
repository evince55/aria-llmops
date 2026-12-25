"""Runs one agent: a headless Claude with no shell, that can edit only the folders its file names."""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from team.shell import clean_env, sh

HERE = Path(__file__).parent
TEXT = {"type": "string"}
LINES = {"type": "array", "items": TEXT}


@dataclass
class Agent:
    name: str
    model: str
    budget_usd: float
    prompt: str
    edits: list = field(default_factory=list)


@dataclass
class Answer:
    form: dict
    cost: float
    models: dict            # tokens per model, for the ledger
    session: str
    error: str = ""         # "", "budget", or what went wrong


def load(name: str, folder: Path = HERE / "agents") -> Agent:
    """Read agents/<name>.md: settings between two --- lines, then the instructions."""
    _, settings, prompt = (folder / f"{name}.md").read_text(encoding="utf-8").split("---\n", 2)
    values = dict(line.split(":", 1) for line in settings.strip().splitlines())
    edits = [part.strip() for part in values.get("edits", "").split(",") if part.strip()]
    return Agent(name, values["model"].strip(), float(values["budget_usd"]), prompt.strip(), edits)


def form_schema(name: str, steps: list, fixers: list) -> dict:
    """The form every agent fills in. Three roles have a few more fields."""
    fields = {
        "status": {"enum": ["done", "blocked"]},
        "summary": TEXT,
        "details": TEXT,
        "findings": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["file", "problem", "blocks", "fixer"],
            "properties": {"file": TEXT, "problem": TEXT, "blocks": {"type": "boolean"},
                           "fixer": {"enum": fixers}}}},
    }
    extra = {
        "pm": {"steps": {"type": "array", "items": {"enum": steps}}, "checks": LINES, "followups": LINES},
        "qa": {"update_test": {"type": "boolean"}, "phone_test": LINES},
        "reviewer": {"deploy": {"enum": ["none", "before merge", "after merge"]}},
    }.get(name, {})
    fields.update(extra)
    return {"type": "object", "additionalProperties": False,
            "required": list(fields), "properties": fields}


def command(agent: Agent, schema: dict, repo: Path, folder: Path, protected: list,
            budget: float, session: str) -> list:
    tools = "Read,Grep,Glob" + (",Edit,Write" if agent.edits else "")
    system = (HERE / "conventions.md").read_text(encoding="utf-8") + "\n\n" + agent.prompt
    args = ["claude", "-p", "--safe-mode", "--strict-mcp-config", "--output-format", "json",
            "--model", agent.model, "--json-schema", json.dumps(schema),
            "--append-system-prompt", system, "--max-budget-usd", f"{budget:.2f}",
            "--session-id", session, "--permission-mode", "dontAsk",
            "--tools", tools, "--add-dir", str(folder)]
    # Two slashes mean an absolute path. Edit rules cover the Write tool too.
    if agent.edits:
        args += ["--allowedTools", *(f"Edit(/{repo}/{part}**)" for part in agent.edits)]
    if agent.edits and protected:
        args += ["--disallowedTools", *(f"Edit(/{repo}/{part})" for part in protected)]
    return args


def ask(agent: Agent, task: str, schema: dict, repo: Path, folder: Path, protected: list,
        budget: float, minutes: float) -> Answer:
    """Run the agent once. Never raises for a failed run, so its cost is always counted."""
    session = str(uuid.uuid4())
    args = command(agent, schema, repo, folder, protected, budget, session)
    # Without the second setting, Claude is told the owner's git name. It is always told the email
    # address of the Claude account, so the runner checks that no agent repeats it.
    env = clean_env(CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS="1",
                    FORCE_PROMPT_CACHING_5M="1")        # an hour costs more, and no run needs it
    try:
        # The task goes in through stdin, because --add-dir and the tool lists take every word after them.
        done = sh(args, cwd=repo, minutes=minutes, check=False, stdin=task, env=env)
    except TimeoutError as error:
        return Answer({}, budget, {}, session, str(error))     # cost unknown, so assume the worst
    try:
        result = json.loads(done.stdout)
        cost = float(result["total_cost_usd"])
    except (ValueError, KeyError, TypeError):
        return Answer({}, budget, {}, session, (done.stderr or done.stdout).strip()[-500:] or "no answer")
    answer = Answer(result.get("structured_output") or {}, cost, result.get("modelUsage") or {}, session)
    if "budget" in result.get("subtype", ""):
        answer.error = "budget"
    elif result.get("is_error") or done.returncode or not answer.form:
        answer.error = str(result.get("result") or result.get("subtype") or "no form")[:500]
    return answer
