"""
Work on something a person sent, in a process of its own that ends at a time limit.

A thread cannot be stopped inside one long calculation, and it holds up every other
request of the server meanwhile. So the work runs in a new Python that knows nothing of
this one: no Django, no settings, no environment, no database connection. It is not a copy
of this process: copying a server that has threads can lock up.

The script gets its order on the standard input and answers with JSON on the standard
output. It limits itself with ``process_limits.py`` before it touches what was sent.
"""

import json
import os
import shutil
import signal
import subprocess
import sys

# Time for the process to start, on top of the time for the work.
START_SECONDS = 10

# The signals that end a process at its time limit.
_TIME_IS_UP = {
    int(getattr(signal, name))
    for name in ("SIGALRM", "SIGXCPU")
    if hasattr(signal, name)
}


class ProcessTooSlow(Exception):
    """The time was up."""


class ProcessNotStarted(Exception):
    """There is no Python to start, or the system did not start it."""


class ProcessStopped(Exception):
    """The process ended without an answer; ``code`` is how it ended."""

    def __init__(self, code):
        super().__init__(f"ended with code {code}")
        self.code = code


def python_program():
    """The Python to start. Some servers are a program of their own that embeds it."""
    names = ("python3", "python")
    if os.path.basename(sys.executable or "").lower().startswith("python"):
        return sys.executable
    folder = "Scripts" if os.name == "nt" else "bin"
    for name in names:
        found = shutil.which(name, path=os.path.join(sys.prefix, folder))
        if found:
            return found
    return next(filter(None, map(shutil.which, names)), None)


def run_limited(script, order, seconds):
    """The answer of ``script`` to the bytes ``order``."""
    python = python_program()
    if not python:
        raise ProcessNotStarted("No Python was found.")
    try:
        done = subprocess.run(
            # Isolated, and without the packages of the server.
            [python, "-I", "-S", script],
            input=order,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            # Windows cannot start a program without its own folder.
            env={k: os.environ[k] for k in ("SYSTEMROOT",) if k in os.environ},
            timeout=seconds + START_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ProcessTooSlow from None
    except OSError as exc:
        raise ProcessNotStarted(str(exc)) from exc
    if -done.returncode in _TIME_IS_UP:
        raise ProcessTooSlow
    try:
        return json.loads(done.stdout)
    except ValueError:
        raise ProcessStopped(done.returncode) from None
