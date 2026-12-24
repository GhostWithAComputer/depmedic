"""Turn pip and test output into one plain sentence about what went wrong."""
from __future__ import annotations

import re

from packaging.utils import canonicalize_name

from .sandbox import Result

HINTS = [
    (r"ImportError: cannot import name '([^']+)' from '([^']+)'",
     r"'\1' is no longer available from '\2'"),
    (r"ModuleNotFoundError: No module named '([^']+)'", r"the module '\1' is gone"),
    (r"AttributeError: module '([^']+)' has no attribute '([^']+)'",
     r"'\1.\2' no longer exists"),
    (r"AttributeError: (?:type object )?'([^']+)' (?:object )?has no attribute '([^']+)'",
     r"'\1' no longer has '\2'"),
    (r"TypeError: (\S+)\(\) got an unexpected keyword argument '([^']+)'",
     r"\1() no longer accepts '\2'"),
    (r"TypeError: (\S+)\(\) missing \d+ required [^:]*: (.+)", r"\1() now also needs \2"),
]


def _shorten(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 3] + "..."


def test_failure(result: Result) -> str:
    if result.timed_out:
        return "the tests ran past the time limit"
    for pattern, plain in HINTS:
        match = re.search(pattern, result.output)
        if match:
            return _shorten(match.expand(plain))
    lines = [line.strip() for line in result.output.splitlines() if line.strip()]
    errors = [line[2:].strip() for line in lines if line.startswith("E  ")]
    errors += [line for line in lines if re.match(r"\w*(Error|Exception)\b", line)]
    return _shorten((errors or lines[-1:] or [f"exit code {result.code}"])[0])


def is_conflict(result: Result) -> bool:
    return "ResolutionImpossible" in result.output or "conflicting dependencies" in result.output


def conflict_names(result: Result) -> set[str]:
    """Packages that pip named while describing a version conflict."""
    pattern = r"^\s+(?:The user requested (?:\(constraint\) )?)?([A-Za-z0-9][\w.-]*)"
    return {canonicalize_name(n) for n in re.findall(pattern, result.output, re.M)}


def install_failure(result: Result) -> str:
    if is_conflict(result):
        demands = re.findall(r"^\s+(\S+(?: \S+)? depends on .+)$", result.output, re.M)
        return _shorten("it clashes with another package"
                        + (f" ({demands[0].strip()})" if demands else ""))
    errors = re.findall(r"^\s*(?:ERROR|error): (.+)$", result.output, re.M)
    return _shorten("it would not install: " + (errors[-1] if errors else "pip failed"))
