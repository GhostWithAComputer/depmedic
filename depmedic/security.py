"""Look up known security holes, using the data PyPI publishes per release."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

PYPI = "https://pypi.org/pypi"


@dataclass(frozen=True)
class Hole:
    id: str
    fixed_in: tuple[str, ...]


@dataclass
class Audit:
    holes: dict[str, list[Hole]] = field(default_factory=dict)
    unchecked: list[str] = field(default_factory=list)  # never report these as safe


def parse(advisories: list[dict]) -> list[Hole]:
    """Merge advisories that describe the same hole under different IDs."""
    groups: list[tuple[set[str], set[str]]] = []
    for advisory in advisories:
        if advisory.get("withdrawn"):
            continue
        ids = {advisory["id"], *(advisory.get("aliases") or [])}
        fixed = set(advisory.get("fixed_in") or [])
        for group in [g for g in groups if g[0] & ids]:
            groups.remove(group)
            ids |= group[0]
            fixed |= group[1]
        groups.append((ids, fixed))
    holes = [Hole(min(ids, key=lambda i: (not i.startswith("CVE"), i)), tuple(sorted(fixed)))
             for ids, fixed in groups]
    return sorted(holes, key=lambda h: h.id)


def lookup(name: str, version: str) -> list[Hole] | None:
    """Holes in one release, or None when PyPI could not tell us."""
    url = f"{PYPI}/{urllib.parse.quote(name)}/{urllib.parse.quote(version)}/json"
    try:
        with urllib.request.urlopen(url, timeout=20) as response:
            return parse(json.load(response).get("vulnerabilities") or [])
    except (OSError, ValueError):  # offline, not on PyPI, or a broken reply
        return None


def audit(packages: dict[str, str]) -> Audit:
    result = Audit()
    with ThreadPoolExecutor(8) as pool:
        for name, holes in zip(packages, pool.map(lookup, packages, packages.values())):
            if holes is None:
                result.unchecked.append(name)
            elif holes:
                result.holes[name] = holes
    return result
