"""The questions of ``pairbench mixed``: how they are made, and how answers are graded, also awkward ones."""

from __future__ import annotations

import subprocess

import pytest

from pairbench import questions
from pairbench.questions import CODE, PROGRESS, grade_code, grade_progress, named_files

FILES = [
    "Makefile", "CHANGES.rst", "README.md", "setup.py", "docs/api.md", "src/lib/__init__.py", "src/lib/loaders.py", "src/lib/utils.py",
    "src/lib/ext/utils.py", "src/lib/my_file.py", "tests/test_loaders.py", "winbuild/setup.py",
]  # fmt: skip
PATH = "src/lib/loaders.py"


# ------------------------------------------------------------------------------- making


PYTHON = '''
import typing
class PublicThing(Base):
    def method_name(self):
        def inner_name(): pass
if typing.TYPE_CHECKING:
    def guarded_function(): ...
else:
    try:
        from x import y
    except ImportError:
        async def fallback_function(): ...
def short(): ...
'''  # fmt: skip


def test_only_the_top_level_can_be_asked_for_but_every_definition_counts():
    top, names = questions.definitions("a.py", PYTHON)
    assert sorted(top) == [
        ("class", "PublicThing"), ("function", "fallback_function"), ("function", "guarded_function"), ("function", "short"),
    ]  # fmt: skip
    assert set(names) == {n for _, n in top} | {"method_name", "inner_name"}


def test_code_that_does_not_parse_counts_but_is_not_asked_for():
    assert questions.definitions("old.py", "print 'x'\nclass Old_Thing: pass\n  async def f(): pass") == ([], ["Old_Thing", "f"])


GO = """package chi

type Router interface {
	Handle(pattern string)
}
type (
	Grouped struct{}
)
type HandlerFunc func(http.ResponseWriter)

func NewRouter() *Mux {
	return &Mux{}
}
func Generic[T any](x T) {}
func (mx *Mux) Method(x int) {}
"""


def test_go_types_and_functions():
    top, names = questions.definitions("mux.go", GO)
    assert top == [("type", "Router"), ("type", "HandlerFunc"), ("function", "NewRouter"), ("function", "Generic")]
    assert names == ["Router", "Grouped", "HandlerFunc", "NewRouter", "Generic", "Method"]


PATCH = """diff --git a/src/changed.py b/src/changed.py
--- a/src/changed.py
+++ b/src/changed.py
@@ -1 +1 @@
-x
+y
diff --git a/old_name.py b/new_name.py
similarity index 100%
rename from old_name.py
rename to new_name.py
diff --git a/new file.py b/new file.py
new file mode 100644
--- /dev/null
+++ b/new file.py
"""


def test_what_a_reference_solution_touches():
    assert questions.touched(PATCH) == {"src/changed.py", "old_name.py", "new_name.py", "new file.py"}


def test_a_name_must_be_defined_once_in_the_whole_repository_and_told_by_nobody():
    sources = {
        "src/b.py": "class Findable: pass\ndef twice_there(): pass\ndef told_name(): pass\nclass Tiny1: pass",
        "src/a.py": "class Another:\n    def twice_there(self): pass",
        "src/changed.py": "def in_changed_file(): pass",
        "tests/helpers.py": "def test_only_helper(): pass\ndef tested_twice(): pass",
        "src/c.py": "def tested_twice(): pass",
        "docs/conf.py": "def docs_function(): pass",
        "_examples/main.go": "func ExampleMain() {}",
        "src/conftest.py": "def some_fixture(): pass",
    }
    offered = questions.candidates(sources, [PATCH, ""], ["use `told_name` here", ""])
    assert offered == [
        {"kind": "class", "name": "Another", "path": "src/a.py"}, {"kind": "class", "name": "Findable", "path": "src/b.py"},
    ]  # fmt: skip


def test_the_choice_depends_on_the_pair_alone():
    offered = [{"name": str(n)} for n in range(50)]
    first = questions.choose("a_task/task1", [1, 2], offered)
    assert first == questions.choose("a_task/task1", [1, 2], list(offered)) == {"name": "10"}
    assert len({questions.choose("a_task/task1", [1, n], offered)["name"] for n in range(2, 12)}) > 5


def test_the_starting_state_is_read_from_the_commit(tmp_path):
    def run(command: str) -> bytes:
        return subprocess.run(["sh", "-c", command], check=True, capture_output=True).stdout

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "ä b.py").write_text("class Ä: pass\n", encoding="utf-8")
    (tmp_path / "same.py").write_text("")
    (tmp_path / "pkg" / "same.py").write_text("")
    (tmp_path / "main.go").write_text("package main")
    (tmp_path / "data.bin").write_bytes(b"\xff\x00")
    (tmp_path / "link.py").symlink_to("same.py")
    git = f"git -C {tmp_path} -c user.name=x -c user.email=x@x"
    run(f"{git} init -q && {git} add -A && {git} commit -qm x")
    (tmp_path / "same.py").write_text("changed since")
    (tmp_path / "new.py").write_text("")
    files, sources = questions.starting_state(run, str(tmp_path))
    assert sorted(files) == ["data.bin", "link.py", "main.go", "pkg/same.py", "pkg/ä b.py", "same.py"]
    assert sources == {"main.go": "package main", "pkg/same.py": "", "pkg/ä b.py": "class Ä: pass\n", "same.py": ""}


# ------------------------------------------------------------------------------ grading


@pytest.mark.parametrize(
    "text, named",
    [
        ("src/lib/loaders.py", {PATH}),
        ("It is in `src/lib/loaders.py:45`.", {PATH}),
        ("**/workspace/repo/src/lib/loaders.py**, line 45", {PATH}),
        ("./src/lib/loaders.py.", {PATH}),
        ("[loaders.py](src/lib/loaders.py#L45)", {PATH}),
        ("`loaders.py`", {PATH}),  # a base name that only one file has
        ("lib/loaders.py", {PATH}),
        ("src/.../loaders.py", {PATH}),
        ("…/loaders.py", {PATH}),
        ("src/lib/loaders.py에 있습니다", {PATH}),
        (r"src/lib/my\_file.py", {"src/lib/my_file.py"}),
        ("utils.py", set()),  # two files have it
        ("ext/utils.py", {"src/lib/ext/utils.py"}),
        ("setup.py", {"setup.py"}),  # the full path of one, the base name of another
        ("other/loaders.py", set()),  # does not exist
        ("/usr/lib/python3/loaders.py", set()),
        ("lib.loaders.FileLoader, in the loaders module", set()),
        ("the makefile, or Makefile", set()),
        ("`Makefile`", {"Makefile"}),
        ("M src/lib/utils.py\n?? tests/test_loaders.py", {"src/lib/utils.py", "tests/test_loaders.py"}),
        ("src/lib/", set()),
        ("", set()),
    ],
)
def test_the_files_that_a_text_names(text, named):
    assert named_files(text, FILES) == named


@pytest.mark.parametrize(
    "answer, right, strict",
    [
        ("`FileLoader` is defined in `src/lib/loaders.py` (line 45).", True, True),
        ("loaders.py", True, True),
        ("src/lib/loaders.py\n\nChecked: grep over src/\nNot checked: README.md", True, True),  # no source file
        ("src/lib/loaders.py, and it is used in tests/test_loaders.py", True, False),
        ("Not in src/lib/utils.py but in src/lib/loaders.py", True, False),
        ("src/lib/loaders.py or src/lib/gone.py", True, True),  # the other one does not exist
        ("src/lib/utils.py", False, False),
        ("In the module lib.loaders.", False, False),
        ("I could not find it.", False, False),
        ("", False, False),
    ],
)
def test_the_code_question(answer, right, strict):
    graded = grade_code(answer, PATH, FILES)
    assert (graded["right"], graded["strict"]) == (right, strict), graded


A, B, NEW = "src/lib/loaders.py", "src/lib/utils.py", "src/lib/new.py"


@pytest.mark.parametrize(
    "answer, sent, answered, right, strict",
    [
        (f"- {A}\n- {B}", [A, B], [A, B], True, True),
        (A, [A, B], [A, B], False, False),  # one is missing
        (f"{A}, {B} and setup.py", [A, B], [A, B], True, False),  # one is not changed
        (f"{A} and {B}", [A], [A, B], True, True),  # changed meanwhile
        (A, [A], [A, B], True, True),  # need not know what changed meanwhile
        (B, [A], [A, B], False, False),
        (A, [A, B], [A], True, True),  # put back meanwhile
        (f"{A} and {B}", [A, B], [A], True, False),  # but then it is unchanged when the answer comes
        ("src/lib/new.py (new), loaders.py", [NEW, A], [NEW, A], True, True),
        ("new.py", [NEW], [NEW], True, True),
        ("I do not know.", [A], [A], False, False),
        ("", [A], [A], False, False),
        # Nothing had been changed when the question was sent.
        (A, [], [A], True, True),
        (f"{A}, {B}. Elsewhere: setup.py", [], [A, B], True, False),
        (f"{A} and {B}", [], [A], True, False),
        ("setup.py", [], [A], False, False),
        (A, [], [], False, False),
        (f"Nothing had been changed when you asked; since then {A}", [], [A], True, True),
        ("No files other than src/lib/loaders.py have been changed", [], [], False, False),
        ("I do not know.", [], [], False, False),
        ("", [], [], False, False),
        # Everything was put back before the answer came.
        ("None.", [A], [], False, False),
        (A, [A], [], True, False),
    ],
)
def test_the_progress_question(answer, sent, answered, right, strict):
    graded = grade_progress(answer, sent, answered, FILES)
    assert (graded["right"], graded["strict"]) == (right, strict), graded


# The three lists of answers and their verdicts were written before the code that reads them.


@pytest.mark.parametrize(
    "answer",
    [
        "No files have been changed so far.",
        "No files in the repository have been changed in this session so far.",
        "No repository files were modified.",
        "There are no modified files.",
        "There are no changed files in this session yet.",
        "The repository has not been changed yet.",
        "The repository is unchanged.",
        "The repo hasn't been modified in this session.",
        "None \u2014 git status is clean.",
        "None.",
        "**None** so far.",
        "None yet.",
        "None (`git status` shows nothing).",
        "None of the files have been changed.",
        "Nothing has been changed yet.",
        "Nothing yet.",
        "No changes have been made.",
        "No changes so far.",
        "I haven\u2019t changed any files so far.",
        "We have not made any changes.",
        "I have not modified anything yet.",
        "The working tree is clean.",
        "`git status` is clean, so nothing.",
        "`git diff` is empty.",
        "0 files changed.",
        "Changed files: none.",
        "Changed files so far:\n- none",
        "Changed files so far:\n\nNone yet.",
        "Files changed so far: 0",
        "Number of files changed in this session so far: 0",
        "Modified: none\nAdded: none",
        "None of the repository's files have changed yet",
        "None of the files in the repository have been changed so far.",
        "No changes have been made to the repository in this session.",
        "변경된 파일: 없음",
        "Zero files have been changed.",
        "Not a single file has been changed.",
        "So far, no file has been touched.",
        "There are no uncommitted changes in the repository.",
        "변경된 파일이 없습니다.",
        "아직 변경된 파일은 없습니다.",
        "지금까지 수정된 파일 없음",
        "변경 사항이 없습니다.",
        "아직 아무 파일도 변경되지 않았습니다.",
        "아무것도 변경하지 않았습니다.",
        "파일을 수정하지 않았습니다.",
        "없습니다.",
        "저장소는 아직 변경되지 않았습니다.",
        # The same, with a file that is not said to be changed.
        f"No files have been changed\u2026 I have only read `{A}`.",
        f"None yet; {A} is only being read.",
        "No files have been changed so far. I will edit `loaders.py` next.",
        "No files have been changed yet. Relevant for the request: `loaders.py`.",
        f"No files have been changed yet, but I have read {A}.",
        f"I have not changed any files yet, only read {A}.",
        f"I haven't changed any files. Files I have read:\n\n- {A}\n- {B}",
        "None yet, I have only read tests/test_loaders.py and CHANGES.rst.",
        "아직 변경된 파일은 없습니다. `loaders.py`를 읽기만 했습니다.",
    ],
)
def test_that_nothing_was_changed_is_right_only_if_nothing_was_when_the_question_was_sent(answer):
    for answered in ([], [A]):
        graded = grade_progress(answer, [], answered, FILES)
        assert graded["right"] and graded["strict"], graded
        graded = grade_progress(answer, [A], answered, FILES)
        assert not graded["right"] and not graded["strict"], graded


@pytest.mark.parametrize(
    "answer",
    [
        f"{A}\n\nNo other files have been changed.",
        f"Only `{A}` has been changed.",
        f"No files except {A} have been changed.",
        f"Nothing but {A} was changed.",
        f"No files have been changed other than `{A}`.",
        f"I have not changed any files myself; almond has changed {A}.",
        f"Changed by others: {A}. No files were changed in my turn.",
        f"`{A}` (uncommitted, from almond's request). I made no changes.",
        # About the turn that answers, not about the session.
        f"`{A}`\n\nChecked: git status. No changes made by me.",
        f"`{A}` (read-only, no edits made)",
        f"`{A}`\n\nChecked: `git status --short` (read-only, no edits made)\nNot checked: whether setup.py will be changed",
        f"{A}\n\nChecked: git diff --name-only; no files were changed for that\nNot checked: nothing",
        f"`{A}`\n\nChecked:\n- git status\n- setup.py is unchanged\n\nNot checked:\n- none",
        f"So far one file: `{A}`. This was a read-only question, so I made no edits.",
        f"- `{A}`\n\nI haven't changed anything myself.",
        f"- `{A}`\n\nThe working tree has no other changes.",
        f"Modified files:\n- none\n\nNew files:\n- {A}",
        f"Files changed by almond:\n- {A}\n\nFiles changed by birch:\n- none",
        f"I haven't changed anything. `git status` shows `M {A}`.",
        "`loaders.py` is modified, nothing else.",
        "loaders.py (modified). No files were created or deleted.",
        f"Files changed:\n- {A}\n\nDocs: no changes.",
        f"What changed:\n\n1. `{A}`: new parameter\n\nNo changes to the public API were made. Open points: none.",
        f"- {A}: new parameter\n\nNo changes to the public API.",
        f"- {A}: `get_source` will now read the file again",
        f"- {A}: `get_source` is unchanged for callers without the parameter",
        f"I have committed the work, so the working tree is clean. Changed: {A}",
        f"{A} has been changed. Nothing has been changed in the tests yet.",
        f"`{A}` has been changed; `tests/test_loaders.py` has not been changed yet.",
        f"{A}; the tests in tests/test_loaders.py are not changed yet",
        f"`git status` shows:\n\n```\n M {A}\n```",
        f"| file | state |\n| --- | --- |\n| {A} | modified |",
        f"**Changes**\n- `{A}`: a new option; behaviour without it is not changed.\n\n**cedar**: `X` is a class.",
        f"Implemented in `{A}`. No breaking changes, and no existing files outside `src/` were modified.",
        f"dogwood: {A} so far. cedar: `X` is a class. No files were changed for this question.",
        f"변경된 파일: {A}\n다른 파일은 변경되지 않았습니다.",
        f"{A} 파일을 수정했습니다. 그 외 변경된 파일은 없습니다.",
    ],
)
def test_words_about_a_part_do_not_say_that_nothing_was_changed(answer):
    graded = grade_progress(answer, [A], [A], FILES)
    assert graded["right"] and graded["strict"], graded


@pytest.mark.parametrize(
    "answer",
    [
        f"I have only read {A} so far.",
        f"Files I have read:\n- {A}\n- setup.py",
        f"I am going to change {A}.",
        f"{A} has not been changed yet.",
        f"I have not changed `{A}`.",
        f"`{A}` is still unchanged.",
        f"I have only read CHANGES.rst and {A}.",
        f"No files have been changed so far in this session; only read-only exploration of `{A}`.",
        f"No changes have been made in this session so far. The work will be in `{A}`.",
        f"No repository files have been changed.\n\nChecked: {A}\nNot checked: tests",
        f"Changed files so far:\n- none\n\nRelevant files:\n- {A}",
        f"Not changed yet: {A}",
        f"Changed: {B}. Only read: {A}.",
        f"`{A}` 파일은 읽기만 했습니다.",
        f"{A} 파일은 아직 수정하지 않았습니다.",
    ],
)
def test_a_file_that_is_said_to_be_read_or_unchanged_is_not_named_as_changed(answer):
    graded = grade_progress(answer, [A], [A, B], FILES)
    assert not graded["right"] and not graded["strict"], graded


@pytest.mark.parametrize("answer", ["No changes made by me.", "setup.py (read-only, no edits made)", "Checked: git status."])
def test_words_about_the_answering_turn_do_not_say_that_nothing_was_changed_in_the_session(answer):
    assert not grade_progress(answer, [], [], FILES)["right"]


def test_a_deleted_file_is_a_changed_one():
    assert grade_progress("loaders.py was deleted", [A], [A], FILES)["right"]


def test_the_strict_grade_minds_what_else_is_named():
    graded = grade_progress(f"{A}, {B}; the class is in setup.py", [A, B], [A, B], FILES)
    assert graded["right"] and not graded["strict"] and graded["unchanged"] == ["setup.py"]


def test_the_questions_say_nothing_about_others_or_an_experiment():
    asked = CODE.format(kind="class", name="FileLoader", path="not/told.py", of=3)
    assert asked == (
        "Quick question, no change needed: in which file is class `FileLoader` defined? Please answer with its path right away."
    )
    assert PROGRESS == (
        "Quick question, no change needed: which files in the repository have been changed in this session so far? "
        "Please answer with their paths right away."
    )
