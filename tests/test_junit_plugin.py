from __future__ import annotations

from pathlib import Path

from test_foundry.adapters import junit_plugin


class _Report:
    def __init__(
        self,
        nodeid: str,
        *,
        failed: bool = False,
        longrepr: object = None,
        passed: bool = False,
    ) -> None:
        self.nodeid = nodeid
        self.failed = failed
        self.passed = passed
        self.skipped = False
        self.when = "call"
        self.longrepr = longrepr


def _reset(monkeypatch, limit: int) -> None:
    monkeypatch.setattr(junit_plugin, "_LIMIT", limit)
    monkeypatch.setattr(junit_plugin, "_REMAINING", limit)
    monkeypatch.setattr(junit_plugin, "_TRUNCATED", False)
    monkeypatch.setattr(junit_plugin, "_RECORDS", {})
    monkeypatch.setattr(junit_plugin, "_ORDER", [])
    monkeypatch.setattr(junit_plugin, "_COLLECTION_ERRORS", [])


def test_collection_error_text_is_charged_and_truncated(tmp_path: Path, monkeypatch):
    _reset(monkeypatch, 1024)
    monkeypatch.setenv("TF_JUNIT_PATH", str(tmp_path / "junit.xml"))

    junit_plugin.pytest_collectreport(
        _Report("tests/test_big.py", failed=True, longrepr="collection failure: " + "x" * 5000)
    )
    junit_plugin.pytest_sessionfinish(None, 1)

    assert junit_plugin._TRUNCATED is True
    assert junit_plugin._COLLECTION_ERRORS == []
    marker = (tmp_path / "junit.xml.truncated").read_text(encoding="utf-8")
    assert "budget" in marker
    assert (tmp_path / "junit.xml").stat().st_size <= 1024


def test_report_budget_stops_adding_nodes(tmp_path: Path, monkeypatch):
    _reset(monkeypatch, 1024)
    monkeypatch.setenv("TF_JUNIT_PATH", str(tmp_path / "junit.xml"))

    for index in range(20):
        junit_plugin.pytest_runtest_logreport(
            _Report("tests/test_many.py::test_case_" + "n" * 100 + str(index), passed=True)
        )
    junit_plugin.pytest_sessionfinish(None, 0)

    assert junit_plugin._TRUNCATED is True
    assert len(junit_plugin._RECORDS) < 20
    assert (tmp_path / "junit.xml.truncated").exists()


def test_longrepr_object_is_not_stringified(tmp_path: Path, monkeypatch):
    _reset(monkeypatch, 2048)
    monkeypatch.setenv("TF_JUNIT_PATH", str(tmp_path / "junit.xml"))

    class _Crash:
        message = "AssertionError: assert 1 == 0"

    class _LongRepr:
        reprcrash = _Crash()

        def __str__(self) -> str:
            raise AssertionError("the plugin must not stringify longrepr")

    junit_plugin.pytest_runtest_logreport(
        _Report("tests/test_one.py::test_case", failed=True, longrepr=_LongRepr())
    )
    junit_plugin.pytest_sessionfinish(None, 1)

    assert junit_plugin._RECORDS["tests/test_one.py::test_case"]["message"].startswith(
        "AssertionError"
    )
