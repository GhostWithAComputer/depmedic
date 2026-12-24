"""Whole runs: real virtual environments, real pip, fake packages."""
from depmedic import cli, security

OLD, NEW = "def greet(): return 'hi'\n", "def hello(): return 'hi'\n"


def reqs(root):
    return (root / "requirements.txt").read_text()


def test_keeps_good_update_and_undo_restores(shop, project, depmedic):
    shop("alpha", "1.0", OLD)
    shop("alpha", "2.0", OLD)
    before = "# my list\nalpha==1.0  # greeting\n"
    root = project(before, "import alpha; alpha.greet()")
    code, out = depmedic(root)
    assert code == 0, out
    assert reqs(root) == "# my list\nalpha==2.0  # greeting\n"
    assert depmedic(root, "--undo")[0] == 0
    assert reqs(root) == before


def test_breaking_update_falls_back_and_says_why(shop, project, depmedic):
    shop("alpha", "1.0", OLD)
    shop("alpha", "1.5", OLD)
    shop("alpha", "2.0", NEW)
    root = project("alpha==1.0\n", "import alpha; alpha.greet()")
    _, out = depmedic(root)
    assert reqs(root) == "alpha==1.5\n"
    assert "'alpha.greet' no longer exists" in out


def test_one_bad_package_does_not_stop_the_others(shop, project, depmedic):
    for name in ("alpha", "beta"):
        shop(name, "1.0", OLD)
    shop("alpha", "2.0", NEW)
    shop("beta", "2.0", OLD)
    root = project("alpha==1.0\nbeta==1.0\n", "import alpha, beta; alpha.greet(); beta.greet()")
    depmedic(root)
    assert reqs(root) == "alpha==1.0\nbeta==2.0\n"


def test_rollback_removes_extras_a_failed_update_brought_in(shop, project, depmedic):
    # alpha 2.0 breaks and drags in "stray". beta must be judged without it.
    shop("alpha", "1.0", OLD)
    shop("alpha", "2.0", NEW, needs=["stray"])
    shop("stray", "1.0")
    shop("beta", "1.0")
    shop("beta", "2.0", "try:\n import stray\nexcept ImportError: pass\n"
                        "else: raise RuntimeError('stray left behind')\n")
    root = project("alpha==1.0\nbeta==1.0\n", "import alpha, beta; alpha.greet()")
    depmedic(root)
    assert reqs(root) == "alpha==1.0\nbeta==2.0\n"


def test_packages_that_must_move_together(shop, project, depmedic):
    shop("alpha", "1.0", needs=["core==1.0"])
    shop("alpha", "2.0", needs=["core==2.0"])
    for version in ("1.0", "2.0", "3.0"):
        shop("core", version)
    root = project("alpha==1.0\ncore==1.0\n", "import alpha, core")
    _, out = depmedic(root)
    assert reqs(root) == "alpha==2.0\ncore==2.0\n", out
    assert "move together" in out


def test_skipped_package_is_not_moved_as_a_partner(shop, project, depmedic):
    shop("alpha", "1.0", needs=["core==1.0"])
    shop("alpha", "2.0", needs=["core==2.0"])
    shop("core", "1.0")
    shop("core", "2.0")
    root = project("alpha==1.0\ncore==1.0\n", "import alpha, core")
    _, out = depmedic(root, "--skip", "core")
    assert reqs(root) == "alpha==1.0\ncore==1.0\n"
    assert "clashes" in out


def test_hanging_update_is_rolled_back(shop, project, depmedic):
    shop("alpha", "1.0")
    shop("alpha", "2.0", "import time; time.sleep(600)")
    root = project("alpha==1.0\n", "import alpha")
    _, out = depmedic(root, "--timeout", "5")
    assert reqs(root) == "alpha==1.0\n"
    assert "time limit" in out


def test_broken_baseline_changes_nothing(shop, project, depmedic):
    shop("alpha", "1.0")
    shop("alpha", "2.0")
    root = project("alpha==1.0\n", "raise SystemExit(1)")
    code, out = depmedic(root)
    assert code == 2 and "before any update" in out
    assert reqs(root) == "alpha==1.0\n"


def test_dry_run_and_level(shop, project, depmedic):
    for version in ("1.0.0", "1.0.1", "1.1.0", "2.0.0"):
        shop("alpha", version)
    root = project("alpha==1.0.0\n", "import alpha")
    _, out = depmedic(root, "--dry-run")
    assert "1.0.0 -> 2.0.0" in out and reqs(root) == "alpha==1.0.0\n"
    depmedic(root, "--level", "patch")
    assert reqs(root) == "alpha==1.0.1\n"


def test_undo_refuses_after_manual_edit(shop, project, depmedic):
    shop("alpha", "1.0")
    shop("alpha", "2.0")
    root = project("alpha==1.0\n", "import alpha")
    depmedic(root)
    (root / "requirements.txt").write_text("alpha==2.0\nmine==1\n")
    assert depmedic(root, "--undo")[0] == 2
    assert "mine" in reqs(root)


def test_check_reports_holes_and_never_calls_unknown_safe(shop, project, depmedic, monkeypatch):
    shop("alpha", "1.0")
    shop("alpha", "2.0")
    shop("beta", "1.0")
    answers = {"alpha": [security.Hole("CVE-1", ("1.5",))], "beta": None}
    monkeypatch.setattr(security, "lookup", lambda name, version: answers[name])
    root = project("alpha==1.0\nbeta==1.0\n", "")
    code, out = depmedic(root, "--check")
    assert code == 1
    assert "alpha 1.0 -> 2.0  1 known security hole (CVE-1)" in out
    assert "Security not checked, no answer from PyPI: beta" in out


def test_project_without_tests_is_refused(shop, project, capsys):
    root = project("alpha==1.0\n", "")
    assert cli.main([str(root)]) == 2
    assert "No tests found" in capsys.readouterr().err
