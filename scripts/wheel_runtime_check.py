from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

import test_foundry
from test_foundry.config import Settings
from test_foundry.iface.web import create_app

BUGGY_SOURCE = '''MEMBER_FEE_MINOR = 300
STANDARD_FEE_MINOR = 500
FREE_SHIPPING_MINOR = 5_000


def shipping_fee(total_minor: int, member: bool = False) -> int:
    if total_minor < 0:
        raise ValueError("total_minor must be non-negative")
    if total_minor >= FREE_SHIPPING_MINOR:
        return 0
    return MEMBER_FEE_MINOR if member else STANDARD_FEE_MINOR
'''

FIXED_SOURCE = '''MEMBER_FEE_MINOR = 300
STANDARD_FEE_MINOR = 500
MEMBER_FREE_SHIPPING_MINOR = 3_000
STANDARD_FREE_SHIPPING_MINOR = 5_000


def shipping_fee(total_minor: int, member: bool = False) -> int:
    if total_minor < 0:
        raise ValueError("total_minor must be non-negative")
    threshold = MEMBER_FREE_SHIPPING_MINOR if member else STANDARD_FREE_SHIPPING_MINOR
    if total_minor >= threshold:
        return 0
    return MEMBER_FEE_MINOR if member else STANDARD_FEE_MINOR
'''

TEST_CONTENT = '''from demo_shop.shipping import shipping_fee


def test_member_shipping_boundary(member_cases):
    for total, expected in member_cases:
        assert shipping_fee(total, member=True) == expected
'''

FIXTURE_CONTENT = '''import pytest


@pytest.fixture
def member_cases():
    return [(2999, 300), (3000, 0), (5000, 0)]
'''


def _sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _package_digest(package_root: Path) -> str:
    lines: list[str] = []
    for path in sorted(package_root.rglob("*")):
        if not path.is_file() or path.suffix == ".pyc" or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(package_root).as_posix()
        lines.append(f"{relative}:{_sha256_file(path)}")
    return _sha256_bytes("\n".join(lines).encode("utf-8"))


def _write_snapshot(root: Path, name: str, source: str) -> str:
    source_dir = root / name
    module_dir = source_dir / "src" / "demo_shop"
    module_dir.mkdir(parents=True)
    (module_dir / "__init__.py").write_text("", encoding="utf-8")
    (module_dir / "shipping.py").write_text(source, encoding="utf-8")
    return name


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    package_root = Path(test_foundry.__file__).resolve().parent
    package_path = package_root.as_posix()
    _require("site-packages" in package_root.parts, f"package is not from site-packages: {package_path}")
    _require(os.environ.get("PYTHONPATH", "") == "", "PYTHONPATH must be empty in the clean wheel runtime")
    _require(test_foundry.__version__ == "0.1.7", f"unexpected version: {test_foundry.__version__}")

    requirements = importlib.metadata.requires("test-foundry") or []
    _require(
        any(item.lower().startswith("pytest") for item in requirements),
        f"wheel metadata lacks a runtime pytest dependency: {requirements}",
    )

    with tempfile.TemporaryDirectory(prefix="tf-wheel-runtime-") as raw_root:
        root = Path(raw_root)
        sources = root / "sources"
        sources.mkdir()
        defect_path = _write_snapshot(sources, "defect", BUGGY_SOURCE)
        fixed_path = _write_snapshot(sources, "fixed", FIXED_SOURCE)
        settings = Settings(
            data_dir=root / "runtime",
            database_url=f"sqlite:///{(root / 'runtime' / 'test-foundry.db').as_posix()}",
            import_root=sources,
            run_timeout_seconds=30,
        )
        app = create_app(settings)
        service = app.state.service

        project = service.create_project(
            name="Wheel runtime member shipping boundary",
            summary="Members at exactly 3000 minor units should get free shipping.",
            contract="2999 charges 300; 3000 charges 0 for members.",
            defect_path=defect_path,
            fixed_path=fixed_path,
        )
        behavior = service.add_behavior(
            project_id=project.id,
            title="Member free shipping starts at 3000",
            kind="boundary",
            expected="2999 charges 300; 3000 charges 0 for members.",
            source_path="src/demo_shop/shipping.py",
            source_line=8,
            priority="high",
        )
        case = service.create_case(
            project_id=project.id,
            behavior_id=behavior.id,
            name="test_member_shipping_boundary",
            content=TEST_CONTENT,
            fixture_content=FIXTURE_CONTENT,
            repro_steps="python -m pytest tests -q",
            note="wheel runtime clean-install acceptance",
        )
        version = service.store.list_versions(case.id)[0]

        red, red_created = service.start_run(
            project_id=project.id,
            case_id=case.id,
            version_id=version.id,
            revision_id=project.defect_revision_id,
            mode="red",
            run_key="wheel-runtime-red",
        )
        green, green_created = service.start_run(
            project_id=project.id,
            case_id=case.id,
            version_id=version.id,
            revision_id=project.fixed_revision_id,
            mode="green",
            run_key="wheel-runtime-green",
        )
        verified_case = service.store.get_case(case.id)

        red_junit = output_dir / "junit-red.xml"
        green_junit = output_dir / "junit-green.xml"
        red_junit.write_text(red.junit_xml, encoding="utf-8")
        green_junit.write_text(green.junit_xml, encoding="utf-8")

        checks = {
            "red_created": red_created,
            "red_reproduced": red.status == "reproduced",
            "red_exit_nonzero": red.exit_code is not None and red.exit_code != 0,
            "red_target_assertion": "assert 300 == 0" in red.junit_xml
            and "test_member_shipping_boundary" in red.junit_xml,
            "green_created": green_created,
            "green_passed": green.status == "passed",
            "green_exit_zero": green.exit_code == 0,
            "same_test_version": red.version_id == version.id and green.version_id == version.id,
            "case_verified": verified_case is not None and verified_case.status == "verified",
        }
        _require(all(checks.values()), f"wheel runtime red/green checks failed: {checks}")

        payload = {
            "format": "test-foundry.wheel-runtime.v1",
            "version": test_foundry.__version__,
            "interpreter": sys.executable,
            "sys_prefix": sys.prefix,
            "package_path": package_path,
            "package_sha256": _package_digest(package_root),
            "pytest_version": pytest.__version__,
            "pytest_path": str(Path(pytest.__file__).resolve()),
            "runtime_requirements": requirements,
            "pythonpath": os.environ.get("PYTHONPATH", ""),
            "project_id": project.id,
            "case_id": case.id,
            "version_id": version.id,
            "defect_revision_id": project.defect_revision_id,
            "fixed_revision_id": project.fixed_revision_id,
            "test_sha256": version.test_sha256,
            "case_status": verified_case.status if verified_case else None,
            "checks": checks,
            "red": {
                "status": red.status,
                "exit_code": red.exit_code,
                "summary": red.summary,
                "target_nodeids": list(red.target_nodeids),
                "junit_path": str(red_junit),
                "junit_sha256": _sha256_file(red_junit),
            },
            "green": {
                "status": green.status,
                "exit_code": green.exit_code,
                "summary": green.summary,
                "target_nodeids": list(green.target_nodeids),
                "junit_path": str(green_junit),
                "junit_sha256": _sha256_file(green_junit),
            },
        }
        result_path = output_dir / "result.json"
        result_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
