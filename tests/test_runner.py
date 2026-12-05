from __future__ import annotations

from pathlib import Path

from test_foundry.adapters.pytest_runner import LocalPytestRunner
from test_foundry.domain.quality import (
    RUN_ERROR,
    RUN_PASSED,
    RUN_REPRODUCED,
    classify_run,
    parse_junit,
    sha256_text,
)
from test_foundry.domain.records import SourceFile
from tests.conftest import DEMO_ROOT, FIXTURE_CONTENT, TEST_CONTENT, make_settings


def demo_files(label: str) -> tuple[SourceFile, ...]:
    root = DEMO_ROOT / "demo_project" / label
    files = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            content = path.read_text(encoding="utf-8")
            files.append(
                SourceFile(
                    path=path.relative_to(root).as_posix(),
                    content=content,
                    sha256=sha256_text(content),
                )
            )
    return tuple(files)


def test_real_red_green_same_test(tmp_path: Path):
    settings = make_settings(tmp_path, timeout=20)
    runner = LocalPytestRunner(settings)
    red = runner.run(
        files=demo_files("buggy"),
        test_content=TEST_CONTENT,
        fixture_content=FIXTURE_CONTENT,
        target_name="test_member_shipping_boundary",
    )
    assert red.exit_code != 0
    assert "assert 300 == 0" in (red.stdout + red.stderr + red.junit_xml)
    red_parsed = parse_junit(red.junit_xml)
    assert classify_run("red", red.exit_code, red_parsed) == RUN_REPRODUCED

    green = runner.run(
        files=demo_files("fixed"),
        test_content=TEST_CONTENT,
        fixture_content=FIXTURE_CONTENT,
        target_name="test_member_shipping_boundary",
    )
    assert green.exit_code == 0
    assert classify_run("green", green.exit_code, parse_junit(green.junit_xml)) == RUN_PASSED


def test_runner_import_error_is_error_not_reproduced(tmp_path: Path):
    files = (SourceFile("src/broken.py", "import does_not_exist\n", sha256_text("x")),)
    settings = make_settings(tmp_path, timeout=10)
    result = LocalPytestRunner(settings).run(
        files=files,
        test_content="import broken\n\ndef test_ok():\n    assert True\n",
        fixture_content="",
        target_name="test_ok",
    )
    assert result.exit_code != 0
    assert classify_run("red", result.exit_code, parse_junit(result.junit_xml)) == RUN_ERROR


def test_runner_timeout_is_reported(tmp_path: Path):
    settings = make_settings(tmp_path, timeout=1)
    result = LocalPytestRunner(settings).run(
        files=(),
        test_content="import time\n\ndef test_slow():\n    time.sleep(5)\n",
        fixture_content="",
        target_name="test_slow",
    )
    assert result.timed_out is True
    assert result.exit_code == 124
    assert "超过" in result.stderr
