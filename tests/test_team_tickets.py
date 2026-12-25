"""How the team talks to Jira."""
import sys

import pytest

if sys.platform == "win32" or sys.version_info < (3, 11):
    pytest.skip("the runner needs macOS or Linux and Python 3.11", allow_module_level=True)

from team import tickets


def test_jira_moves_by_column_name_and_only_when_needed(monkeypatch):
    calls = []
    jira = tickets.Jira.__new__(tickets.Jira)

    def call(method, path, body=None):
        calls.append((method, path, body))
        if path.endswith("/transitions"):
            return {"transitions": [{"id": "3", "to": {"name": "Needs You"}}]}
        if "comment" in path:
            return {"comments": [{"id": "9", "body": "hi"}]}
        return {"fields": {"summary": "T", "description": None, "status": {"name": "Ready"}}}
    jira.call = call
    assert jira.read("ARIA-1") == {"title": "T", "text": "", "status": "Ready", "comments": [("9", "hi")]}
    calls.clear()
    jira.move("ARIA-1", "Ready")
    assert not [c for c in calls if c[0] == "POST"]
    jira.move("ARIA-1", "Needs You")
    assert calls[-1] == ("POST", "/issue/ARIA-1/transitions", {"transition": {"id": "3"}})
