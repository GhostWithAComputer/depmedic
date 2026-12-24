"""Tests run offline against tiny fake packages built on the spot."""
import zipfile

import pytest

from depmedic import cli, security


@pytest.fixture
def shop(tmp_path, monkeypatch):
    """A private package shelf. shop("alpha", "1.0", code="...", needs=["beta"])"""
    shelf = tmp_path / "shelf"
    shelf.mkdir()
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIP_FIND_LINKS", shelf.as_uri())
    monkeypatch.setattr(security, "lookup", lambda name, version: [])

    def add(name, version, code="", needs=()):
        info = f"{name}-{version}.dist-info"
        meta = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
        meta += "".join(f"Requires-Dist: {n}\n" for n in needs)
        with zipfile.ZipFile(shelf / f"{name}-{version}-py3-none-any.whl", "w") as wheel:
            wheel.writestr(f"{name}.py", code)
            wheel.writestr(f"{info}/METADATA", meta)
            wheel.writestr(f"{info}/WHEEL",
                           "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
            wheel.writestr(f"{info}/RECORD", "")

    return add


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "my app"
    root.mkdir()

    def make(requirements, check):
        (root / "requirements.txt").write_text(requirements)
        (root / "check.py").write_text(check)
        return root

    return make


@pytest.fixture
def depmedic(capsys):
    def run(root, *args):
        code = cli.main([str(root), "--test", "python check.py", *args])
        out = capsys.readouterr()
        return code, out.out + out.err

    return run
