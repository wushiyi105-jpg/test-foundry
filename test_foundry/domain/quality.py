from __future__ import annotations

import ast
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from test_foundry.domain.records import AIConfig, RunCase

RUN_REPRODUCED = "reproduced"
RUN_PASSED = "passed"
RUN_UNEXPECTED_PASS = "unexpected_pass"
RUN_STILL_FAILING = "still_failing"
RUN_ERROR = "error"
RUN_UNVERIFIED = "unverified"
RUN_STALE = "stale"
RUN_INTERRUPTED = "interrupted"
RUN_QUEUED = "queued"
RUN_RUNNING = "running"
CASE_DRAFT = "draft"
CASE_CONFIRMED = "confirmed"
CASE_VERIFIED = "verified"


class ValidationError(ValueError):
    """A user-correctable validation error."""


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


VALIDATION_PLAN_KEYS = (
    "case_id",
    "version_id",
    "version",
    "test_sha256",
    "red_revision_id",
    "red_revision_digest",
    "green_revision_id",
    "green_revision_digest",
    "max_runs",
    "timeout_seconds",
    "command",
    "write_scope",
    "network",
)


def validation_plan_digest(plan: dict[str, object]) -> str:
    """Hash the exact authorization fields, excluding display-only labels."""
    payload = {key: plan.get(key) for key in VALIDATION_PLAN_KEYS}
    return sha256_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )


def ai_config_generation(config: AIConfig | None) -> str:
    """Stable generation for the exact model configuration in use."""
    if config is None:
        return "none"
    raw = "\x1f".join(
        [config.base_url, config.model, config.encrypted_key, config.updated_at]
    )
    return sha256_text(raw)


def clean_slug(value: str, *, field: str = "name") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    if not slug:
        raise ValidationError(f"{field} must contain a letter or digit")
    return slug[:60]


def validate_python_test(content: str, *, max_bytes: int = 50_000) -> str:
    if not content.strip():
        raise ValidationError("test file cannot be empty")
    if len(content.encode("utf-8")) > max_bytes:
        raise ValidationError(f"test file exceeds {max_bytes} bytes")
    if "\x00" in content:
        raise ValidationError("test file contains a null byte")
    try:
        tree = ast.parse(content)
    except SyntaxError as exc:
        raise ValidationError(f"test file has invalid Python syntax: {exc.msg}") from exc
    tests = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    ]
    if not tests:
        raise ValidationError("test file must define at least one test_ function")
    return content


def validate_fixture(content: str, *, max_bytes: int = 20_000) -> str:
    if not content.strip():
        return ""
    if len(content.encode("utf-8")) > max_bytes:
        raise ValidationError(f"fixture file exceeds {max_bytes} bytes")
    if "\x00" in content:
        raise ValidationError("fixture file contains a null byte")
    try:
        ast.parse(content)
    except SyntaxError as exc:
        raise ValidationError(f"fixture file has invalid Python syntax: {exc.msg}") from exc
    return content


def test_functions(content: str) -> tuple[str, ...]:
    """Return top-level pytest test functions in source order."""
    tree = ast.parse(content)
    return tuple(
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    )


def select_target_tests(content: str, case_name: str) -> tuple[str, ...]:
    """Choose the exact test function(s) a validation run is allowed to prove.

    A single test function is unambiguous. With multiple functions we only accept
    an exact function-name match; guessing from a human title is not evidence.
    """
    functions = test_functions(content)
    if not functions:
        raise ValidationError("测试文件没有可执行的 test_ 函数")
    if len(functions) == 1:
        return functions
    if case_name.strip() in functions:
        return (case_name.strip(),)
    raise ValidationError(
        "测试文件包含多个 test_ 函数，无法唯一确定目标；请拆成一个测试函数，或用函数名作为测试名称"
    )


@dataclass(frozen=True)
class ParsedJUnit:
    cases: tuple[RunCase, ...]
    tests: int
    failures: int
    errors: int
    skipped: int


def parse_junit(xml_text: str) -> ParsedJUnit:
    if not xml_text.strip():
        return ParsedJUnit((), 0, 0, 0, 0)
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValidationError("pytest did not return readable JUnit XML") from exc
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    cases: list[RunCase] = []
    tests = failures = errors = skipped = 0
    for suite in suites:
        tests += _count(suite, "tests")
        failures += _count(suite, "failures")
        errors += _count(suite, "errors")
        skipped += _count(suite, "skipped")
        for item in suite.findall("testcase"):
            failure = item.find("failure")
            error = item.find("error")
            skip = item.find("skipped")
            if failure is not None:
                status, node = "failed", failure
            elif error is not None:
                status, node = "error", error
            elif skip is not None:
                status, node = "skipped", skip
            else:
                status, node = "passed", None
            message = "" if node is None else (node.attrib.get("message") or (node.text or ""))[:4000]
            failure_type = "" if node is None else node.attrib.get("type", "")[:200]
            failure_text = (
                ""
                if node is None
                else f"{node.attrib.get('message', '')}\n{node.text or ''}"[:12000]
            )
            classname = item.attrib.get("classname", "")
            name = item.attrib.get("name", "")
            nodeid = f"{classname}::{name}" if classname else name
            cases.append(
                RunCase(
                    nodeid=nodeid,
                    status=status,
                    message=message,
                    failure_type=failure_type,
                    failure_text=failure_text,
                )
            )
    return ParsedJUnit(tuple(cases), tests, failures, errors, skipped)


def classify_run(
    mode: str, exit_code: int, parsed: ParsedJUnit, target_tests: tuple[str, ...]
) -> str:
    """Classify only when the declared target actually ran and produced evidence.

    JUnit case names are matched by the function component after ``::``. A
    non-target failure, a missing target, a skipped target, an empty report or a
    collection error never becomes a red/green success.
    """
    if mode not in {"red", "green"}:
        raise ValidationError("mode must be red or green")
    targets = {item.strip() for item in target_tests if item.strip()}
    if not targets:
        return RUN_UNVERIFIED
    if parsed.errors:
        return RUN_ERROR
    target_rows: dict[str, list[RunCase]] = {name: [] for name in targets}
    outside_failures = 0
    for case in parsed.cases:
        name = _case_function(case.nodeid)
        if name in target_rows:
            target_rows[name].append(case)
        elif case.status in {"failed", "error", "skipped"}:
            outside_failures += 1
    if outside_failures:
        return RUN_UNVERIFIED
    if any(len(rows) != 1 for rows in target_rows.values()):
        return RUN_UNVERIFIED
    rows = [target_rows[name][0] for name in sorted(targets)]
    if any(case.status == "error" for case in rows):
        return RUN_ERROR
    if any(case.status == "skipped" for case in rows):
        return RUN_UNVERIFIED
    if mode == "red":
        if exit_code == 0 and all(case.status == "passed" for case in rows):
            return RUN_UNEXPECTED_PASS
        failed = [case for case in rows if case.status == "failed"]
        if exit_code != 0 and len(failed) == len(rows):
            if all(_assertion_failure(case) for case in failed):
                return RUN_REPRODUCED
            return RUN_UNVERIFIED
        return RUN_UNVERIFIED if any(case.status == "passed" for case in rows) else RUN_ERROR
    if exit_code == 0 and all(case.status == "passed" for case in rows):
        return RUN_PASSED
    if any(case.status == "failed" for case in rows):
        return RUN_STILL_FAILING
    return RUN_UNVERIFIED


def _count(suite: ET.Element, name: str) -> int:
    try:
        return max(0, int(suite.attrib.get(name, "0")))
    except (TypeError, ValueError):
        return 0


def _case_function(nodeid: str) -> str:
    return nodeid.rsplit("::", 1)[-1].strip()


def _assertion_failure(case: RunCase) -> bool:
    """Accept only an assertion failure, not a keyword inside another error.

    pytest's JUnit XML does not always carry a ``type`` attribute, so the
    traceback's exception line is the primary fallback. ``AssertionError`` from
    ``assert`` or an explicit raise is accepted; ``ValueError("assert failed")``,
    ``Failed("assert failed")`` and other exceptions are not.
    """
    if case.failure_type:
        return _is_assertion_type(case.failure_type)
    detail = case.failure_text or case.message
    if not detail.strip():
        return False
    exception_lines = _EXCEPTION_LINE.findall(detail)
    if exception_lines:
        return _is_assertion_type(exception_lines[-1])
    if _PYTEST_ASSERT_LINE.search(detail):
        return True
    head = detail.strip().splitlines()[0].strip()
    return bool(head.startswith("assert ") or _is_assertion_type(head.split(":", 1)[0]))


def _is_assertion_type(value: str) -> bool:
    normalized = value.strip().strip("'\"").rsplit(".", 1)[-1]
    return normalized == "AssertionError"


_EXCEPTION_LINE = re.compile(
    r"(?m)^E\s+([A-Za-z_][\w.]*)(?::(?:\s|$)|$)"
)
_PYTEST_ASSERT_LINE = re.compile(r"(?m)^E\s+assert\b")


def summarize_run(status: str, parsed: ParsedJUnit) -> str:
    labels = {
        RUN_REPRODUCED: "目标断言在缺陷快照上按预期失败",
        RUN_PASSED: "同一测试在修复快照上通过",
        RUN_UNEXPECTED_PASS: "测试在缺陷快照上意外通过，未复现目标缺陷",
        RUN_STILL_FAILING: "同一测试在修复快照上仍然失败",
        RUN_ERROR: "测试收集或执行出错",
        RUN_UNVERIFIED: "目标测试未获得可验证结果，不能判定通过或复现",
        RUN_STALE: "测试版本在执行期间已更新，本次结果不用于当前版本",
        RUN_INTERRUPTED: "执行进程中断，未形成结论",
    }
    return (
        f"{labels.get(status, status)}；pytest 收集 {parsed.tests} 例，"
        f"失败 {parsed.failures}，错误 {parsed.errors}，跳过 {parsed.skipped}。"
    )
