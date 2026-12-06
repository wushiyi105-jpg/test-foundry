from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path

import pytest

from test_foundry.adapters.pytest_runner import LocalPytestRunner
from test_foundry.domain.quality import (
    RUN_ERROR,
    RUN_PASSED,
    RUN_REPRODUCED,
    RUN_UNVERIFIED,
    ParsedJUnit,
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
        target_nodes=("test_member_shipping_boundary",),
    )
    assert red.exit_code != 0
    assert "assert 300 == 0" in (red.stdout + red.stderr + red.junit_xml)
    red_parsed = parse_junit(red.junit_xml)
    assert classify_run("red", red.exit_code, red_parsed, ("test_member_shipping_boundary",)) == RUN_REPRODUCED

    green = runner.run(
        files=demo_files("fixed"),
        test_content=TEST_CONTENT,
        fixture_content=FIXTURE_CONTENT,
        target_name="test_member_shipping_boundary",
        target_nodes=("test_member_shipping_boundary",),
    )
    assert green.exit_code == 0
    assert classify_run("green", green.exit_code, parse_junit(green.junit_xml), ("test_member_shipping_boundary",)) == RUN_PASSED


def test_runner_import_error_is_error_not_reproduced(tmp_path: Path):
    files = (SourceFile("src/broken.py", "import does_not_exist\n", sha256_text("x")),)
    settings = make_settings(tmp_path, timeout=10)
    result = LocalPytestRunner(settings).run(
        files=files,
        test_content="import broken\n\ndef test_ok():\n    assert True\n",
        fixture_content="",
        target_name="test_ok",
        target_nodes=("test_ok",),
    )
    assert result.exit_code != 0
    assert classify_run("red", result.exit_code, parse_junit(result.junit_xml), ("test_ok",)) == RUN_ERROR


def test_runner_timeout_is_reported(tmp_path: Path):
    settings = make_settings(tmp_path, timeout=1)
    result = LocalPytestRunner(settings).run(
        files=(),
        test_content="import time\n\ndef test_slow():\n    time.sleep(5)\n",
        fixture_content="",
        target_name="test_slow",
        target_nodes=("test_slow",),
    )
    assert result.timed_out is True
    assert result.exit_code == 124
    assert "超过" in result.stderr


def test_runner_output_is_bounded_while_running(tmp_path: Path):
    settings = replace(make_settings(tmp_path, timeout=10), max_output_bytes=600)
    result = LocalPytestRunner(settings).run(
        files=(),
        test_content=(
            "import os\n"
            "def test_noisy():\n"
            "    os.write(1, b'x' * 200000)\n"
            "    assert True\n"
        ),
        fixture_content="",
        target_name="test_noisy",
        target_nodes=("test_noisy",),
    )
    assert result.exit_code == 0
    assert result.stdout_truncated is True
    assert len(result.stdout.encode("utf-8")) < 800


def test_runner_truncated_junit_is_flagged(tmp_path: Path):
    settings = replace(make_settings(tmp_path, timeout=20), max_output_bytes=500)
    body = "\n".join(f"def test_{index}():\n    assert True" for index in range(80))
    result = LocalPytestRunner(settings).run(
        files=(),
        test_content=body + "\n",
        fixture_content="",
        target_name="test_0",
        target_nodes=tuple(f"test_{index}" for index in range(80)),
    )
    assert result.junit_truncated is True
    assert len(result.junit_xml.encode("utf-8")) <= 700


def test_runner_parameterized_junit_stops_collection_at_budget(tmp_path: Path):
    settings = replace(make_settings(tmp_path, timeout=20), max_output_bytes=3000)
    labels = ", ".join(repr("case-" + "x" * 240 + str(index)) for index in range(40))
    body = (
        "import pytest\n\n"
        f"@pytest.mark.parametrize('label', [{labels}])\n"
        "def test_many(label):\n"
        "    assert False, 'assert ' + 'detail-' + 'y' * 400\n"
    )
    result = LocalPytestRunner(settings).run(
        files=(),
        test_content=body,
        fixture_content="",
        target_name="test_many",
        target_nodes=("test_many",),
    )
    assert result.junit_truncated is True
    assert len(result.junit_xml.encode("utf-8")) <= 3200
    assert (
        classify_run("red", result.exit_code, ParsedJUnit((), 0, 0, 0, 0), ("test_many",))
        == RUN_UNVERIFIED
    )


def test_runner_value_error_with_assert_word_is_not_reproduced(tmp_path: Path):
    settings = make_settings(tmp_path, timeout=20)
    result = LocalPytestRunner(settings).run(
        files=(),
        test_content=(
            "def test_value():\n"
            "    raise ValueError('assert failed')\n"
        ),
        fixture_content="",
        target_name="test_value",
        target_nodes=("test_value",),
    )
    assert result.exit_code != 0
    assert (
        classify_run("red", result.exit_code, parse_junit(result.junit_xml), ("test_value",))
        == "unverified"
    )


def test_runner_real_assertion_error_is_reproduced(tmp_path: Path):
    settings = make_settings(tmp_path, timeout=20)
    result = LocalPytestRunner(settings).run(
        files=(),
        test_content=(
            "def test_assertion():\n"
            "    assert 300 == 0, 'boundary mismatch'\n"
        ),
        fixture_content="",
        target_name="test_assertion",
        target_nodes=("test_assertion",),
    )
    assert result.exit_code != 0
    assert (
        classify_run("red", result.exit_code, parse_junit(result.junit_xml), ("test_assertion",))
        == RUN_REPRODUCED
    )


def test_runner_fixture_error_is_error(tmp_path: Path):
    settings = make_settings(tmp_path, timeout=20)
    result = LocalPytestRunner(settings).run(
        files=(),
        test_content=(
            "def test_needs_fixture(broken_fixture):\n"
            "    assert True\n"
        ),
        fixture_content=(
            "import pytest\n"
            "@pytest.fixture\n"
            "def broken_fixture():\n"
            "    raise RuntimeError('fixture boom')\n"
        ),
        target_name="test_needs_fixture",
        target_nodes=("test_needs_fixture",),
    )
    parsed = parse_junit(result.junit_xml)
    assert parsed.errors == 1
    assert (
        classify_run("red", result.exit_code, parsed, ("test_needs_fixture",))
        == RUN_ERROR
    )


def test_runner_target_mismatch_is_unverified(tmp_path: Path):
    settings = make_settings(tmp_path, timeout=20)
    result = LocalPytestRunner(settings).run(
        files=(),
        test_content="def test_actual():\n    assert True\n",
        fixture_content="",
        target_name="test_missing",
        target_nodes=("test_missing",),
    )
    parsed = parse_junit(result.junit_xml)
    assert classify_run("red", result.exit_code, parsed, ("test_missing",)) == "unverified"


def test_runner_kills_descendant_that_holds_pipes_after_parent_exit(tmp_path: Path):
    if os.name == "nt":
        pytest.skip("POSIX process-group assertion")
    settings = make_settings(tmp_path, timeout=8)
    test = (
        "import subprocess, sys\n"
        "def test_orphan():\n"
        "    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "    assert True\n"
    )
    started = time.monotonic()
    result = LocalPytestRunner(settings).run(
        files=(),
        test_content=test,
        fixture_content="",
        target_name="test_orphan",
        target_nodes=("test_orphan",),
    )
    elapsed = time.monotonic() - started
    assert result.exit_code == 0
    assert result.process_tree_terminated is True
    assert elapsed < 6.0


def test_timeout_kills_descendant_process(tmp_path: Path):
    if os.name == "nt":
        return
    marker = tmp_path / "child-alive.txt"
    child = (
        "import pathlib, sys, time\n"
        "path = pathlib.Path(sys.argv[1])\n"
        "for i in range(100):\n"
        "    path.write_text(str(i))\n"
        "    time.sleep(0.05)\n"
    )
    test = (
        "import subprocess, sys, time\n"
        "def test_slow():\n"
        f"    subprocess.Popen([sys.executable, '-c', {child!r}, {str(marker)!r}])\n"
        "    time.sleep(10)\n"
    )
    settings = make_settings(tmp_path, timeout=1)
    result = LocalPytestRunner(settings).run(
        files=(),
        test_content=test,
        fixture_content="",
        target_name="test_slow",
        target_nodes=("test_slow",),
    )
    assert result.timed_out is True
    time.sleep(0.3)
    first = marker.read_text() if marker.exists() else ""
    time.sleep(1.0)
    second = marker.read_text() if marker.exists() else ""
    assert second == first
