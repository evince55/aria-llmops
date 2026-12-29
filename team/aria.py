"""Everything the team knows about Aria: its repo, folders, tests, simulator and pull requests."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatch
from pathlib import Path

from team import fake_server
from team.shell import Paused, Stop, clean_env, sh

GITHUB = "evince55/Aria"
CHECKOUT = Path.home() / "MusicAppIOS/Aria_Music_Browser"      # the owner's own copy: only looked at
APP = "com.evince55.aria"
PLIST = "Aria---Music-Browser-Info.plist"
PLACEHOLDER = "192.0.2.1"
SONGS = ["Sample One", "Sample Two", "Sample Three"]
SECRETS = [
    r"sk-ant-[\w-]{10,}", r"gh[opsur]_\w{20,}", r"github_pat_\w{20,}", r"ATATT[\w=-]{20,}",
    r"AKIA[0-9A-Z]{16}", r"-----BEGIN [A-Z ]*PRIVATE KEY", r"ARIA_API_KEY\W{1,12}[0-9a-f]{32,}",
    r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b",      # Tailscale addresses
]


class Aria:
    def __init__(self, folder: Path, settings: dict, config: dict, source: str = ""):
        self.folder, self.repo = folder, folder / "repo"
        self.settings, self.config = settings, config
        self.source = source or f"https://github.com/{GITHUB}.git"
        private = [settings["test_address"], settings["jira_email"], *settings.get("private", [])]
        self.private = re.compile("|".join([f"(?i:{re.escape(p)})" for p in private if p] + SECRETS))

    # --- the clone -------------------------------------------------------------------------------

    def git(self, *args, check=True) -> str:
        done = sh(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=self.repo, check=check)
        return done.stdout.strip()

    def clone(self, branch: str, start: str) -> None:
        if not self.repo.exists():
            half = self.folder / "repo.part"
            shutil.rmtree(half, ignore_errors=True)
            sh(["git", "clone", "-q", self.source, half], minutes=15)
            half.rename(self.repo)
        self.git("fetch", "-q", "origin")
        self.git("checkout", "-q", "-f", "-B", branch, "--no-track", start)

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def reset(self, commit: str) -> None:
        """Back to a finished step: no half-done edits, no build leftovers."""
        self.git("update-index", "--no-assume-unchanged", PLIST, check=False)
        self.git("reset", "-q", "--hard", commit)       # also ends a half-done merge
        self.git("clean", "-qffdx")

    def tidy(self) -> None:
        """Remove files that git ignores, such as Xcode's, so they can't be mistaken for an agent's."""
        self.git("clean", "-qffdX")

    def tree(self) -> str:
        """An ID for the exact content of the files, committed or not."""
        self.git("add", "-A")
        return self.git("write-tree")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        if sh(["git", "diff", "--cached", "--quiet"], cwd=self.repo, check=False).returncode:
            self.git("commit", "-q", "-m", self.redact(message))
        return self.head()

    def update(self, branch: str) -> None:
        """Take in new commits on the branch, then the latest main."""
        self.git("fetch", "-q", "--prune", "origin")
        for ref in (f"origin/{branch}", "origin/main"):
            if not self.git("rev-parse", "-q", "--verify", ref, check=False):
                continue
            merge = sh(["git", "-c", "core.hooksPath=/dev/null", "merge", "-q", "--no-edit", ref],
                       cwd=self.repo, check=False)
            if merge.returncode:
                files = self.git("diff", "--name-only", "--diff-filter=U", check=False).split()
                self.git("merge", "--abort", check=False)
                raise Stop(f"This change conflicts with {ref} in: {', '.join(files) or merge.stderr[-300:]}")

    def diff(self, since: str = "") -> str:
        return self.git("diff", f"{since}..HEAD" if since else "origin/main...HEAD")

    def save_deployed_server(self, folder: Path) -> None:
        """The server code testers use now, for the reviewer to compare with."""
        commit = self.settings.get("deployed_server")
        if commit:
            folder.mkdir(exist_ok=True)
            for name in ("app.py", "library_index.py"):
                (folder / name).write_text(self.git("show", f"{commit}:backend/{name}"))

    def save_owner_changes(self, commit: str, patch: Path) -> bool:
        """The owner may have edited the clone while testing. Keep that as a patch file."""
        self.git("update-index", "--no-assume-unchanged", PLIST, check=False)
        plist = self.repo / PLIST
        if plist.exists():
            plist.write_text(plist.read_text().replace(self.settings["test_address"], PLACEHOLDER))
        self.git("add", "-A")
        changes = sh(["git", "diff", "--cached", "--binary", commit], cwd=self.repo).stdout
        if changes:
            patch.write_text(changes)
        self.reset(commit)
        return bool(changes)

    def set_test_address(self) -> None:
        """Point the clone at the owner's server, and hide that edit from git."""
        plist = self.repo / PLIST
        plist.write_text(plist.read_text().replace(PLACEHOLDER, self.settings["test_address"]))
        self.git("update-index", "--assume-unchanged", PLIST)

    def delete(self) -> None:
        for name in ("repo", "old", "build", "build-old"):
            shutil.rmtree(self.folder / name, ignore_errors=True)

    # --- checks ----------------------------------------------------------------------------------

    def outside(self, allowed: list, protected: list) -> list[str]:
        """Changed files an agent was not allowed to touch, including ones git ignores."""
        out = sh(["git", "status", "--porcelain", "-z", "--no-renames", "--ignored",
                  "--untracked-files=all"], cwd=self.repo).stdout
        files = [entry[3:] for entry in out.split("\0") if entry]
        return [f for f in files if not any(f.startswith(folder) for folder in allowed)
                or any(fnmatch(f, pattern.replace("**/", "*")) for pattern in protected)]

    def redact(self, text: str) -> str:
        return self.private.sub("[removed]", text)

    def leaks(self) -> bool:
        """Is anything private in the lines or commit messages this branch adds?"""
        added = [line for line in self.diff().splitlines() if line.startswith("+")]
        return bool(self.private.search("\n".join(added) + self.git("log", "--format=%B", "origin/main..HEAD")))

    def owner_checkout(self) -> str:
        """Changes when anything in the owner's normal checkout does."""
        if not CHECKOUT.exists():
            return ""
        parts = [sh(["git", "--no-optional-locks", *args], cwd=CHECKOUT).stdout
                 for args in (["rev-parse", "HEAD"], ["status", "--porcelain"], ["diff", "HEAD"])]
        return hashlib.sha256("".join(parts).encode()).hexdigest()

    # --- unit tests ------------------------------------------------------------------------------

    def suites(self, names: list) -> dict:
        """Run "app" and "server" tests at the same time. Returns the errors of each one that failed."""
        run = {"app": self.app_tests, "server": self.server_tests}
        with ThreadPoolExecutor() as pool:
            results = list(pool.map(lambda name: run[name](), names))
        self.tidy()
        return {name: errors for name, errors in zip(names, results) if errors}

    def xcodebuild(self, action: str, scheme: str, *more, repo: Path | None = None, build="build") -> str:
        """Returns "" when it worked and ran at least one test, or the errors."""
        repo = repo or self.repo
        try:
            done = sh(["xcodebuild", action, "-project", "Aria.xcodeproj", "-scheme", scheme,
                       "-destination", f"platform=iOS Simulator,name={self.settings['simulator']}",
                       "-derivedDataPath", self.folder / build, "-parallel-testing-enabled", "NO",
                       *more, "CODE_SIGNING_ALLOWED=NO"],
                      cwd=repo, minutes=self.config["test_minutes"], check=False)
        except TimeoutError as error:
            return str(error)
        lines = (done.stdout + done.stderr).replace(f"{repo}/", "").splitlines()
        ran = [int(n) for line in lines for n in re.findall(r"Executed (\d+) tests?", line)]
        skipped = [line for line in lines if " skipped (" in line]
        if done.returncode == 0 and (action == "build-for-testing" or max(ran, default=0) > 0):
            return "" if scheme == "AriaTests" or not skipped else "Skipped tests don't count:\n" + "\n".join(skipped)
        errors = list(dict.fromkeys(line for line in lines if "error:" in line or "Fatal error" in line))
        return "\n".join(errors or lines[-40:])[-6000:] or "xcodebuild ran no tests"

    def app_tests(self) -> str:
        return self.xcodebuild("test", "AriaTests")

    def python(self) -> Path:
        """A Python for the backend tests, rebuilt when the requirements change."""
        needs = b"".join((self.repo / f"backend/requirements{x}.txt").read_bytes() for x in ("", "-dev"))
        venv = self.folder.parent / "python" / hashlib.sha256(needs).hexdigest()[:12]
        if not (venv / "done").exists():
            shutil.rmtree(venv, ignore_errors=True)
            sh(["uv", "venv", "-q", "--python", "3.12", venv], minutes=10)
            sh(["uv", "pip", "install", "-q", "--python", venv / "bin/python",
                "-r", self.repo / "backend/requirements-dev.txt"], minutes=10)
            (venv / "done").touch()
        return venv / "bin/python"

    def server_tests(self) -> str:
        temp = self.folder / "tmp"
        temp.mkdir(exist_ok=True)
        places = {"REPO": self.repo.resolve(), "TMP": temp.resolve(), "SSH": Path.home() / ".ssh",
                  "SETTINGS": Path.home() / "aria-team/settings.toml"}
        sandbox = [part for name, path in places.items() for part in ("-D", f"{name}={path}")]
        try:
            done = sh(["sandbox-exec", "-f", Path(__file__).parent / "sandbox.sb", *sandbox, self.python(),
                       "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"],
                      cwd=self.repo / "backend", minutes=self.config["test_minutes"], check=False,
                      env=clean_env(TMPDIR=str(temp.resolve()), PYTHONDONTWRITEBYTECODE="1"))
        except TimeoutError as error:
            return str(error)
        return "" if done.returncode == 0 else (done.stdout + done.stderr)[-6000:]

    # --- UI tests --------------------------------------------------------------------------------

    def simctl(self, *args, check=True) -> str:
        return sh(["xcrun", "simctl", *args], check=check).stdout.strip()

    def fresh_app(self, build: str) -> str:
        """Install the app into an empty container and add the sample songs. Returns a warning or ""."""
        phone = self.settings["simulator"]
        self.simctl("bootstatus", phone, "-b")
        self.simctl("uninstall", phone, APP, check=False)
        self.simctl("install", phone, self.folder / build / "Build/Products/Debug-iphonesimulator/Aria - Music Browser.app")
        documents = Path(self.simctl("get_app_container", phone, APP, "data")) / "Documents"
        inbox = documents / "AriaLibrary.sampleData"
        for number, song in enumerate(SONGS):
            fake_server.make_song(inbox / f"{song}.wav", 330 + 110 * number)
        self.simctl("launch", phone, APP, "-backend_url_override", f"http://127.0.0.1:{fake_server.PORT}")
        kept = 0
        for _ in range(20):
            time.sleep(0.5)
            kept = len(list((documents / "AriaLibrary").glob("*.wav")))
            if kept == len(SONGS):
                break
        time.sleep(2)                      # the app saves its library half a second after a change
        self.simctl("terminate", phone, APP, check=False)
        shutil.rmtree(inbox)               # or the app would import the songs again at every launch
        return "" if kept == len(SONGS) else (
            f"Before the tests, the app imported {len(SONGS)} sample songs but kept only {kept} of the files. "
            "The app may have a bug that loses imported songs.\n")

    def ui_tests(self, update: bool, shots: Path) -> tuple[bool, str]:
        """Run QA's tests against a fresh app and the fake server. Returns (passed, what happened)."""
        shutil.rmtree(shots, ignore_errors=True)
        shots.mkdir(parents=True)
        errors = self.xcodebuild("build-for-testing", "AriaUITests")
        if errors:
            return False, "The UI tests don't build:\n" + errors
        server = fake_server.start(fake_server.make_song(self.folder / "tmp/stream.m4a"))
        try:
            report = ""
            if update:
                errors = self.update_test(shots)
                report += f"Update test: {errors or 'passed'}\n"
            warning = self.fresh_app("build")
            failed = self.run_ui("everything", shots, "-skip-testing:AriaUITests/UpdateTests")
            report += warning + f"UI tests: {failed or 'passed'}\n"
            return not (errors or warning or failed), report
        finally:
            server.shutdown()
            server.server_close()
            self.tidy()

    def update_test(self, shots: Path) -> str:
        """Fill the version on main with data, install this version over it, and look again."""
        old = self.folder / "old"
        self.git("worktree", "prune")
        if old.exists():
            self.git("worktree", "remove", "--force", old)
        self.git("worktree", "add", "-q", "--detach", old, "origin/main")
        shutil.rmtree(old / "UITests", ignore_errors=True)
        shutil.copytree(self.repo / "UITests", old / "UITests")
        test = "-only-testing:AriaUITests/UpdateTests/"
        return (self.xcodebuild("build-for-testing", "AriaUITests", repo=old, build="build-old")
                or self.fresh_app("build-old")
                or self.run_ui("before-update", shots, test + "testBefore", repo=old, build="build-old")
                or self.run_ui("after-update", shots, test + "testAfter"))

    def run_ui(self, name: str, shots: Path, *only, repo=None, build="build") -> str:
        result = self.folder / "tmp" / f"{name}.xcresult"
        shutil.rmtree(result, ignore_errors=True)
        errors = self.xcodebuild("test-without-building", "AriaUITests", "-resultBundlePath", result,
                                 *only, repo=repo, build=build)
        raw = self.folder / "tmp" / name
        shutil.rmtree(raw, ignore_errors=True)
        sh(["xcrun", "xcresulttool", "export", "attachments", "--path", result, "--output-path", raw], check=False)
        if (raw / "manifest.json").exists():
            for test in json.loads((raw / "manifest.json").read_text()):
                for item in test["attachments"]:
                    if item["exportedFileName"].endswith((".png", ".jpg", ".jpeg")):
                        label = re.sub(r"[^\w.-]+", "-", item["suggestedHumanReadableName"])
                        shutil.copy(raw / item["exportedFileName"], shots / f"{name}-{label}")
        return errors

    # --- GitHub ----------------------------------------------------------------------------------

    def gh(self, *args, stdin="") -> str:
        return sh(["gh", *args, "-R", GITHUB], stdin=stdin).stdout.strip()

    def pull(self, number: int) -> dict:
        return json.loads(self.gh("pr", "view", str(number), "--json",
                                  "number,state,url,headRefName,headRefOid,isCrossRepository,statusCheckRollup"))

    def publish(self, commit: str, branch: str, title: str, body: str, number: int | None) -> int:
        """Push exactly this commit, and open a pull request unless there is one."""
        if branch in ("main", "master"):
            raise Stop("Refusing to push to main.")
        push = sh(["git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
                   "-c", "credential.helper=!gh auth git-credential", "push", "--no-verify", "origin",
                   f"{commit}:refs/heads/{branch}"], cwd=self.repo, check=False)
        if push.returncode:
            raise Stop(f"GitHub refused the push: {push.stderr.strip()[-400:]}")
        if number:
            return number
        found = json.loads(self.gh("pr", "list", "--head", branch, "--state", "open", "--json", "number"))
        if not found:
            self.gh("pr", "create", "--base", "main", "--head", branch,
                    "--title", self.redact(title), "--body-file", "-", stdin=self.redact(body))
            found = json.loads(self.gh("pr", "list", "--head", branch, "--state", "open", "--json", "number"))
        if not found:
            raise Paused("GitHub didn't show the new pull request yet")
        return found[0]["number"]

    def github_errors(self, number: int, commit: str, wait=60) -> str:
        """Wait for GitHub's checks on this commit. Returns "" when they pass, or the failing log."""
        end = time.time() + self.config["github_minutes"] * 60
        while time.time() < end:
            pull = self.pull(number)
            checks = pull["statusCheckRollup"] if pull["headRefOid"] == commit else []
            # Newer checks have a status and a conclusion. Older ones have only a state.
            states = [c.get("conclusion") or c.get("state") or "" for c in checks]
            if checks and all(s not in ("", "PENDING", "EXPECTED") for s in states):
                bad = [c for c, s in zip(checks, states) if s not in ("SUCCESS", "NEUTRAL", "SKIPPED")]
                if not bad:
                    return ""
                run = re.search(r"/runs/(\d+)", bad[0].get("detailsUrl") or "")
                log = self.gh("run", "view", run[1], "--log-failed")[-5000:] if run else ""
                return f"GitHub check failed: {bad[0].get('name') or bad[0].get('context')}\n{log}"
            time.sleep(wait)
        raise Stop(f"GitHub's checks didn't finish in {self.config['github_minutes']} minutes.")
