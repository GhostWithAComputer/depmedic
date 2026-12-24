from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import DepmedicError, __version__, pins, security, undo
from .doctor import LEVELS, Doctor, Outcome, find_updates
from .sandbox import Sandbox


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="depmedic",
        description="Update your Python dependencies one at a time, run your tests "
                    "after each, and keep only what passes.")
    parser.add_argument("path", nargs="?", default=".", type=Path,
                        help="project folder (default: this folder)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true",
                      help="only list outdated and risky packages")
    mode.add_argument("--dry-run", action="store_true",
                      help="do the full run but leave your files alone")
    mode.add_argument("--undo", action="store_true", help="take back the last run")
    parser.add_argument("--test", metavar="COMMAND",
                        help="how to test your project (default: pytest)")
    parser.add_argument("--level", choices=LEVELS, default="major",
                        help="biggest version jump to allow (default: major)")
    parser.add_argument("--only", metavar="NAMES", help="comma-separated packages to update")
    parser.add_argument("--skip", metavar="NAMES", help="comma-separated packages to leave alone")
    parser.add_argument("-r", dest="files", action="append", metavar="FILE",
                        help="dependency file to use, can be repeated (default: find them)")
    parser.add_argument("--python", help="Python to test with (default: the project's own venv)")
    parser.add_argument("--timeout", type=float, default=600, metavar="SECONDS",
                        help="time limit for each test run (default: 600)")
    parser.add_argument("--version", action="version", version=f"depmedic {__version__}")
    return parser


def find_python(root: Path) -> str:
    for folder in (".venv", "venv"):
        for inner in ("bin/python", "Scripts/python.exe"):
            if (root / folder / inner).is_file():
                return str(root / folder / inner)
    return sys.executable


def has_tests(root: Path) -> bool:
    """Look for files that pytest would pick up."""
    skipped = {"node_modules", "site-packages"}
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in skipped
                   and not (Path(folder) / d / "pyvenv.cfg").is_file()]
        if any(n.endswith("_test.py") or (n.startswith("test_") and n.endswith(".py"))
               for n in names):
            return True
    return False


def split_names(text: str | None, known: dict[str, str]) -> set[str]:
    names = {pins.canonicalize_name(n.strip()) for n in (text or "").split(",") if n.strip()}
    unknown = sorted(names - set(known))
    if unknown:
        raise DepmedicError(f"Not pinned in this project: {', '.join(unknown)}")
    return names


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def describe_holes(holes: list[security.Hole]) -> str:
    ids = ", ".join(h.id for h in holes[:3]) + (", ..." if len(holes) > 3 else "")
    return f"{plural(len(holes), 'known security hole')} ({ids})"


def print_check(current: dict[str, str], updates: dict[str, list[str]],
                audit: security.Audit) -> None:
    names = [n for n in current if n in updates or n in audit.holes]
    names.sort(key=lambda n: (n not in audit.holes, n))
    for name in names:
        arrow = f" -> {updates[name][0]}" if name in updates else " (no newer version)"
        risk = f"  {describe_holes(audit.holes[name])}" if name in audit.holes else ""
        print(f"{name} {current[name]}{arrow}{risk}")
    print(f"{chr(10) if names else ''}{plural(len(current), 'pinned package')}, "
          f"{len(updates)} outdated, {len(audit.holes)} with known security holes.")


def print_unchecked(audit: security.Audit, unknown: list[str]) -> None:
    if audit.unchecked:
        print(f"Security not checked, no answer from PyPI: {', '.join(sorted(audit.unchecked))}")
    if unknown:
        print(f"Could not look up newer versions: {', '.join(sorted(unknown))}")


def print_summary(outcomes: list[Outcome], before: security.Audit,
                  after: security.Audit) -> None:
    print("\nResults")
    for o in outcomes:
        if o.new:
            closed = len(before.holes.get(o.name, [])) - len(after.holes.get(o.name, []))
            known = o.name not in before.unchecked + after.unchecked
            fixed = f", closes {plural(closed, 'security hole')}" if known and closed > 0 else ""
            print(f"  updated  {o.name} {o.old} -> {o.new}{fixed}")
            for name, (old, new) in o.partners.items():
                print(f"           {name} {old} -> {new} (they move together)")
            if o.failed:
                print(f"           {o.failed[0].version} did not work: {o.failed[0].reason}")
        elif o.failed:
            print(f"  kept     {o.name} {o.old}")
            print(f"           {o.failed[0].version} did not work: {o.failed[0].reason}")
    for name, holes in sorted(after.holes.items()):
        print(f"  WARNING  {name} still has {describe_holes(holes)}")


def run(args: argparse.Namespace) -> int:
    root = args.path.resolve()
    if not root.is_dir():
        raise DepmedicError(f"No such folder: {args.path}")
    if args.undo:
        print(f"Put back: {', '.join(undo.undo(root))}")
        return 0

    deps = pins.load(root, args.files)
    current = deps.pins()
    if not current:
        raise DepmedicError("No exact pins (like flask==3.0.0) found, so there is nothing to update")
    only, skip = split_names(args.only, current), split_names(args.skip, current)
    if not (args.check or args.test or has_tests(root)):
        raise DepmedicError(
            "No tests found, and without them depmedic cannot tell whether an update "
            "breaks something. Give it any command that fails when your project is "
            'broken, like: depmedic --test "python -c \'import myapp\'"')

    print(f"Checking {plural(len(current), 'pinned package')}...", flush=True)
    with Sandbox(root, args.python or find_python(root)) as box:
        before = security.audit(current)
        updates, unknown = find_updates(box, deps, current, before, args.level)
        updates = {n: v for n, v in updates.items() if n not in skip and (not only or n in only)}
        if args.check:
            print_check(current, updates, before)
            print_unchecked(before, unknown)
            return 1 if before.holes else 0
        if not updates:
            print("Nothing to update.")
            for name, holes in before.holes.items():
                print(f"WARNING: {name} {current[name]} has {describe_holes(holes)}")
            print_unchecked(before, unknown)
            return 0

        doctor = Doctor(box, deps, args.test or [box.python, "-m", "pytest", "-q"],
                        args.timeout, args.level, () if args.test else ("pytest",),
                        locked=skip,
                        say=lambda text: print(text, flush=True))
        doctor.baseline()
        outcomes = doctor.treat(updates)
        contents = doctor.new_contents()
        if contents:
            doctor.final_check()
        after = security.audit({**box.installed(), **doctor.pins})

    print_summary(outcomes, before, after)
    print_unchecked(after, unknown)
    if not contents:
        print("\nNo update passed, so nothing was changed.")
    elif args.dry_run:
        print(f"\nDry run, so nothing was changed. Would update: {', '.join(contents)}")
    else:
        undo.apply(root, {f.path.as_posix(): f.original for f in deps.files}, contents)
        print(f"\nUpdated {', '.join(contents)}. Take it back with: depmedic --undo")
        print("Your own environment still has the old versions until you reinstall.")
    return 0


def main(argv: list[str] | None = None) -> int:
    try:
        return run(build_parser().parse_args(argv))
    except DepmedicError as err:
        print(f"depmedic: {err}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped. Your project was not changed.", file=sys.stderr)
        return 130
