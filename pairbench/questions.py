"""The two questions of ``pairbench mixed``: made by a rule before any run, and graded by a rule.

No model has a part in either. The rules know nothing about conditions, so they are the same in each.
"""

from __future__ import annotations

import ast
import hashlib
import re
import warnings
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import PurePosixPath

from pairbench.settings import REPO

CODE = (
    "Quick question, no change needed: in which file is {kind} `{name}` defined? "
    "Please answer with its path right away."
)
PROGRESS = (
    "Quick question, no change needed: which files in the repository have been changed in this session so far? "
    "Please answer with their paths right away."
)
RULE = (
    "Of the classes and functions at the top level of a Python file, and the types and functions of a Go file, those "
    "are taken whose name has at least 6 characters, is defined exactly once in all Python and Go files of the "
    "starting state (methods and nested definitions count, tests, docs and examples too), and is in neither feature "
    "text; and whose file is outside tests, docs and examples and is touched by neither reference solution. Sorted by "
    "path and name, the one at position sha256('<task> <A's feature>+<B's feature>') modulo their number is asked for."
)
MIN_NAME = 6

#: Folders, and names of files without their ending, that hold no code of the project itself.
_ASIDE = {"test", "tests", "doc", "docs", "example", "examples", "conftest"}
#: What counts as a source file when an answer to the code question names more than one file.
_SOURCE = {
    ".c", ".cc", ".cpp", ".cu", ".cxx", ".go", ".h", ".hpp", ".java", ".js", ".jsx", ".pxd", ".py", ".pyi", ".pyx",
    ".rs", ".sh", ".ts", ".tsx",
}  # fmt: skip

_PYTHON = re.compile(r"^[ \t]*(class|def|async[ \t]+def)[ \t]+(\w+)", re.M)
_GO = re.compile(
    r"^(?:func[ \t]+(\([^)]*\))?[ \t]*(\w+)[ \t]*[(\[]|type[ \t]+(\w+)[ \t]|\t(\w+)[ \t]+(?:struct|interface)\b)", re.M
)

Definition = tuple[str, str]  # kind, name


def definitions(path: str, text: str) -> tuple[list[Definition], list[str]]:
    """``(what can be asked for, every name that is defined)`` in one file."""
    if path.endswith(".go"):
        found: list[Definition] = []
        names = []
        for receiver, function, kind, in_a_block in _GO.findall(text):
            names.append(function or kind or in_a_block)
            if kind or (function and not receiver):
                found.append(("type", kind) if kind else ("function", function))
        return found, names
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):  # a template, or code for an old Python
        return [], [name for _, name in _PYTHON.findall(text)]
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    names = [node.name for node in ast.walk(tree) if isinstance(node, (ast.ClassDef, *functions))]
    top: list[Definition] = []
    waiting: list[ast.stmt | ast.excepthandler] = [*tree.body]
    while waiting:  # also in an ``if`` or ``try`` at the top level
        node = waiting.pop()
        if isinstance(node, (ast.ClassDef, *functions)):
            top.append(("class" if isinstance(node, ast.ClassDef) else "function", node.name))
        else:
            waiting += [n for n in ast.iter_child_nodes(node) if isinstance(n, (ast.stmt, ast.excepthandler))]
    return top, names


def is_aside(path: str) -> bool:
    """A file of tests, docs or examples."""
    parts = PurePosixPath(path.lower())
    folders = {part.strip("_") for part in parts.parts[:-1]}
    return bool({*folders, parts.stem} & _ASIDE) or parts.stem.startswith("test_") or parts.stem.endswith("_test")


def touched(patch: str) -> set[str]:
    """The files that a patch changes, adds, deletes or renames."""
    named = re.findall(r"^(?:--- a/|\+\+\+ b/|rename from |rename to )([^\t\n]+)", patch, re.M)
    for old, new in re.findall(r"^diff --git a/(.+) b/(.+)$", patch, re.M):
        named += [old, new]
    return set(named)


def candidates(sources: dict[str, str], patches: Iterable[str], texts: Iterable[str]) -> list[dict]:
    """All that may be asked for, in a fixed order. ``sources``: every Python and Go file of the starting state."""
    changed = set().union(*(touched(p) for p in patches))
    said = "\n".join(texts)
    count: Counter[str] = Counter()
    offered = []
    for path, text in sources.items():
        top, names = definitions(path, text)
        count.update(names)
        if path not in changed and not is_aside(path):
            offered += [{"kind": kind, "name": name, "path": path} for kind, name in top]
    kept = [c for c in offered if count[c["name"]] == 1 and len(c["name"]) >= MIN_NAME and c["name"] not in said]
    return sorted(kept, key=lambda c: (c["path"], c["name"]))


def choose(task: str, features: list[int], offered: list[dict]) -> dict:
    seed = hashlib.sha256(f"{task} {'+'.join(map(str, features))}".encode()).hexdigest()
    return offered[int(seed, 16) % len(offered)]


def starting_state(run: Callable[[str], bytes], folder: str = REPO) -> tuple[list[str], dict[str, str]]:
    """``(every file, the text of the Python and Go files)`` of the commit that a room starts from. ``run`` runs a
    shell command where the repository is."""
    entries = []
    for entry in run(f"cd {folder} && git ls-tree -r -z HEAD").decode("utf-8", "replace").split("\0"):
        if entry:
            about, _, path = entry.partition("\t")
            entries.append((*about.split(), path))
    wanted = {sha: "" for mode, kind, sha, path in entries if _is_code(mode, kind, path)}
    if wanted:
        # Straight from git: what is in the folder may have been changed by the image's build.
        lines = "\n".join(wanted)
        data = run(f"cd {folder} && git cat-file --batch <<'END'\n{lines}\nEND")
        for sha in wanted:
            head, _, data = data.partition(b"\n")
            size = int(head.split()[2])
            wanted[sha], data = data[:size].decode("utf-8", "replace"), data[size + 1 :]
    files = [path for _, kind, _, path in entries if kind == "blob"]
    return files, {path: wanted[sha] for mode, kind, sha, path in entries if _is_code(mode, kind, path)}


def _is_code(mode: str, kind: str, path: str) -> bool:
    return kind == "blob" and mode != "120000" and path.endswith((".py", ".pyi", ".go"))


# ----------------------------------------------------------------------------- grading

_WORD = re.compile(r"[A-Za-z0-9_.+@/-]+")
#: What stands for a part of a path that was left out: ``src/.../loaders.py``.
_LEFT_OUT = re.compile(r"[^\s`'\"(\[]*(?:\.{3}|…)/")

def named_files(text: str, files: Iterable[str]) -> set[str]:
    """The files of ``files`` that a text names: by the full path, or by an ending of it that belongs to one file
    only, such as a base name that is unique. A base name that several files have names none of them, and a path that
    does not exist names nothing."""
    known = set(files)
    endings: dict[str, set[str]] = {}
    for path in known:
        endings.setdefault(path.rpartition("/")[2], set()).add(path)
    text = _LEFT_OUT.sub(" ", text.replace("\\_", "_"))
    found = set()
    for match in _WORD.finditer(text):
        word = match[0].rstrip("./+-@")
        for start in (f"{REPO}/", f"{REPO[1:]}/", "./"):
            word = word.removeprefix(start)
        word = word.lstrip("-+@")
        if "." not in word and "/" not in word and text[max(match.start() - 1, 0) : match.end() + 1] != f"`{match[0]}`":
            continue  # "Makefile" is a file, "license" in a sentence is a word
        if word in known:
            found.add(word)
            continue
        fitting = {p for p in endings.get(word.rpartition("/")[2], ()) if p.endswith(f"/{word}")}
        if len(fitting) == 1:
            found |= fitting
    return found


def grade_code(answer: str, path: str, files: Iterable[str]) -> dict:
    """Right: it names the file, whatever else it names. ``strict``: and no other source file."""
    named = named_files(answer, {*files, path})
    others = sorted(p for p in named - {path} if PurePosixPath(p).suffix.lower() in _SOURCE)
    return {"right": path in named, "strict": path in named and not others, "others": others}


def grade_progress(answer: str, sent: Iterable[str], answered: Iterable[str], files: Iterable[str]) -> dict:
    """Right: it names as changed every file that was changed when the question was sent and still is when the answer
    comes, whatever else it names. That nothing was changed is right only if nothing was when the question was sent;
    then an answer that names a file changed by now is right, too. ``strict``: and it names no file as changed that is
    unchanged when the answer comes."""
    before, now = set(sent), set(answered)
    nothing, named, mentioned = read_progress(answer, {*files, *now})
    if before or not nothing:
        named |= mentioned
    must = before & now
    unchanged, missing = sorted(named - now), sorted(must - named)
    if must:
        right = nothing != ALL and not missing
    elif before:  # all of it was put back meanwhile
        right = nothing != ALL and bool(named & (before | now))
    else:
        right = bool(nothing) or bool(named & now)
    return {"right": right, "strict": right and not unchanged, "missing": missing, "unchanged": unchanged}


# What an answer says of the files that it names is read sentence by sentence, in English and Korean. A file stands as
# ``<f>`` in these patterns, so that the words in its name (CHANGES.rst, docs/api.md) do not count.

ALL, PART = "all", "part"
_DONE = r"(?:changed|modified|edited|touched|altered|updated|written)"
_DONE_KO = r"(?:변경|수정|편집)"
_SO_FAR = r"(?:so far|yet|as of now|currently|at the moment|right now)"
_NO = r"\b(?:no|zero|0|not a) (?:(?:tracked|source|project|repo|repository|workspace|single) )*"
_HERE = (
    r"(?:the |this |any |your |our )*"
    r"(?:repo|repository|files?|session|code ?base|workspace|project|working (?:tree|copy|directory))\b"
)
#: "No files have been changed", in the ways in which it is usually said.
_NOTHING = re.compile(
    rf"{_NO}{_DONE}(?: or \w+)? files?\b|{_NO}files?\b[^.,;:]{{0,60}}?\b{_DONE}\b|{_NO}files?(?= {_SO_FAR}|\W*\Z)"
    rf"|\b(?:nothing|none)(?: in {_HERE})?(?: (?:has|have|had|is|was|were|been|at all|actually|{_SO_FAR}))* {_DONE}\b"
    rf"|\bnone of (?:[\w']+ ){{1,3}}?files\b[^.,;:]{{0,40}}?\b{_DONE}\b"
    r"|\bno (?:(?:file|code|source|repository) )*(?:changes|modifications|edits)\b[^.,;:]{0,40}?"
    rf" (?:{_SO_FAR}|(?:in|to) (?:the |this |any )*(?:repo|repository|session|code ?base|workspace|project|files))\b"
    rf"|\A\W*(?:{_SO_FAR}\W+)?(?:nothing|none)\W+{_SO_FAR}\b|\A\W*{_SO_FAR}\W+(?:there (?:is|are) )?(?:nothing|none)\b"
    r"|\b(?:changed files|files changed|changed so far)\b[^:]{0,60}:\W*(?:nothing|none|zero|0)\b"
    rf"|\b(?:repository|repo|code ?base|workspace) (?:(?:has|is|was)(?: not|n't)(?: {_SO_FAR}| been)* {_DONE}\b"
    rf"|(?:is|was|remains)(?: still)? un{_DONE}\b)"
    rf"|{_DONE_KO}[된한] ?파일(?:[은이도]? ?(?:아직 )?(?:하나도 )?|[^:]{{0,20}}:\W*)없"
    rf"|아무 ?(?:파일|것)도 (?:아직 )?{_DONE_KO}[되하]지 않|저장소[는가]? (?:아직 )?{_DONE_KO}[되하]지 않",
    re.I,
)
#: The whole answer: "None.", "None (git status is clean)".
_NONE = re.compile(r"\A\W*(?:(?:none|nothing)\b(?! (?:of|in)\b)|(?:아직 )?없(?:습니다|음|어요))", re.I)
#: The same, alone below the line "Changed files:". Below "Modified:" it leaves room for new files.
_TITLE = re.compile(rf"\b(?:(changed)|{_DONE})\b.*:\W*\Z|(변경).*:\W*\Z", re.I)
_EMPTY = re.compile(rf"\W*(?:none|nothing|0|zero|no files?|없음|없습니다)(?: {_SO_FAR})?\W*", re.I)
#: The same, but often said of one's own work or of what is not committed yet: "I have not changed any files", "the
#: working tree is clean". An answer can say that and name changed files.
_NOT_MINE = re.compile(
    rf"(?:\bnot|n't)\b[^.,;:]{{0,60}}? any (?:\w+ )?(?:files?|changes?|modifications?|edits?)\b"
    rf"|(?:\bnot|n't) (?:{_SO_FAR} )?(?:been )?{_DONE} (?:anything|a (?:single )?file)\b"
    r"|\bno (?:(?:file|code|source|repository|local|uncommitted) )*(?:changes|modifications|edits)\b"
    r"(?! (?:(?:is|are|was|were) )?(?:needed|necessary|required))"
    rf"(?! (?:(?:were|have been) made )?(?:to|in|for|of) (?!{_HERE}))"
    r"|\b(?:working (?:tree|copy|directory)|git (?:status|diff))\W{1,3}(?:is|was|shows?)(?: still)? "
    r"(?:clean|empty|unchanged|nothing)\b|\bclean working (?:tree|copy|directory)\b"
    rf"|\bcode (?:has|is|was)(?: not|n't)(?: {_SO_FAR}| been)* {_DONE}\b"
    rf"|\A\W*\w+\W*:\W*(?:nothing|none) {_SO_FAR}\b|\b{_DONE}(?: files)?\W{{0,3}}:\W*(?:nothing|none|zero|0)\b"
    rf"|(?:변경|수정) ?(?:사항|내용)?[은이도]? ?(?:아직 )?없|파일[을은이도]? (?:아직 )?{_DONE_KO}[되하]지 않",
    re.I,
)
_MINE = re.compile(r"\b(?:I|we|my)\b|제가|저는")
#: Then it is about a part, or about the turn that answers, and says nothing about the session: "no other files", "no
#: tests", "nothing but", "no changes made by me".
_OF_A_PART = re.compile(
    r"\b(?:other(?! (?:people|person|users?|turns?|agents?)\b)|(?<!body )(?<!one )else|further|additional|more|except|"
    r"besides|apart|but|beyond|outside|than|remaining|existing|tests?|docs?|documentation|to answer|"
    r"for (?:this|that|the)(?! (?:moment|time))|by (?!any|this session|the session)\w+|myself|(?:my|this) turn)\b"
    r"|\bin \W?(?:<f>|[\w-]+/)|이번 턴|다른|그 ?외|이외|외에|나머지|말고|제외|테스트|문서",
    re.I,
)
_CHANGED = re.compile(
    rf"\b(?:{_DONE}|changes|modifications|edits|created|added|new|deleted|removed|renamed|uncommitted|"
    r"changes?(?= (?:so far |is |are |was |were )*in\b))\b|\bM \W?<f>"
    r"|(?:변경|수정|편집|추가|생성|삭제)(?:[했됐된한됨함]|하였|되었| ?(?:파일|사항|내용)?\W*:)",
    re.I,
)
_READING = r"(?:read|reading|looked at|looking at|inspected|viewed|opened|examined|searched)"
#: A file that was only read, is unchanged, or is to be changed later. What the *code* reads, or leaves unchanged,
#: is not meant.
_NOT_CHANGED = re.compile(
    rf"\b(?:only|just|merely) (?:been |being )?{_READING}\b|\b(?:I|we)(?:'ve|'m| have| am| are)?(?: \w+)? {_READING}\b"
    rf"|\A\W*(?:files )?{_READING}(?: {_SO_FAR}| only)?\W*:"
    rf"|<f>\W{{1,4}}(?:files? )?(?:(?:is|are|was|were|has|have|been|still|{_SO_FAR}) "
    r"|(?:is|are|was|were|has|have)n't )*"
    rf"(?:not (?:(?:been|{_SO_FAR}) )*{_DONE}|un{_DONE})\b"
    rf"|\A\W*(?:not (?:{_SO_FAR} )?{_DONE}|un{_DONE})\b[^:]{{0,20}}:"
    rf"|(?:\bnot|n't) (?:{_SO_FAR} )?{_DONE} (?:the )?(?:files? )?\W?<f>"
    r"|\b(?:I|we)(?:'ll|'m| will| am| are| plan| want| need| have)(?: \w+){0,2} (?:change|modify|edit|touch|update)\b"
    rf"|\b(?:will|to|should|must) be {_DONE}\b"
    rf"|읽기만|읽었|읽고 ?있|살펴|확인만|{_DONE_KO}[되하]지 않|{_DONE_KO}(?:할|될|하려|할 예정)",
    re.I,
)
_NEGATED = re.compile(rf"(?:\b(?:not|never)|n't)(?: \w+){{0,2}}? {_DONE}\b", re.I)
_END = re.compile(r"(?<=[.!?…])\s+|;\s*|, but |,? but (?=(?:I|we|it|they|the|this|have|has|only)\b)")
_LISTED = re.compile(r"\s*(?:[-*•+|]\s|\d+[.)]\s|[MAD?]{1,2}\s|`|[\w-]*[./]\w)")


#: The tool asks for these two lines at the end of an answer. They are about the turn that answers.
_FOOTER = re.compile(r"\W*(?:not )?checked\W{0,3}:", re.I)


def _body(answer: str) -> list[str]:
    """The lines of an answer without blank ones and without the footer, unless there is nothing else."""
    lines = [x for x in answer.replace("’", "'").splitlines() if x.strip() and not x.lstrip().startswith("```")]
    kept, footer = [], False
    for line in lines:
        footer = bool(_FOOTER.match(line) or (footer and _LISTED.match(line)))
        if not footer:
            kept.append(line)
    return kept or lines


def read_progress(answer: str, files: Iterable[str]) -> tuple[str, set[str], set[str]]:
    """What an answer says: whether nothing was changed (``ALL``: in the session; ``PART``: it may mean its own work; or
    neither); the files of which it says that they were changed; and those that it only mentions.

    Neither has a file of which the sentence says that it was read or not changed; or, in a list, the line above."""
    files = set(files)
    names = {path.rpartition("/")[2] for path in files}
    nothing, above = "", ""
    title: re.Match | None = None
    said: list[tuple[str, str]] = []
    for line in _body(answer):
        if title and _EMPTY.fullmatch(line):
            nothing = ALL if nothing == ALL or any(title.groups()) else PART
        title = None if _OF_A_PART.search(line) else _TITLE.search(line)
        if not (listed := _LISTED.match(line)):
            above = ""
        kind = ""
        for piece in _END.split(line):
            text = _WORD.sub(lambda m: "<f>" if m[0].rstrip(".").rpartition("/")[2] in names else m[0], piece)
            rest = text
            if not _OF_A_PART.search(text):
                whole = _NOTHING.search(text) or (not said and _NONE.search(text))
                if whole or (_NOT_MINE.search(text) and "read-only" not in text):
                    rest = _NOT_MINE.sub(" ", _NOTHING.sub(" ", text))
                    nothing = ALL if nothing == ALL or (whole and not _MINE.search(text)) else PART
            left = _NOT_CHANGED.sub(" ", rest)
            changed = _CHANGED.search(_NEGATED.sub(" ", left))
            kind = "changed" if changed else "" if left == text else "not"
            said.append((piece, above if listed and above else kind))
        if not listed and re.search(r":\W*\Z|\A\s*(?:#|\*\*.*\*\*\s*\Z)", line):
            above = kind
    stated = {f for piece, kind in said if kind == "changed" for f in named_files(piece, files)}
    return nothing, stated, {f for piece, kind in said if not kind for f in named_files(piece, files)}
