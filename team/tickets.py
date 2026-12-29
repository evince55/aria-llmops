"""The only file that knows about Jira. To use another ticket system, rewrite these five functions."""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request

from team.shell import Paused, sh


class Jira:
    def __init__(self, settings: dict):
        self.base = settings["jira_api"].rstrip("/") + "/rest/api/2"
        self.project = settings["jira_project"]
        token = sh(["security", "find-generic-password", "-a", "aria-agents",
                    "-s", "jira-api-token", "-w"]).stdout.strip()
        self.secret = token
        login = base64.b64encode(f"{settings['jira_email']}:{token}".encode()).decode()
        self.headers = {"Authorization": f"Basic {login}", "Accept": "application/json",
                        "Content-Type": "application/json"}

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data, self.headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=30) as reply:
                return json.loads(reply.read() or b"{}")
        except urllib.error.HTTPError as error:
            raise Paused(f"Jira refused {method} {path.split('?')[0]}: {error.code}") from None
        except OSError as error:
            raise Paused(f"Can't reach Jira: {error}") from None

    def ready(self) -> list[str]:
        """Tickets in Ready, top of the column first. Can lag, so check with read() before starting."""
        found = self.call("POST", "/search/jql", {
            "jql": f'project = "{self.project}" AND status = "Ready" ORDER BY Rank ASC',
            "fields": ["summary"], "maxResults": 20})
        return [issue["key"] for issue in found["issues"]]

    def read(self, key: str) -> dict:
        """Title, text, status, and every comment as (id, text)."""
        fields = self.call("GET", f"/issue/{key}?fields=summary,description,status")["fields"]
        comments = self.call("GET", f"/issue/{key}/comment?orderBy=created&maxResults=1000")["comments"]
        return {"title": fields["summary"], "text": fields["description"] or "",
                "status": fields["status"]["name"],
                "comments": [(comment["id"], comment["body"]) for comment in comments]}

    def move(self, key: str, column: str) -> None:
        if self.read(key)["status"] == column:
            return
        for move in self.call("GET", f"/issue/{key}/transitions")["transitions"]:
            if move["to"]["name"] == column:
                self.call("POST", f"/issue/{key}/transitions", {"transition": {"id": move["id"]}})
                return
        raise Paused(f"Jira has no way to move {key} to {column}")

    def comment(self, key: str, text: str) -> str:
        return self.call("POST", f"/issue/{key}/comment", {"body": text[:30000]})["id"]

    def draft(self, title: str, text: str) -> str:
        """New tickets land in Backlog, the first column."""
        return self.call("POST", "/issue", {"fields": {
            "project": {"key": self.project}, "issuetype": {"name": "Task"},
            "summary": title.replace("\n", " ")[:200], "description": text}})["key"]
