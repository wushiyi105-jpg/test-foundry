from __future__ import annotations

import pytest

from test_foundry.domain.quality import (
    RUN_ERROR,
    RUN_PASSED,
    RUN_REPRODUCED,
    RUN_STILL_FAILING,
    RUN_UNEXPECTED_PASS,
    RUN_UNVERIFIED,
    ParsedJUnit,
    ValidationError,
    classify_run,
    parse_junit,
    select_target_tests,
    sha256_text,
    summarize_run,
    validate_fixture,
    validate_python_test,
)
from test_foundry.domain.records import RunCase

JUNIT = """<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" tests="2" failures="1" errors="0" skipped="1">
    <testcase classname="tests.test_regression" name="test_boundary">
      <failure message="assert 300 == 0">assert 300 == 0</failure>
    </testcase>
    <testcase classname="tests.test_regression" name="test_skip"><skipped /></testcase>
  </testsuite>
</testsuites>
"""


def test_test_file_validation_accepts_real_test():
    content = "def test_one():\n    assert 1 == 1\n"
    assert validate_python_test(content) == content


def test_test_file_rejects_syntax_error():
    with pytest.raises(ValidationError, match="syntax"):
        validate_python_test("def test_broken(:\n    pass\n")


def test_test_file_requires_test_function():
    with pytest.raises(ValidationError, match="test_ function"):
        validate_python_test("def helper():\n    return 1\n")


def test_test_file_size_limit():
    with pytest.raises(ValidationError, match="exceeds"):
        validate_python_test("def test_x():\n    pass\n# " + "x" * 100, max_bytes=50)


def test_null_byte_rejected():
    with pytest.raises(ValidationError, match="null"):
        validate_python_test("def test_x():\x00\n    pass\n")


def test_fixture_validation_allows_empty_and_valid():
    assert validate_fixture("") == ""
    assert validate_fixture("import pytest\n") == "import pytest\n"


def test_fixture_rejects_syntax_error():
    with pytest.raises(ValidationError, match="fixture"):
        validate_fixture("this is not python !!!")


def test_parse_junit_counts_and_messages():
    parsed = parse_junit(JUNIT)
    assert (parsed.tests, parsed.failures, parsed.errors, parsed.skipped) == (2, 1, 0, 1)
    assert parsed.cases[0].status == "failed"
    assert "300 == 0" in parsed.cases[0].message
    assert parsed.cases[1].status == "skipped"


def test_parse_junit_rejects_bad_xml():
    with pytest.raises(ValidationError, match="JUnit"):
        parse_junit("<not-closed>")


def test_classify_red_failure_is_reproduced():
    parsed = ParsedJUnit((RunCase("t", "failed", "assert 300 == 0"),), 1, 1, 0, 0)
    assert classify_run("red", 1, parsed, ("t",)) == RUN_REPRODUCED


def test_classify_red_pass_is_unexpected():
    parsed = ParsedJUnit((RunCase("t", "passed", ""),), 1, 0, 0, 0)
    assert classify_run("red", 0, parsed, ("t",)) == RUN_UNEXPECTED_PASS


def test_classify_green_pass_is_passed():
    parsed = ParsedJUnit((RunCase("t", "passed", ""),), 1, 0, 0, 0)
    assert classify_run("green", 0, parsed, ("t",)) == RUN_PASSED


def test_classify_green_failure_is_still_failing():
    parsed = ParsedJUnit((RunCase("t", "failed", "assert 300 == 0"),), 1, 1, 0, 0)
    assert classify_run("green", 1, parsed, ("t",)) == RUN_STILL_FAILING


def test_classify_collection_error_is_error_for_both_modes():
    parsed = ParsedJUnit((RunCase("t", "error", "ImportError"),), 1, 0, 1, 0)
    assert classify_run("red", 2, parsed, ("t",)) == RUN_ERROR
    assert classify_run("green", 2, parsed, ("t",)) == RUN_ERROR


def test_classify_rejects_unknown_mode():
    with pytest.raises(ValidationError, match="red or green"):
        classify_run("amber", 0, ParsedJUnit((), 0, 0, 0, 0), ())


def test_summary_states_counts_and_does_not_hide_failures():
    parsed = ParsedJUnit((RunCase("t", "failed", "assert 1 == 2"),), 3, 1, 0, 1)
    summary = summarize_run(RUN_REPRODUCED, parsed)
    assert "按预期失败" in summary
    assert "3 例" in summary
    assert "失败 1" in summary
    assert "跳过 1" in summary


def test_sha256_text_is_stable_and_changes_with_content():
    assert sha256_text("abc") == sha256_text("abc")
    assert sha256_text("abc") != sha256_text("abd")


def test_select_target_tests_uses_single_function_or_exact_name():
    assert select_target_tests("def test_a():\n    assert True\n", "human title") == ("test_a",)
    multi = "def test_a():\n    assert True\n\ndef test_b():\n    assert True\n"
    assert select_target_tests(multi, "test_b") == ("test_b",)
    with pytest.raises(ValidationError, match="多个"):
        select_target_tests(multi, "human title")


def test_non_target_failure_is_not_reproduced():
    parsed = ParsedJUnit(
        (
            RunCase("tests.test_regression::test_target", "passed", ""),
            RunCase("tests.test_regression::test_other", "failed", "assert 1 == 2"),
        ),
        2,
        1,
        0,
        0,
    )
    assert classify_run("red", 1, parsed, ("test_target",)) == RUN_UNVERIFIED


def test_skipped_or_missing_target_is_not_passed_or_reproduced():
    skipped = ParsedJUnit(
        (RunCase("tests.test_regression::test_target", "skipped", ""),), 1, 0, 0, 1
    )
    assert classify_run("green", 0, skipped, ("test_target",)) == RUN_UNVERIFIED
    missing = ParsedJUnit(
        (RunCase("tests.test_regression::test_other", "passed", ""),), 1, 0, 0, 0
    )
    assert classify_run("red", 0, missing, ("test_target",)) == RUN_UNVERIFIED


def test_failure_without_assertion_evidence_is_unverified():
    parsed = ParsedJUnit(
        (RunCase("tests.test_regression::test_target", "failed", "RuntimeError: boom"),),
        1,
        1,
        0,
        0,
    )
    assert classify_run("red", 1, parsed, ("test_target",)) == RUN_UNVERIFIED


def test_non_assertion_exception_containing_assert_word_is_unverified():
    parsed = ParsedJUnit(
        (
            RunCase(
                "tests.test_regression::test_target",
                "failed",
                "ValueError: assert failed",
                "ValueError",
                "E   ValueError: assert failed",
            ),
        ),
        1,
        1,
        0,
        0,
    )
    assert classify_run("red", 1, parsed, ("test_target",)) == RUN_UNVERIFIED


def test_real_assertion_failure_is_reproduced_from_traceback():
    parsed = ParsedJUnit(
        (
            RunCase(
                "tests.test_regression::test_target",
                "failed",
                "assert 300 == 0",
                "",
                ">       assert 300 == 0\nE       assert 300 == 0",
            ),
        ),
        1,
        1,
        0,
        0,
    )
    assert classify_run("red", 1, parsed, ("test_target",)) == RUN_REPRODUCED


def test_explicit_assertion_error_is_reproduced_from_type():
    parsed = ParsedJUnit(
        (
            RunCase(
                "tests.test_regression::test_target",
                "failed",
                "AssertionError: assert failed",
                "AssertionError",
                "E   AssertionError: assert failed",
            ),
        ),
        1,
        1,
        0,
        0,
    )
    assert classify_run("red", 1, parsed, ("test_target",)) == RUN_REPRODUCED


def test_empty_junit_is_not_a_conclusion():
    assert classify_run("red", 1, ParsedJUnit((), 0, 0, 0, 0), ("test_target",)) == RUN_UNVERIFIED
