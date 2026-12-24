"""Read and rewrite exact pins (name==1.2.3) without disturbing the rest of a file."""
from __future__ import annotations

import codecs
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from packaging.markers import InvalidMarker, Marker
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from . import DepmedicError

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

NAME = r"[A-Za-z0-9](?:[\w.-]*[A-Za-z0-9])?"
PIN = rf"(?P<head>(?P<name>{NAME})\s*(?:\[[^\]\n]*\])?\s*)(?P<spec>==\s*(?P<version>[\w.!+-]+))"
# The rest of the line may only hold a marker or a comment. This leaves alone
# wildcards (==1.*), several conditions (==1.0,!=2) and the === operator.
LINE_PIN = re.compile(rf"^[ \t]*{PIN}(?P<rest>[ \t]*(?:;[^#\r\n]*)?(?:[ \t]+#[^\r\n]*)?)\r?$", re.M)
QUOTED_PIN = re.compile(rf"(?P<quote>[\"']){PIN}(?P<rest>\s*(?:;.*?)?)(?P=quote)")
INCLUDE = re.compile(r"^\s*(?:-r|-c|--requirement|--constraint)[\s=]+([^\s#]+)", re.M)
INDEX_OPTION = re.compile(
    r"^\s*(-i|--index-url|--extra-index-url|--find-links|-f|--trusted-host|--no-index)"
    r"(?:[\s=]+([^\s#]+))?", re.M
)
BOMS = [(codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16")]
TEST_EXTRAS = ("test", "tests", "testing", "dev")


@dataclass
class DepFile:
    """One dependency file, remembered exactly as it was on disk."""

    path: Path  # relative to the project folder
    original: bytes
    is_toml: bool = False
    known: set[str] = field(default_factory=set)  # pyproject: strings in play

    def __post_init__(self) -> None:
        self.encoding = next(
            (enc for bom, enc in BOMS if self.original.startswith(bom)), "utf-8")
        try:
            self.text = self.original.decode(self.encoding)
        except UnicodeDecodeError:
            raise DepmedicError(f"{self.path} is not readable as text") from None

    def _applies(self, match: re.Match) -> bool:
        if self.is_toml and match[0][1:-1] not in self.known:
            return False
        marker = match["rest"].split("#")[0].strip().lstrip(";").strip()
        if marker:
            try:
                if not Marker(marker).evaluate({"extra": ""}):
                    return False  # meant for another system or Python version
            except InvalidMarker:
                return False
        try:
            Version(match["version"])
        except InvalidVersion:
            return False
        return True

    @property
    def _pattern(self) -> re.Pattern:
        return QUOTED_PIN if self.is_toml else LINE_PIN

    def pins(self) -> dict[str, str]:
        return {canonicalize_name(m["name"]): m["version"]
                for m in self._pattern.finditer(self.text) if self._applies(m)}

    def render(self, specs: dict[str, str]) -> bytes:
        """File contents with new specifiers, e.g. {"flask": "==3.0.0"}."""
        def swap(match: re.Match) -> str:
            spec = specs.get(canonicalize_name(match["name"]))
            if spec is None or not self._applies(match):
                return match[0]
            start, end = (i - match.start() for i in match.span("spec"))
            return match[0][:start] + spec + match[0][end:]

        return self._pattern.sub(swap, self.text).encode(self.encoding)


@dataclass
class Dependencies:
    files: list[DepFile]
    install_args: list[str]  # what to hand to `pip install`

    def pins(self) -> dict[str, str]:
        merged: dict[str, str] = {}
        for file in self.files:
            for name, version in file.pins().items():
                if merged.setdefault(name, version) != version:
                    raise DepmedicError(
                        f"{name} is pinned to both {merged[name]} and {version}. "
                        "Make those match, or pick one file with -r.")
        return merged

    def index_args(self) -> list[str]:
        """Custom package index settings written in the requirement files."""
        args: list[str] = []
        for file in self.files:
            if not file.is_toml:
                for option, value in INDEX_OPTION.findall(file.text):
                    # pip expands ${NAME} in files but not on the command line
                    value = re.sub(r"\$\{([A-Z0-9_]+)\}",
                                   lambda m: os.environ.get(m[1], m[0]), value)
                    args += [option, value] if value else [option]
        return args


def load(root: Path, chosen: list[str] | None = None) -> Dependencies:
    """Find the dependency files of a project."""
    if chosen:
        tops = [Path(c) for c in chosen]
    else:
        found = [*root.glob("requirements*.txt"), *root.glob("requirements/*.txt")]
        tops = sorted(p.relative_to(root) for p in found if "constraint" not in p.name)
    files: dict[Path, DepFile] = {}
    install: list[str] = []
    for top in tops:
        if top.name != "pyproject.toml":
            _add_requirements(root, top, files)
            install += ["-r", top.as_posix()]

    pyproject = Path("pyproject.toml")
    if (root / pyproject).is_file() and (not chosen or pyproject in tops):
        file, extras = _read_pyproject(root, pyproject)
        if file:
            files[pyproject] = file
            install += ["-e", f".[{','.join(extras)}]" if extras else "."]
    if not install:
        raise DepmedicError(
            "No requirements.txt, and no pyproject.toml with a [project] section. "
            "Point at a file with -r.")
    return Dependencies(list(files.values()), install)


def _add_requirements(root: Path, path: Path, files: dict[Path, DepFile]) -> None:
    full = (root / path).resolve()
    if not full.is_relative_to(root.resolve()):
        raise DepmedicError(f"{path} is outside the project folder")
    path = full.relative_to(root.resolve())
    if path in files:
        return
    if not full.is_file():
        raise DepmedicError(f"No such file: {path}")
    file = DepFile(path, full.read_bytes())
    if "--hash=" in file.text or "--hash " in file.text:
        raise DepmedicError(f"{path} uses --hash pins, which depmedic cannot update yet")
    files[path] = file
    for include in INCLUDE.findall(file.text):
        if "://" not in include:
            _add_requirements(root, path.parent / include, files)


def _read_pyproject(root: Path, path: Path) -> tuple[DepFile | None, list[str]]:
    file = DepFile(path, (root / path).read_bytes(), is_toml=True)
    try:
        project = tomllib.loads(file.text).get("project")
    except tomllib.TOMLDecodeError as err:
        raise DepmedicError(f"{path} is not valid TOML: {err}") from None
    if not project:
        return None, []
    optional = project.get("optional-dependencies", {})
    extras = [e for e in TEST_EXTRAS if e in optional]
    file.known = set(project.get("dependencies", []))
    for extra in extras:
        file.known.update(optional[extra])
    return file, extras
