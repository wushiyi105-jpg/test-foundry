from __future__ import annotations

from pathlib import Path

import pytest

from test_foundry.adapters.db import Database, SQLAlchemyStore
from test_foundry.adapters.pytest_runner import LocalPytestRunner
from test_foundry.adapters.source_fs import FileSystemSourceImporter
from test_foundry.app.service import FoundryService
from test_foundry.config import Settings
from test_foundry.domain.quality import ValidationError, parse_junit
from test_foundry.domain.records import SourceFile
from tests.conftest import DEMO_ROOT, FIXTURE_CONTENT, TEST_CONTENT, make_settings


def _settings_for(root: Path, tmp_path: Path) -> Settings:
    data_dir = tmp_path / "runtime"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        data_dir=data_dir,
        database_url=f"sqlite:///{(data_dir / 'test.db').as_posix()}",
        import_root=root,
        run_timeout_seconds=20,
        max_model_requests=4,
    )


def _make_source(root: Path) -> None:
    (root / "src").mkdir(parents=True)
    (root / "tests").mkdir(parents=True)
    (root / "src" / "demo.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "tests" / "test_existing.py").write_text(
        "def test_existing():\n    assert True\n", encoding="utf-8"
    )
    (root / "tests" / "test_regression.py").write_text(
        "def test_regression():\n    assert True\n", encoding="utf-8"
    )
    (root / "tests" / "conftest.py").write_text(
        "import pytest\n\n\n@pytest.fixture\ndef member_cases():\n    return [(2999, 300), (3000, 0)]\n",
        encoding="utf-8",
    )


def test_source_import_keeps_existing_tests_and_internal_file_link(tmp_path: Path):
    root = tmp_path / "source"
    _make_source(root)
    (root / "src" / "link.py").symlink_to(root / "src" / "demo.py")
    settings = _settings_for(root, tmp_path)
    revision = FileSystemSourceImporter(settings).import_revision(
        project_id="p1", label="defect", relative_path=".", revision_id="r1"
    )
    paths = {item.path for item in revision.files}
    assert {"tests/test_existing.py", "tests/test_regression.py", "tests/conftest.py"} <= paths
    assert "src/link.py" in paths
    assert "src/demo.py" in paths


def test_source_import_rejects_file_link_outside_root_without_creating_project(tmp_path: Path):
    root = tmp_path / "source"
    _make_source(root)
    outside = tmp_path / "outside.py"
    outside.write_text("SECRET = 'outside'\n", encoding="utf-8")
    (root / "src" / "leak.py").symlink_to(outside)
    settings = _settings_for(root, tmp_path)
    database = Database(settings.database_url)
    database.create_all()
    store = SQLAlchemyStore(database)
    service = FoundryService(
        store=store,
        importer=FileSystemSourceImporter(settings),
        runner=LocalPytestRunner(settings),
        settings=settings,
    )
    with pytest.raises(ValidationError, match="链接越界"):
        service.create_project(
            name="boundary",
            summary="link boundary",
            contract="",
            defect_path=".",
            fixed_path=".",
        )
    assert store.list_projects() == []


def test_source_import_rejects_directory_link(tmp_path: Path):
    root = tmp_path / "source"
    _make_source(root)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("SECRET = 1\n", encoding="utf-8")
    (root / "tests" / "outside").symlink_to(outside, target_is_directory=True)
    settings = _settings_for(root, tmp_path)
    with pytest.raises(ValidationError, match="目录链接越界"):
        FileSystemSourceImporter(settings).import_revision(
            project_id="p1", label="defect", relative_path=".", revision_id="r1"
        )


def _demo_files(label: str) -> tuple[SourceFile, ...]:
    root = DEMO_ROOT / "demo_project" / label
    return tuple(
        SourceFile(
            path=path.relative_to(root).as_posix(),
            content=path.read_text(encoding="utf-8"),
            sha256="",
        )
        for path in sorted(root.rglob("*"))
        if path.is_file()
    )


def test_runner_does_not_overwrite_existing_tests_and_uses_parent_fixture(tmp_path: Path):
    existing = (
        SourceFile(
            "tests/conftest.py",
            "import pytest\n\n\n@pytest.fixture\ndef member_cases():\n"
            "    return [(2999, 300), (3000, 0), (5000, 0)]\n",
            "",
        ),
        SourceFile(
            "tests/test_existing.py",
            "def test_existing():\n    assert True\n",
            "",
        ),
        SourceFile(
            "tests/test_regression.py",
            "def test_regression():\n    assert True\n",
            "",
        ),
    )
    settings = make_settings(tmp_path, timeout=20)
    runner = LocalPytestRunner(settings)
    red = runner.run(
        files=_demo_files("buggy") + existing,
        test_content=TEST_CONTENT,
        fixture_content="",
        target_name="test_member_shipping_boundary",
        target_nodes=("test_member_shipping_boundary",),
    )
    assert red.exit_code != 0
    parsed = parse_junit(red.junit_xml)
    assert [item.nodeid.rsplit("::", 1)[-1] for item in parsed.cases] == [
        "test_member_shipping_boundary"
    ]
    assert "test_existing" not in red.junit_xml

    green = runner.run(
        files=_demo_files("fixed") + existing,
        test_content=TEST_CONTENT,
        fixture_content=FIXTURE_CONTENT,
        target_name="test_member_shipping_boundary",
        target_nodes=("test_member_shipping_boundary",),
    )
    assert green.exit_code == 0
    assert parse_junit(green.junit_xml).cases[0].status == "passed"
