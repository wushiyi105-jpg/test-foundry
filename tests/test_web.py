from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_foundry.adapters.model_api import ModelError
from test_foundry.iface import web
from test_foundry.iface.web import create_app
from test_foundry.ports.services import ExecutionResult
from tests.conftest import (
    FIXTURE_CONTENT,
    PROPOSAL,
    TEST_CONTENT,
    ScriptedModel,
    make_settings,
)


class FakeRunner:
    command = "python -m pytest tests -q --maxfail=5"

    def __init__(self) -> None:
        self.calls = 0

    def run(self, *, files, test_content, fixture_content, target_name, target_nodes=()) -> ExecutionResult:
        self.calls += 1
        source = "\n".join(item.content for item in files)
        if "MEMBER_FREE_SHIPPING_MINOR" in source:
            xml = (
                '<testsuite tests="1" failures="0" errors="0" skipped="0">'
                '<testcase classname="tests.test_regression" name="test_member_shipping_boundary"/>'
                "</testsuite>"
            )
            return ExecutionResult(0, 12, "1 passed", "", xml)
        xml = (
            '<testsuite tests="1" failures="1" errors="0" skipped="0">'
            '<testcase classname="tests.test_regression" name="test_member_shipping_boundary">'
            '<failure message="assert 300 == 0">assert 300 == 0</failure>'
            "</testcase></testsuite>"
        )
        return ExecutionResult(1, 12, "1 failed", "", xml)


@pytest.fixture()
def web_env(tmp_path: Path):
    settings = make_settings(tmp_path, timeout=10)
    app = create_app(settings)
    app.state.service.runner = FakeRunner()
    client = TestClient(app, follow_redirects=False)
    return client, app


def create_project(client: TestClient) -> str:
    response = client.post(
        "/app/projects",
        data={
            "name": "Member shipping boundary",
            "summary": "Members at 3000 should have free shipping.",
            "contract": "2999 charges 300; 3000 charges 0.",
            "defect_path": "demo_project/buggy",
            "fixed_path": "demo_project/fixed",
        },
    )
    assert response.status_code == 303, response.text
    return response.headers["location"].split("?")[0].rsplit("/", 1)[-1]


def create_behavior(client: TestClient, project_id: str) -> str:
    response = client.post(
        f"/app/projects/{project_id}/behaviors",
        data={
            "title": "会员免运从 3000 分开始",
            "kind": "boundary",
            "expected": "2999 收 300；3000 收 0。",
            "source_path": "src/demo_shop/shipping.py",
            "source_line": "5",
            "priority": "high",
            "parent_id": "",
        },
    )
    assert response.status_code == 303
    return response.headers["location"].split("behavior=")[1].split("&")[0]


def create_case(client: TestClient, project_id: str, behavior_id: str) -> str:
    response = client.post(
        f"/app/projects/{project_id}/cases",
        data={"behavior_id": behavior_id, "name": "会员免运边界", "content": TEST_CONTENT},
    )
    assert response.status_code == 303
    return response.headers["location"].split("case=")[1].split("&")[0]


def test_landing_and_empty_dashboard(web_env):
    client, _ = web_env
    landing = client.get("/")
    assert landing.status_code == 200
    assert "把修过的缺陷" in landing.text
    dashboard = client.get("/app")
    assert dashboard.status_code == 200
    assert "还没有测试工件" in dashboard.text


def test_project_creation_validation_and_workspace(web_env):
    client, _ = web_env
    identical = client.post(
        "/app/projects",
        data={
            "name": "Same",
            "summary": "same",
            "contract": "",
            "defect_path": "demo_project/buggy",
            "fixed_path": "demo_project/buggy",
        },
    )
    assert identical.status_code == 200
    assert "内容相同" in identical.text
    project_id = create_project(client)
    behavior_id = create_behavior(client, project_id)
    workspace = client.get(f"/app/projects/{project_id}?behavior={behavior_id}")
    assert workspace.status_code == 200
    assert "会员免运从 3000 分开始" in workspace.text
    assert "DEFECT" in workspace.text


def test_manual_case_and_version_history(web_env):
    client, app = web_env
    project_id = create_project(client)
    behavior_id = create_behavior(client, project_id)
    case_id = create_case(client, project_id, behavior_id)
    workspace = client.get(f"/app/projects/{project_id}?case={case_id}")
    assert "v1 ·" in workspace.text
    response = client.post(
        f"/app/cases/{case_id}/versions",
        data={
            "expected_version": "1",
            "content": TEST_CONTENT + "# v2\n",
            "fixture_content": FIXTURE_CONTENT,
            "repro_steps": "pytest",
            "note": "v2",
        },
    )
    assert response.status_code == 303
    case = app.state.store.get_case(case_id)
    assert case is not None and case.current_version == 2
    history = client.get(f"/app/projects/{project_id}/history?case={case_id}&left=1&right=2")
    assert history.status_code == 200
    assert "# v2" in history.text


def test_red_green_web_flow_and_export(web_env):
    client, app = web_env
    project_id = create_project(client)
    behavior_id = create_behavior(client, project_id)
    case_id = create_case(client, project_id, behavior_id)
    case = app.state.store.get_case(case_id)
    project = app.state.store.get_project(project_id)
    version = app.state.store.list_versions(case_id)[0]
    assert case is not None and project is not None
    red = client.post(
        f"/app/projects/{project_id}/runs",
        data={
            "run_key": "web-red",
            "case_id": case_id,
            "version_id": version.id,
            "revision_id": project.defect_revision_id,
            "mode": "red",
        },
    )
    assert red.status_code == 303
    red_id = red.headers["location"].rsplit("/", 1)[-1]
    detail = client.get(f"/app/runs/{red_id}")
    assert detail.status_code == 200
    assert "目标断言在缺陷快照上按预期失败" in detail.text
    assert "assert 300 == 0" in detail.text
    junit = client.get(f"/exports/runs/{red_id}/junit.xml")
    assert junit.status_code == 200
    assert "testsuite" in junit.text
    test_file = client.get(f"/exports/cases/{case_id}/test.py?version=1")
    assert test_file.status_code == 200
    assert "def test_member_shipping_boundary" in test_file.text

    green = client.post(
        f"/app/projects/{project_id}/runs",
        data={
            "run_key": "web-green",
            "case_id": case_id,
            "version_id": version.id,
            "revision_id": project.fixed_revision_id,
            "mode": "green",
        },
    )
    assert green.status_code == 303
    assert app.state.store.get_case(case_id).status == "verified"


def test_wrong_snapshot_shows_error(web_env):
    client, app = web_env
    project_id = create_project(client)
    behavior_id = create_behavior(client, project_id)
    case_id = create_case(client, project_id, behavior_id)
    project = app.state.store.get_project(project_id)
    version = app.state.store.list_versions(case_id)[0]
    assert project is not None
    response = client.post(
        f"/app/projects/{project_id}/runs",
        data={
            "run_key": "wrong",
            "case_id": case_id,
            "version_id": version.id,
            "revision_id": project.fixed_revision_id,
            "mode": "red",
        },
    )
    assert response.status_code == 303
    assert "error=" in response.headers["location"]


def test_stale_page_cannot_run_an_old_version(web_env):
    client, app = web_env
    project_id = create_project(client)
    behavior_id = create_behavior(client, project_id)
    case_id = create_case(client, project_id, behavior_id)
    project = app.state.store.get_project(project_id)
    version = app.state.store.list_versions(case_id)[0]
    defect = app.state.store.get_revision(project.defect_revision_id) if project else None
    assert project is not None and defect is not None
    app.state.service.save_version(
        case_id=case_id,
        expected_version=1,
        content=TEST_CONTENT + "# newer\n",
        fixture_content=FIXTURE_CONTENT,
        repro_steps="pytest",
        note="newer",
    )
    response = client.post(
        f"/app/projects/{project_id}/runs",
        data={
            "run_key": "stale-page",
            "case_id": case_id,
            "version_id": version.id,
            "revision_id": project.defect_revision_id,
            "mode": "red",
            "expected_case_version": "1",
            "expected_test_sha256": version.test_sha256,
            "expected_revision_digest": defect.digest,
        },
    )
    assert response.status_code == 303
    assert "error=" in response.headers["location"]
    assert app.state.store.list_runs(project_id, case_id) == []



def test_settings_profile_and_ai_masking(web_env, monkeypatch):
    client, app = web_env
    assert client.post("/app/me", data={"name": "Dazhao", "handle": "@x", "phone": "1", "bench": "Bench"}).status_code == 303
    assert "Dazhao" in client.get("/app/me").text
    assert client.post("/app/settings", data={"default_mode": "green", "density": "compact", "timezone": "UTC"}).status_code == 303
    assert "UTC" in client.get("/app/settings").text
    save = client.post(
        "/app/settings/ai",
        data={"base_url": "https://example.com/v1", "model": "demo-model", "api_key": "sk-secret-value"},
    )
    assert save.status_code == 303
    config = app.state.store.get_ai_config()
    assert config is not None and config.verified_at is None
    page = client.get("/app/settings/ai")
    assert "sk-secret-value" not in page.text
    assert "••••" in page.text

    class FakeConnectionClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def test_connection(self):
            return "连接成功"

    monkeypatch.setattr(web, "OpenAICompatibleClient", FakeConnectionClient)
    tested = client.post("/app/settings/ai/test")
    assert tested.status_code == 303
    assert app.state.store.get_ai_config().verified_at is not None


def test_ai_config_save_does_not_call_model(web_env, monkeypatch):
    client, app = web_env
    calls = []

    class NoCallClient:
        def __init__(self, **kwargs):
            pass

        def complete_json(self, **kwargs):
            calls.append(kwargs)
            raise ModelError("must not be called")

    monkeypatch.setattr(web, "OpenAICompatibleClient", NoCallClient)
    response = client.post(
        "/app/settings/ai",
        data={"base_url": "https://example.com/v1", "model": "demo", "api_key": "sk-key"},
    )
    assert response.status_code == 303
    assert calls == []


def test_assistant_scope_run_and_apply(web_env):
    client, app = web_env
    project_id = create_project(client)
    behavior_id = create_behavior(client, project_id)
    model = ScriptedModel(
        [
            {"action": "finish", "reason": "enough"},
            json.loads(json.dumps(PROPOSAL)),
        ]
    )
    app.state.assistant.model_factory = lambda _config: model
    response = client.post(
        "/app/assistant/tasks",
        data={"project_id": project_id, "behavior_id": behavior_id, "target_case_id": ""},
    )
    assert response.status_code == 303
    task_url = response.headers["location"]
    scope = client.get(task_url)
    assert scope.status_code == 200
    assert "发送范围确认" in scope.text
    assert "尚未发送" in scope.text
    assert model.calls == []
    task_id = task_url.split("task=")[1]
    run = client.post(f"/app/assistant/{task_id}/run")
    assert run.status_code == 303
    assert run.headers["location"].count("?") == 1
    assert "?notice=" in run.headers["location"] or "&notice=" in run.headers["location"]
    proposal = client.get(f"/app/assistant?task={task_id}")
    assert "判断、解释与候选测试" in proposal.text
    assert "会员 3000 分免运边界" in proposal.text
    apply = client.post(f"/app/assistant/{task_id}/apply")
    assert apply.status_code == 303
    assert apply.headers["location"].count("?") == 1
    applied = client.get(f"/app/assistant?task={task_id}")
    assert "已应用" in applied.text
    assert len(app.state.store.list_cases(project_id)) == 1


def test_assistant_confirmation_page_explains_unsandboxed_runner(web_env):
    client, app = web_env
    project_id = create_project(client)
    behavior_id = create_behavior(client, project_id)
    case_id = create_case(client, project_id, behavior_id)
    response = client.post(
        "/app/assistant/tasks",
        data={
            "project_id": project_id,
            "behavior_id": behavior_id,
            "target_case_id": case_id,
            "validation_authorized": "true",
        },
    )
    assert response.status_code == 303
    task_url = response.headers["location"]
    task_id = task_url.split("task=")[1]
    task = app.state.store.get_assistant_task(task_id)
    plan = json.loads(task.context_json)["validation_plan"]
    page = client.get(task_url)
    assert page.status_code == 200
    assert "计划摘要" in page.text
    assert plan["plan_digest"] in page.text
    assert "执行边界" in page.text
    assert "不是文件系统沙箱" in page.text
    assert "不隔离网络" in page.text
    assert "只运行你信任的代码" in page.text
    assert "受控 runner 不访问模型或外网" not in page.text


def test_not_found(web_env):
    client, _ = web_env
    response = client.get("/app/runs/nope")
    assert response.status_code == 404
    assert "没有这件工件" in response.text
