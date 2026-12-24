import pytest

from depmedic import DepmedicError, explain, pins
from depmedic.doctor import candidates
from depmedic.sandbox import Result
from depmedic.security import Hole, parse


def dep(text, **kw):
    return pins.DepFile(pins.Path("requirements.txt"), text.encode(), **kw)


@pytest.mark.parametrize("line, expected", [
    ("Flask==3.0.0", {"flask": "3.0.0"}),
    ("uvicorn[standard] == 0.30.1  # server", {"uvicorn": "0.30.1"}),
    ("x==1.0 ; python_version > '3'", {"x": "1.0"}),
    ("x==1.0 ; python_version < '3'", {}),
    ("x==1.*", {}), ("x==1.0,!=1.1", {}), ("x===1.0", {}), ("x>=1.0", {}),
    ("# x==1.0", {}), ("-e git+https://a.b/c@v1#egg=x==1.0", {}),
])
def test_which_lines_count_as_pins(line, expected):
    assert dep(line).pins() == expected


def test_render_only_touches_the_version():
    text = "# top\r\nFlask[async] == 2.0 ; python_version > '3'  # web\r\nother>=1\r\n"
    assert dep(text).render({"flask": "==3.0"}).decode() == text.replace("2.0", "3.0").replace("== 3", "==3")


def test_powershell_utf16_files_survive():
    raw = "alpha==1.0\r\n".encode("utf-16")
    file = pins.DepFile(pins.Path("r.txt"), raw)
    assert file.pins() == {"alpha": "1.0"}
    assert file.render({"alpha": "==1.0"}) == raw


def test_pyproject_pins(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "p"\nversion = "1"\ndependencies = ["a==1.0", "b>=2"]\n'
        '[project.optional-dependencies]\ntest = ["t==1.0"]\ndocs = ["d==1.0"]\n')
    deps = pins.load(tmp_path)
    assert deps.pins() == {"a": "1.0", "t": "1.0"}
    assert deps.install_args == ["-e", ".[test]"]
    assert '"a==2.0"' in deps.files[0].render({"a": "==2.0"}).decode()


def test_includes_are_followed_and_must_stay_inside(tmp_path):
    (tmp_path / "requirements.txt").write_text("-r base/one.txt\n-c limits.txt\n")
    (tmp_path / "base").mkdir()
    (tmp_path / "base/one.txt").write_text("a==1.0\n")
    (tmp_path / "limits.txt").write_text("b==1.0\n")
    assert pins.load(tmp_path).pins() == {"a": "1.0", "b": "1.0"}
    (tmp_path / "requirements.txt").write_text("-r ../secret.txt\n")
    with pytest.raises(DepmedicError, match="outside"):
        pins.load(tmp_path)


def test_disagreeing_pins_and_hashes_are_refused(tmp_path):
    (tmp_path / "requirements.txt").write_text("a==1.0\n")
    (tmp_path / "requirements-dev.txt").write_text("a==2.0\n")
    with pytest.raises(DepmedicError, match="both"):
        pins.load(tmp_path).pins()
    (tmp_path / "requirements-dev.txt").write_text("b==2.0 --hash=sha256:aa\n")
    with pytest.raises(DepmedicError, match="hash"):
        pins.load(tmp_path)


def test_candidates_newest_first_with_smallest_security_fix():
    available = ["3.0", "3.1rc1", "2.9", "2.3", "2.1.5", "2.1.1", "2.1", "1.0", "junk!"]
    hole = Hole("CVE-1", ("1.9", "2.2"))
    assert candidates("2.1", available, [hole], "major") == ["3.0", "2.9", "2.3", "2.1.5"]
    assert candidates("2.1", available, [], "patch") == ["2.1.5"]
    assert candidates("3.0", available, [], "major") == []


def test_same_hole_under_two_names_counts_once():
    holes = parse([
        {"id": "PYSEC-1", "aliases": ["CVE-9"], "fixed_in": ["2"]},
        {"id": "GHSA-1", "aliases": ["CVE-9"], "fixed_in": ["2"]},
        {"id": "GHSA-2", "aliases": [], "withdrawn": "2024-01-01"},
    ])
    assert holes == [Hole("CVE-9", ("2",))]


def test_plain_explanations():
    out = "E   ImportError: cannot import name 'soft' from 'lib' (/x/lib.py)"
    assert explain.test_failure(Result(False, 1, out)) == "'soft' is no longer available from 'lib'"
    assert explain.test_failure(Result(False, 3, "")) == "exit code 3"
