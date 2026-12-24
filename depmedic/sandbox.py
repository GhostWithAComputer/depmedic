"""A throwaway copy of the project with its own virtual environment.

Every install and every test run happens in here. Your real project and your
real environment are never used for experiments.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from packaging.utils import canonicalize_name

from . import DepmedicError

SKIP = {"node_modules", "__pycache__", ".tox", ".nox", ".mypy_cache",
        ".pytest_cache", ".ruff_cache", ".depmedic"}
WINDOWS = os.name == "nt"


@dataclass
class Result:
    ok: bool
    code: int
    output: str
    timed_out: bool = False


def _skip(folder: str, names: list[str]) -> list[str]:
    skipped = []
    for name in names:
        path = Path(folder) / name
        if name in SKIP or (path / "pyvenv.cfg").is_file():
            skipped.append(name)
        elif not (path.is_symlink() or path.is_dir() or path.is_file()):
            skipped.append(name)  # sockets and pipes cannot be copied
    return skipped


class Sandbox:
    def __init__(self, project: Path, python: str) -> None:
        self._temp = Path(tempfile.mkdtemp(prefix="depmedic-"))
        self.root = self._temp / "work" / (project.name or "project")
        self._bin = self._temp / "venv" / ("Scripts" if WINDOWS else "bin")
        self.python = str(self._bin / ("python.exe" if WINDOWS else "python"))
        try:
            shutil.copytree(project, self.root, symlinks=True, ignore=_skip)
            self.fresh_env(python)
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> Sandbox:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        shutil.rmtree(self._temp, ignore_errors=True)

    def fresh_env(self, python: str) -> None:
        """Create the virtual environment, or wipe it and start again."""
        self._base = python
        try:
            made = subprocess.run(
                [python, "-m", "venv", "--clear", str(self._temp / "venv")],
                capture_output=True, text=True, errors="replace")
        except OSError as err:
            raise DepmedicError(f"Could not run {python}: {err}") from None
        if made.returncode:
            raise DepmedicError(
                f"Could not create a virtual environment:\n{(made.stdout + made.stderr).strip()}")

    def rebuild_env(self) -> None:
        self.fresh_env(self._base)

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
        env["PATH"] = str(self._bin) + os.pathsep + env.get("PATH", "")
        env["VIRTUAL_ENV"] = str(self._temp / "venv")
        env["PIP_USER"] = "0"
        return env

    def run(self, command: list[str] | str, timeout: float | None = None) -> Result:
        """Run a command inside the copy. A string goes through the shell."""
        process = subprocess.Popen(
            command, shell=isinstance(command, str), cwd=self.root, env=self._env(),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", start_new_session=not WINDOWS)
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._kill(process)
            output, _ = process.communicate()
            return Result(False, -1, output, timed_out=True)
        except BaseException:
            self._kill(process)
            raise
        return Result(process.returncode == 0, process.returncode, output)

    @staticmethod
    def _kill(process: subprocess.Popen) -> None:
        """Stop the command and everything it started."""
        if WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                           capture_output=True)
            return
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def pip(self, *args: str) -> Result:
        return self.run([self.python, "-m", "pip", "--disable-pip-version-check",
                         "--no-input", *args])

    def installed(self) -> dict[str, str]:
        result = self.pip("list", "--format=json")
        start = result.output.find("[{")
        if not result.ok or start < 0:
            raise DepmedicError(f"pip list failed:\n{result.output.strip()}")
        packages, _ = json.JSONDecoder().raw_decode(result.output[start:])
        return {canonicalize_name(p["name"]): p["version"] for p in packages}

    def restore(self, before: dict[str, str]) -> None:
        """Put the environment back to an earlier list of packages."""
        now = self.installed()
        extra = [name for name in now if name not in before]
        moved = [f"{n}=={v}" for n, v in before.items() if now.get(n) != v]
        steps = []
        if extra:
            steps.append(("uninstall", "-y", *extra))
        if moved:
            steps.append(("install", "--no-deps", *moved))
        for step in steps:
            result = self.pip(*step)
            if not result.ok:
                raise DepmedicError(f"Rolling back failed:\n{result.output.strip()[-1500:]}")

    def versions(self, name: str, index_args: list[str]) -> list[str]:
        """Stable releases that this Python can install, or [] if unknown."""
        result = self.pip("index", "versions", name, *index_args)
        match = re.search(r"^Available versions: (.+)$", result.output, re.M)
        return [v.strip() for v in match[1].split(",")] if result.ok and match else []
