"""Stops a test from starting a child process that could read the developer's file of real values.

A child needs PYTHON_DOTENV_DISABLED=1. The only other way is ON_A_COPY, with the folder of a
temporary copy of the project that the child runs on, holding a file of invented values.

It sees the processes started through `subprocess`, as all the tests do: not `os.system`,
`os.posix_spawn` nor `multiprocessing`.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DISABLED = "PYTHON_DOTENV_DISABLED"
ON_A_COPY = "TESTS_ON_A_COPY"


def _check(event, args):
    if event != "subprocess.Popen":
        return
    env = args[3]
    env = os.environ if env is None else env
    copy = env.get(ON_A_COPY)
    if env.get(DISABLED) == "1" or (copy and not Path(copy).resolve().is_relative_to(ROOT)):
        return
    # Nothing of the environment in the message: it may hold real values.
    raise RuntimeError(f"A child process of the tests needs {DISABLED}=1 (tests.child_processes)")


def install():
    sys.addaudithook(_check)
