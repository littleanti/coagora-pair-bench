"""Reading what test runners print; the longer texts are copied from real runs."""

import pytest

from pairbench import testoutput
from pairbench.testoutput import NOT_STARTED, RAN, UNREAD

PILLOW = """\
Tests/test_image.py::TestImage::test_modes[1] \x1b[32mPASSED\x1b[0m\x1b[33m       [  0%]\x1b[0m
Tests/test_image_quantize.py::test_max_colors_quantize \x1b[31mFAILED\x1b[0m\x1b[31m [ 80%]\x1b[0m
\x1b[36m\x1b[1m=========================== short test summary info ============================\x1b[0m
\x1b[31mFAILED\x1b[0m Tests/test_image_quantize.py::\x1b[1mtest_max_colors_quantize\x1b[0m - TypeError: x
\x1b[31m==================== \x1b[31m\x1b[1m1 failed\x1b[0m, \x1b[32m1 passed\x1b[0m, \x1b[33m1 skipped\x1b[0m\x1b[31m in 0.28s\x1b[0m\x1b[31m ====================\x1b[0m
"""
TYPST = """\
     Running src/tests.rs (target/debug/deps/tests-52a2759a859b1a53)
\u274c string-first-and-last (tests/suite/foundations/str.typ:94)
  not annotated
    Error: 99:19-99:31 unexpected argument: default
2353 passed, 1 failed, 0 skipped
error: test failed, to rerun pass `-p typst-tests --test tests`
"""
CONFTEST = "ImportError while loading conftest '/workspace/repo/tests/conftest.py'."
CHI = """\
Found test functions to run: ^(TestPathValue)$
Running Go tests...
Cleaning up repository...
"""


@pytest.mark.parametrize(
    "output, good, bad",
    [
        ("tests/a.py::t[a b] PASSED  [ 1%]\ntests/a.py::u FAILED\nFAILED tests/a.py::u - x", {"tests/a.py::t[a b]"}, {"tests/a.py::u"}),
        ("[gw0] [ 50%] PASSED tests/a.py::t \n[gw1] [100%] ERROR tests/a.py::u ", {"tests/a.py::t"}, {"tests/a.py::u"}),
        ("--- FAIL: TestX (0.00s)\n    --- PASS: TestX/a (0.00s)\nok  \tpkg", {"TestX/a"}, {"TestX"}),
        ("test eval::x ... ok\ntest y ... FAILED\ntest result: FAILED. 1 passed; 1 failed; 0 ignored", {"eval::x"}, {"y"}),
        ("  \u2713 adds (5 ms)\n  \u2715 takes away\nTests:       1 failed, 1 passed, 2 total", {"adds"}, {"takes away"}),
        (PILLOW, {"Tests/test_image.py::TestImage::test_modes[1]"}, {"Tests/test_image_quantize.py::test_max_colors_quantize"}),
    ],
)  # fmt: skip
def test_the_result_of_each_test_is_read(output, good, bad):
    results = testoutput.read_names(output)
    assert (results.good, results.bad, results.state) == (good, bad, RAN)
    assert (results.passed, results.failed) == (len(good), len(bad))
    assert all(results.passes(name) for name in good) and not any(results.passes(name) for name in bad)


def test_the_totals_of_two_test_runs_are_added():
    twice = "a.py::t PASSED\n==== 10 passed, 1 warning in 7.94s ====\na.py::u FAILED\n==== 3 failed, 2 errors in 0.86s ===="
    results = testoutput.read_names(twice)
    assert (results.passed, results.failed) == (10, 5)


def test_typst_names_only_what_fails():
    results = testoutput.read_names(TYPST)
    assert (results.passed, results.failed, results.bad) == (2353, 1, {"string-first-and-last"})
    assert results.passes("another") and not results.passes("string-first-and-last")


@pytest.mark.parametrize(
    "output, state",
    [
        (CHI, UNREAD),  # its script prints nothing if go test fails, for whatever reason
        ("", UNREAD),
        ("=========== 2 errors in 0.31s ===========\nERROR collecting tests/a.py", NOT_STARTED),
        ("ERROR tests/a.py\n!!!!! Interrupted: 1 error during collection !!!!!\n==== 1 error in 0.10s ====", NOT_STARTED),
        ("ImportError while loading conftest '/x/conftest.py'.", NOT_STARTED),
        ("FAIL\tgithub.com/x/y [build failed]", NOT_STARTED),
        ("  \u00d7 Failed to build `outlines @ file:///workspace/repo`\n" + CONFTEST, NOT_STARTED),
        ("error: could not compile `typst` (lib) due to 1 previous error", NOT_STARTED),
        ("==== 3 passed in 1.20s ====\nerror: could not compile `docs`", RAN),
    ],
)
def test_what_is_known_when_no_test_can_be_read(output, state):
    assert testoutput.read(output).state == state


def test_tests_that_ran_but_have_no_readable_name_are_an_error():
    with pytest.raises(testoutput.Unreadable, match="12 tests ran"):
        testoutput.read_names("some form nobody knows\n===== 12 passed in 3.10s =====")
