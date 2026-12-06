from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    database_url: str
    import_root: Path
    app_name: str = "Test Foundry"
    author_name: str = "Dazhao"
    author_phone: str = "17382987315"
    run_timeout_seconds: int = 30
    max_output_bytes: int = 200_000
    max_source_files: int = 100
    max_source_bytes: int = 200_000
    max_test_bytes: int = 50_000
    max_model_requests: int = 4
    max_validation_runs: int = 2


def settings_from_env() -> Settings:
    data_dir = Path(os.environ.get("TEST_FOUNDRY_DATA_DIR", "data/runtime")).resolve()
    database_url = os.environ.get(
        "TEST_FOUNDRY_DATABASE_URL", f"sqlite:///{(data_dir / 'test-foundry.db').as_posix()}"
    )
    import_root = Path(os.environ.get("TEST_FOUNDRY_IMPORT_ROOT", "data")).resolve()
    timeout = int(os.environ.get("TEST_FOUNDRY_RUN_TIMEOUT", "30"))
    return Settings(
        data_dir=data_dir,
        database_url=database_url,
        import_root=import_root,
        run_timeout_seconds=timeout,
    )
