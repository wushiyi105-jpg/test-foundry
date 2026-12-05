from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect
from sqlalchemy.pool import NullPool

from tests.conftest import REPO_ROOT


def alembic_config(tmp_path: Path) -> tuple[Config, str]:
    database_path = tmp_path / "migration.db"
    url = f"sqlite:///{database_path.as_posix()}"
    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(REPO_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config, url


def test_empty_database_migrates_to_current_schema(tmp_path: Path, monkeypatch):
    config, url = alembic_config(tmp_path)
    monkeypatch.setenv("TEST_FOUNDRY_DATABASE_URL", url)
    command.upgrade(config, "head")
    engine = create_engine(url, poolclass=NullPool)
    try:
        tables = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert {
        "projects",
        "source_revisions",
        "source_files",
        "behavior_nodes",
        "test_cases",
        "test_versions",
        "validation_runs",
        "run_cases",
        "assistant_tasks",
        "ai_configs",
        "settings",
    } <= tables


def test_migration_can_downgrade_and_upgrade_again(tmp_path: Path, monkeypatch):
    config, url = alembic_config(tmp_path)
    monkeypatch.setenv("TEST_FOUNDRY_DATABASE_URL", url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    engine = create_engine(url, poolclass=NullPool)
    try:
        assert "projects" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()
    command.upgrade(config, "head")
    engine = create_engine(url, poolclass=NullPool)
    try:
        assert "projects" in inspect(engine).get_table_names()
    finally:
        engine.dispose()
