"""The main loop: change one pin, install, test, then keep it or roll it back."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Iterable

from packaging.version import InvalidVersion, Version

from . import DepmedicError, explain
from .pins import Dependencies
from .sandbox import Result, Sandbox
from .security import Audit, Hole

LEVELS = ("patch", "minor", "major")


@dataclass
class Attempt:
    version: str
    reason: str


@dataclass
class Outcome:
    name: str
    old: str
    new: str | None = None  # None means it stayed where it was
    failed: list[Attempt] = field(default_factory=list)
    partners: dict[str, tuple[str, str]] = field(default_factory=dict)


def within(old: str, new: str, level: str) -> bool:
    """Is the jump from old to new no bigger than the allowed level?"""
    a, b = Version(old), Version(new)
    if level == "major":
        return True
    if (a.epoch, a.major) != (b.epoch, b.major):
        return False
    return level == "minor" or a.minor == b.minor


def _versions(texts: Iterable[str]) -> dict[Version, str]:
    """Parse versions, ignoring the odd ones that follow no standard."""
    parsed = {}
    for text in texts:
        try:
            parsed[Version(text)] = text
        except InvalidVersion:
            pass
    return parsed


def candidates(current: str, available: list[str], holes: list[Hole], level: str) -> list[str]:
    """Versions worth trying, newest first.

    The newest one, then the newest without a major jump, then the newest
    bug-fix release, plus the smallest step that closes known security holes.
    """
    now = Version(current)
    newer = {v: text for v, text in _versions(available).items()
             if v > now and not v.is_prerelease and within(current, text, level)}
    if not newer:
        return []
    picks = {max(newer)}
    for smaller in ("minor", "patch"):
        picks.update(sorted(v for v in newer if within(current, newer[v], smaller))[-1:])
    needed = []
    for hole in holes:
        fixes = [v for v in _versions(hole.fixed_in) if v > now]
        if fixes:
            needed.append(min(fixes))
    if needed:
        picks.update(sorted(v for v in newer if v >= max(needed))[:1])
    return [newer[v] for v in sorted(picks, reverse=True)]


def find_updates(box: Sandbox, deps: Dependencies, pins: dict[str, str],
                 audit: Audit, level: str) -> tuple[dict[str, list[str]], list[str]]:
    """Return candidate versions per package, and packages pip knew nothing about."""
    index_args = deps.index_args()
    with ThreadPoolExecutor(8) as pool:
        found = dict(zip(pins, pool.map(lambda n: box.versions(n, index_args), pins)))
    updates = {}
    for name in sorted(pins, key=lambda n: (n not in audit.holes, n)):  # risky first
        picks = candidates(pins[name], found[name], audit.holes.get(name, []), level)
        if picks:
            updates[name] = picks
    return updates, [name for name in pins if not found[name]]


class Doctor:
    def __init__(self, box: Sandbox, deps: Dependencies, test: list[str] | str,
                 timeout: float, level: str = "major", tools: tuple[str, ...] = (),
                 locked: Iterable[str] = (),
                 say: Callable[[str], None] = print) -> None:
        self.box, self.deps, self.test = box, deps, test
        self.timeout, self.level, self.tools, self.say = timeout, level, tools, say
        self.locked = set(locked)  # never move these, not even as partners
        self.pins = deps.pins()  # the best set of versions proven so far

    def _install(self, specs: dict[str, str]) -> Result:
        for file in self.deps.files:
            (self.box.root / file.path).write_bytes(file.render(specs))
        return self.box.pip("install", *self.deps.install_args, *self.tools)

    def _exact(self) -> dict[str, str]:
        return {name: f"=={version}" for name, version in self.pins.items()}

    def _run_tests(self) -> Result:
        return self.box.run(self.test, self.timeout)

    def baseline(self) -> None:
        """Make sure the project is healthy before touching anything."""
        self.say("Installing your current versions in a throwaway copy...")
        result = self._install(self._exact())
        if not result.ok:
            raise DepmedicError(
                "Your current versions do not install, so there is nothing safe to "
                f"compare with:\n{result.output.strip()[-2000:]}")
        started = time.monotonic()
        result = self._run_tests()
        if not result.ok:
            raise DepmedicError(
                "Your tests fail before any update, so depmedic could not tell what "
                "an update breaks. Fix them first, or choose a command with --test.\n"
                f"{result.output.strip()[-2000:]}")
        self.say(f"Tests pass before any changes ({time.monotonic() - started:.1f}s).")

    def treat(self, updates: dict[str, list[str]]) -> list[Outcome]:
        outcomes = []
        for number, (name, versions) in enumerate(updates.items(), 1):
            outcome = Outcome(name, self.pins[name])
            self.say(f"\n[{number}/{len(updates)}] {name} {self.pins[name]}")
            if Version(self.pins[name]) >= Version(versions[0]):
                self.say("  already moved along with another package")
                continue
            for version in versions:
                if Version(version) <= Version(self.pins[name]):
                    break  # another package already pulled it this far
                self._try(outcome, version)
                if outcome.new:
                    break
            outcomes.append(outcome)
        return outcomes

    def _try(self, outcome: Outcome, version: str) -> None:
        """Try one version. On failure the copy ends up exactly as it was."""
        name = outcome.name
        before = self.box.installed()
        proven = dict(self.pins)
        try:
            reason = self._attempt(name, version)
        except DepmedicError as err:
            reason = str(err)
        if reason is None:
            moved = {n: (proven[n], v) for n, v in self.pins.items() if proven[n] != v}
            outcome.new = moved.pop(name)[1]
            outcome.partners = moved
            along = "".join(f", with {n} {new}" for n, (_, new) in moved.items())
            self.say(f"  {version}: passed, keeping it{along}")
            return
        self.pins = proven
        for file in self.deps.files:
            (self.box.root / file.path).write_bytes(file.render(self._exact()))
        self.box.restore(before)
        outcome.failed.append(Attempt(version, reason))
        self.say(f"  {version}: rolled back, {reason}")

    def _attempt(self, name: str, version: str) -> str | None:
        """Install and test one version. Returns the reason when it fails."""
        specs = {**self._exact(), name: f"=={version}"}
        result = self._install(specs)
        partners: set[str] = set()
        while not result.ok and explain.is_conflict(result):
            # Some packages only move together. Let the ones pip complained
            # about float upwards, and pip will pick versions that fit.
            more = (explain.conflict_names(result) & set(self.pins)) - partners - self.locked - {name}
            if not more:
                break
            partners |= more
            specs.update({p: f">={self.pins[p]}" for p in more})
            result = self._install(specs)
        if not result.ok:
            return explain.install_failure(result)
        installed = self.box.installed()
        new_pins = {**self.pins, name: version, **{p: installed[p] for p in partners}}
        for partner in partners:
            if not within(self.pins[partner], new_pins[partner], self.level):
                return f"it needs {partner} {new_pins[partner]}, a bigger jump than you allow"
        tests = self._run_tests()
        if not tests.ok:
            return explain.test_failure(tests)
        self.pins = new_pins
        return None

    def final_check(self) -> None:
        """Reinstall everything from scratch and test once more."""
        self.say("\nFinal check: clean install of the new versions...")
        self.box.rebuild_env()
        result = self._install(self._exact())
        if result.ok:
            result = self._run_tests()
        if not result.ok:
            raise DepmedicError(
                "The new versions passed one by one but not from a clean install, so "
                f"nothing was changed.\n{result.output.strip()[-2000:]}")
        self.say("Clean install passes.")

    def new_contents(self) -> dict[str, bytes]:
        """The dependency files that need rewriting, by path."""
        rendered = [(file, file.render(self._exact())) for file in self.deps.files]
        return {file.path.as_posix(): new for file, new in rendered if new != file.original}
