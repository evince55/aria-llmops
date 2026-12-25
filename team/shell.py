"""Runs commands with a clean environment and a time limit."""
from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path


class Stop(Exception):
    """The ticket can't go on without the owner. The message goes to Jira."""


class Paused(Exception):
    """Something outside the ticket failed. The next run repeats the unfinished step."""


def clean_env(**extra: str) -> dict:
    """Only what tools need to start. Leaves out every key and token in the owner's shell."""
    keep = {k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "TMPDIR", "LANG") if k in os.environ}
    path = f"{Path.home()}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    return {**keep, "PATH": path, **extra}


def sh(args, *, cwd=None, minutes=5, check=True, stdin="", env=None) -> subprocess.CompletedProcess:
    """Run a command. On a time-out, stops it and everything it started."""
    args = [str(a) for a in args]
    process = subprocess.Popen(
        args, cwd=cwd, env=env or clean_env(), text=True, errors="replace", start_new_session=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        out, err = process.communicate(stdin, timeout=minutes * 60)
    except BaseException as error:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        if isinstance(error, subprocess.TimeoutExpired):
            raise TimeoutError(f"{args[0]} took longer than {minutes} minutes") from None
        raise
    if check and process.returncode:
        raise Paused(f"`{' '.join(args[:3])}` failed: {(err or out).strip()[-800:]}")
    return subprocess.CompletedProcess(args, process.returncode, out, err)
