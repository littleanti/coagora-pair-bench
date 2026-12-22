"""The merge in B's copy, with plain git and no Docker."""

from __future__ import annotations

import subprocess

import pytest

from pairbench.containers import merge_script

LINES = "".join(f"line {n}\n" for n in range(20))


def git(repo, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@localhost"]
    return subprocess.run(["git", *who, *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def change(repo, line: int, text: str) -> str:
    """The patch that puts ``text`` on one line."""
    file = repo / "code.py"
    file.write_text(LINES.replace(f"line {line}\n", f"{text}\n"))
    patch = git(repo, "diff")
    git(repo, "checkout", "-q", "--", ".")
    return patch


@pytest.fixture
def copy(tmp_path):
    """B's copy as B's agent left it: the change, a test of its own and an ignored file."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "code.py").write_text(LINES)
    (repo / ".gitignore").write_text("*.log\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "start")
    return repo


def merge(tmp_path, repo, theirs: str, mine: str, commit: bool = False) -> str:
    base = git(repo, "rev-parse", "HEAD").strip()
    if mine:
        subprocess.run(["git", "apply", "-"], cwd=repo, input=mine, text=True, check=True)
    if commit:  # an agent may commit its work
        git(repo, "commit", "-qam", "work")
    (repo / "test_mine.py").write_text("my test\n")
    (repo / "x.log").write_text("log\n")
    (tmp_path / "a.patch").write_text(theirs)
    (tmp_path / "b.patch").write_text(mine)
    done = subprocess.run(["sh", "-c", merge_script(str(repo), str(tmp_path), base)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    status, seconds = done.stdout.split()[-2:]
    assert 0 <= float(seconds) < 10
    assert (repo / "test_mine.py").read_text() == "my test\n" and (repo / "x.log").exists()
    return status


@pytest.mark.parametrize("commit", [False, True])
def test_changes_in_different_places_are_merged(tmp_path, copy, commit):
    status = merge(tmp_path, copy, change(copy, 2, "theirs"), change(copy, 15, "mine"), commit)
    text = (copy / "code.py").read_text()
    assert status == "clean" and "theirs" in text and "mine" in text and "<<<<" not in text


@pytest.mark.parametrize("commit", [False, True])
def test_changes_in_one_place_leave_a_conflict_to_resolve(tmp_path, copy, commit):
    status = merge(tmp_path, copy, change(copy, 5, "theirs"), change(copy, 5, "mine"), commit)
    text = (copy / "code.py").read_text()
    assert status == "conflicts" and "<<<<<<<" in text and "theirs" in text and "mine" in text
    assert "UU code.py" in git(copy, "status", "--short")


def test_the_same_change_twice_and_no_change_at_all_are_clean(tmp_path, copy):
    patch = change(copy, 5, "same")
    assert merge(tmp_path, copy, patch, patch) == "clean"


def test_an_empty_change_is_clean(tmp_path, copy):
    assert merge(tmp_path, copy, change(copy, 5, "theirs"), "") == "clean"
    assert "theirs" in (copy / "code.py").read_text()


def test_a_change_that_does_not_apply_is_missing_input(tmp_path, copy):
    broken = change(copy, 5, "theirs").replace("line 4", "line four")
    assert merge(tmp_path, copy, broken, change(copy, 9, "mine")) == "missing_input"
