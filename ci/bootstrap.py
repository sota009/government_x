"""Prepare this clone for the local checks: python3 -m ci.bootstrap

Creates <clone>/.venv with the interpreter that runs this command and installs
exactly the versions in ci/requirements-ci.txt (the file GitHub Actions
installs from). Everything stays inside the clone; no global or home-directory
setting is touched. Safe to run again. Needs network access to the package
index the first time.
"""
from __future__ import annotations

import os
import subprocess
import sys
import venv
from pathlib import Path

from . import policy as policy_mod
from .common import repo_root


def venv_python(venv_dir: Path) -> Path:
    return venv_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def main() -> int:
    root = repo_root()
    policy = policy_mod.load(root)
    if sys.version_info[:2] < policy.python:
        print(f"error: Python {policy.python[0]}.{policy.python[1]} or newer is required "
              f"(this is {sys.version_info[0]}.{sys.version_info[1]})", file=sys.stderr)
        return 1
    venv_dir = root / policy.venv
    python = venv_python(venv_dir)
    if not python.is_file():
        print(f"creating {policy.venv}/ ...", flush=True)
        venv.EnvBuilder(with_pip=True).create(venv_dir)
    install = [str(python), "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
               "-r", policy.requirements]
    if subprocess.run(install, cwd=root).returncode != 0:
        print("error: installing the pinned tools failed (see above)", file=sys.stderr)
        return 1
    verify = "import sys; from ci import static_check as s; p = s.toolchain_problems(); " \
             "[print('error:', m, file=sys.stderr) for _, m in p]; sys.exit(1 if p else 0)"
    if subprocess.run([str(python), "-c", verify], cwd=root).returncode != 0:
        return 1
    print(f"ready. run the checks from the repository root with:\n  {policy.check_command}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
