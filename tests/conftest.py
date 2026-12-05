from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from test_foundry.adapters.db import Database, SQLAlchemyStore
from test_foundry.adapters.pytest_runner import LocalPytestRunner
from test_foundry.adapters.source_fs import FileSystemSourceImporter
from test_foundry.app.assistant import AssistantService
from test_foundry.app.service import FoundryService
from test_foundry.config import Settings
from test_foundry.domain.records import Project

REPO_ROOT = Path(__file__).resolve().parents[1]
DEMO_ROOT = REPO_ROOT / "data"
IMPORT_ROOT = DEMO_ROOT

TEST_CONTENT = '''import pytest

from demo_shop.shipping import shipping_fee


def test_member_shipping_boundary(member_cases):
    for total, expected in member_cases:
        assert shipping_fee(total, member=True) == expected
'''

FIXTURE_CONTENT = '''import pytest


@pytest.fixture
def member_cases():
    return [(2999, 300), (3000, 0), (5000, 0)]
'''

PROPOSAL: dict[str, Any] = {
    "judgment": {
        "summary": "会员 3000 分免运边界缺少断言，缺陷版会把 300 当成正确费用。",
        "findings": [
            {
                "behavior": "会员免运从 3000 分开始",
                "risk": "边界回归会让会员在 3000 分仍被收费",
                "priority": "high",
                "refs": ["src/demo_shop/shipping.py:5-9"],
                "uncertain": False,
            }
        ],
        "refs": ["src/demo_shop/shipping.py:5-9"],
    },
    "explanation": {
        "summary": "测试同时检查 2999 的收费和 3000 的免运，能抓住阈值写错。",
        "assertion_basis": "2999 -> 300，3000 -> 0，失败来自 shipping_fee 的返回值。",
        "refs": ["src/demo_shop/shipping.py:5-9"],
    },
    "generated": {
        "test_name": "test_member_shipping_boundary",
        "test_content": TEST_CONTENT,
        "fixture_content": FIXTURE_CONTENT,
        "repro_steps": "python -m pytest tests -q",
    },
    "plan": {
        "decision": "draft_new",
        "next_action": "review_edit",
        "refs": ["src/demo_shop/shipping.py:5-9"],
    },
}


class ScriptedModel:
    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def complete_json(
        self, *, messages: list[dict[str, str]], schema_name: str
    ) -> dict[str, object]:
        self.calls.append({"messages": messages, "schema_name": schema_name})
        if not self.responses:
            raise AssertionError("unexpected model request")
        return self.responses.pop(0)


class BranchModel:
    """Uses the observed existing-test result to choose a different next tool."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.step = 0

    def complete_json(
        self, *, messages: list[dict[str, str]], schema_name: str
    ) -> dict[str, object]:
        self.calls.append({"messages": messages, "schema_name": schema_name})
        if schema_name == "test_proposal":
            return json.loads(json.dumps(PROPOSAL))
        self.step += 1
        if self.step == 1:
            return {
                "action": "tool",
                "tool": "search_existing_tests",
                "arguments": {},
                "reason": "check for duplicate coverage",
            }
        if self.step == 2:
            observation = messages[-1]["content"]
            if '"id":' in observation:
                return {
                    "action": "tool",
                    "tool": "read_contract",
                    "arguments": {},
                    "reason": "existing test found; compare contract before revising",
                }
            return {
                "action": "tool",
                "tool": "read_source_span",
                "arguments": {"path": "src/demo_shop/shipping.py", "start": 1, "end": 10},
                "reason": "no existing test; read the boundary implementation",
            }
        return {"action": "finish", "reason": "enough evidence for a draft"}


def make_settings(tmp_path: Path, *, timeout: int = 10) -> Settings:
    data_dir = tmp_path / "runtime"
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        data_dir=data_dir,
        database_url=f"sqlite:///{(data_dir / 'test.db').as_posix()}",
        import_root=IMPORT_ROOT,
        run_timeout_seconds=timeout,
        max_model_requests=4,
    )


@pytest.fixture()
def store() -> SQLAlchemyStore:
    database = Database("sqlite:///:memory:")
    database.create_all()
    return SQLAlchemyStore(database)


@pytest.fixture()
def service(tmp_path: Path) -> FoundryService:
    settings = make_settings(tmp_path)
    database = Database(settings.database_url)
    database.create_all()
    return FoundryService(
        store=SQLAlchemyStore(database),
        importer=FileSystemSourceImporter(settings),
        runner=LocalPytestRunner(settings),
        settings=settings,
    )


def make_project(service: FoundryService) -> Project:
    return service.create_project(
        name="Member shipping boundary",
        summary="Members at exactly 3000 minor units should get free shipping.",
        contract="2999 charges 300; 3000 charges 0 for members.",
        defect_path="demo_project/buggy",
        fixed_path="demo_project/fixed",
    )


def add_behavior(service: FoundryService, project: Project):
    return service.add_behavior(
        project_id=project.id,
        title="会员免运从 3000 分开始",
        kind="boundary",
        expected="2999 收 300；3000 收 0，普通用户仍从 5000 免运。",
        source_path="src/demo_shop/shipping.py",
        source_line=5,
        priority="high",
    )


def add_case(service: FoundryService, project: Project, behavior_id: str):
    return service.create_case(
        project_id=project.id,
        behavior_id=behavior_id,
        name="会员免运边界",
        content=TEST_CONTENT,
        fixture_content=FIXTURE_CONTENT,
        repro_steps="python -m pytest tests -q",
        note="fixture",
    )


@pytest.fixture()
def assistant(store: SQLAlchemyStore, tmp_path: Path) -> AssistantService:
    settings = make_settings(tmp_path)
    return AssistantService(
        store=store,
        settings=settings,
        model_factory=lambda _config: ScriptedModel([]),
    )
