from __future__ import annotations

import json

import pytest

from test_foundry.app.service import FoundryService, default_test_template
from test_foundry.domain.quality import CASE_DRAFT, CASE_VERIFIED, ValidationError
from test_foundry.ports.services import ExecutionResult
from tests.conftest import (
    FIXTURE_CONTENT,
    TEST_CONTENT,
    add_behavior,
    add_case,
    make_project,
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
            return ExecutionResult(0, 20, "1 passed", "", xml)
        xml = (
            '<testsuite tests="1" failures="1" errors="0" skipped="0">'
            '<testcase classname="tests.test_regression" name="test_member_shipping_boundary">'
            '<failure message="assert 300 == 0">assert 300 == 0</failure>'
            "</testcase></testsuite>"
        )
        return ExecutionResult(1, 20, "1 failed", "", xml)


def test_demo_import_creates_two_distinct_revisions(service: FoundryService):
    project = make_project(service)
    revisions = service.store.list_revisions(project.id)
    assert {item.label for item in revisions} == {"defect", "fixed"}
    assert revisions[0].digest != revisions[1].digest
    assert any(item.path.endswith("shipping.py") for item in revisions[0].files)


def test_identical_snapshots_are_rejected(service: FoundryService):
    with pytest.raises(ValidationError, match="内容相同"):
        service.create_project(
            name="Same",
            summary="same",
            contract="",
            defect_path="demo_project/buggy",
            fixed_path="demo_project/buggy",
        )


def test_source_path_traversal_rejected(service: FoundryService):
    with pytest.raises(ValidationError, match="超出"):
        service.create_project(
            name="Escape",
            summary="bad path",
            contract="",
            defect_path="../../",
            fixed_path="demo_project/fixed",
        )


def test_add_behavior_validates_source_and_priority(service: FoundryService):
    project = make_project(service)
    with pytest.raises(ValidationError, match="优先级"):
        service.add_behavior(
            project_id=project.id,
            title="bad",
            kind="behavior",
            expected="x",
            source_path="src/demo_shop/shipping.py",
            source_line=1,
            priority="urgent",
        )
    behavior = add_behavior(service, project)
    assert behavior.source_path.endswith("shipping.py")


def test_manual_case_rejects_non_test_python(service: FoundryService):
    project = make_project(service)
    behavior = add_behavior(service, project)
    with pytest.raises(ValidationError, match="test_ function"):
        service.create_case(
            project_id=project.id,
            behavior_id=behavior.id,
            name="bad",
            content="def helper():\n    return 1\n",
        )


def test_red_green_runs_verify_only_current_version(service: FoundryService):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    fake = FakeRunner()
    service.runner = fake
    version = service.store.list_versions(case.id)[0]
    red, created = service.start_run(
        project_id=project.id,
        case_id=case.id,
        version_id=version.id,
        revision_id=project.defect_revision_id,
        mode="red",
        run_key="red-1",
    )
    assert created and red.status == "reproduced"
    assert "assert 300 == 0" in red.cases[0].message
    green, _ = service.start_run(
        project_id=project.id,
        case_id=case.id,
        version_id=version.id,
        revision_id=project.fixed_revision_id,
        mode="green",
        run_key="green-1",
    )
    assert green.status == "passed"
    assert service.store.get_case(case.id).status == CASE_VERIFIED
    assert fake.calls == 2


def test_duplicate_run_key_does_not_execute_again(service: FoundryService):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    fake = FakeRunner()
    service.runner = fake
    version = service.store.list_versions(case.id)[0]
    args = dict(
        project_id=project.id,
        case_id=case.id,
        version_id=version.id,
        revision_id=project.defect_revision_id,
        mode="red",
        run_key="same",
    )
    first, created = service.start_run(**args)
    second, created_again = service.start_run(**args)
    assert created and not created_again
    assert first.id == second.id
    assert fake.calls == 1


def test_wrong_snapshot_for_mode_is_rejected(service: FoundryService):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version = service.store.list_versions(case.id)[0]
    with pytest.raises(ValidationError, match="缺陷验证"):
        service.start_run(
            project_id=project.id,
            case_id=case.id,
            version_id=version.id,
            revision_id=project.fixed_revision_id,
            mode="red",
            run_key="wrong",
        )


def test_old_version_red_green_does_not_verify_new_version(service: FoundryService):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    service.runner = FakeRunner()
    v1 = service.store.list_versions(case.id)[0]
    service.start_run(
        project_id=project.id,
        case_id=case.id,
        version_id=v1.id,
        revision_id=project.defect_revision_id,
        mode="red",
        run_key="v1-red",
    )
    service.start_run(
        project_id=project.id,
        case_id=case.id,
        version_id=v1.id,
        revision_id=project.fixed_revision_id,
        mode="green",
        run_key="v1-green",
    )
    updated = service.save_version(
        case_id=case.id,
        expected_version=1,
        content=TEST_CONTENT + "# changed\n",
        fixture_content=FIXTURE_CONTENT,
        repro_steps="pytest",
        note="v2",
    )
    assert updated.current_version == 2
    assert service.store.get_case(case.id).status == CASE_DRAFT
    # The old version remains in history; a fresh v2 has no run yet.
    runs = service.store.list_runs(project.id, case.id)
    assert all(run.version_id != service.store.list_versions(case.id)[0].id for run in runs)


def test_export_project_contains_versions_and_runs(service: FoundryService):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    service.runner = FakeRunner()
    version = service.store.list_versions(case.id)[0]
    run, _ = service.start_run(
        project_id=project.id,
        case_id=case.id,
        version_id=version.id,
        revision_id=project.defect_revision_id,
        mode="red",
        run_key="export-red",
    )
    payload = service.export_project(project.id)
    assert payload["format"] == "test-foundry.project.v1"
    assert payload["cases"][0]["case"]["id"] == case.id
    assert payload["cases"][0]["runs"][0]["id"] == run.id
    assert json.dumps(payload, ensure_ascii=False)


def test_default_template_is_valid_python():
    content = default_test_template("会员免运边界")
    assert "def test_" in content
    compile(content, "<template>", "exec")


def test_compare_versions_reports_diff(service: FoundryService):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    service.save_version(
        case_id=case.id,
        expected_version=1,
        content=TEST_CONTENT + "# v2\n",
        fixture_content=FIXTURE_CONTENT,
        repro_steps="pytest",
        note="v2",
    )
    comparison = service.compare_versions(case.id, 1, 2)
    assert any(line.startswith("+") and "v2" in line for line in comparison["diff"])


def test_stale_version_cannot_start_a_run(service: FoundryService):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    v1 = service.store.list_versions(case.id)[0]
    service.save_version(
        case_id=case.id,
        expected_version=1,
        content=TEST_CONTENT + "# v2\n",
        fixture_content=FIXTURE_CONTENT,
        repro_steps="pytest",
        note="v2",
    )
    with pytest.raises(ValidationError, match="已更新"):
        service.start_run(
            project_id=project.id,
            case_id=case.id,
            version_id=v1.id,
            revision_id=project.defect_revision_id,
            mode="red",
            run_key="stale-version",
        )


def test_run_key_cannot_be_reused_for_a_different_request(service: FoundryService):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    service.runner = FakeRunner()
    version = service.store.list_versions(case.id)[0]
    service.start_run(
        project_id=project.id,
        case_id=case.id,
        version_id=version.id,
        revision_id=project.defect_revision_id,
        mode="red",
        run_key="shared-key",
    )
    with pytest.raises(ValidationError, match="run_key"):
        service.start_run(
            project_id=project.id,
            case_id=case.id,
            version_id=version.id,
            revision_id=project.fixed_revision_id,
            mode="green",
            run_key="shared-key",
        )


def test_non_target_failure_does_not_verify_case(service: FoundryService):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)

    class NoisyRunner(FakeRunner):
        def run(self, *, files, test_content, fixture_content, target_name, target_nodes=()):
            xml = (
                '<testsuite tests="2" failures="2" errors="0" skipped="0">'
                '<testcase classname="tests.test_regression" name="test_member_shipping_boundary">'
                '<failure message="assert 300 == 0">assert 300 == 0</failure></testcase>'
                '<testcase classname="tests.test_regression" name="test_other">'
                '<failure message="assert 1 == 2">assert 1 == 2</failure></testcase>'
                "</testsuite>"
            )
            return ExecutionResult(1, 10, "2 failed", "", xml)

    service.runner = NoisyRunner()
    version = service.store.list_versions(case.id)[0]
    run, _ = service.start_run(
        project_id=project.id,
        case_id=case.id,
        version_id=version.id,
        revision_id=project.defect_revision_id,
        mode="red",
        run_key="noisy-red",
    )
    assert run.status == "unverified"
    assert service.store.get_case(case.id).status == CASE_DRAFT


def test_timeout_is_error_even_if_junit_is_truncated(service: FoundryService):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version = service.store.list_versions(case.id)[0]

    class TimeoutRunner(FakeRunner):
        def run(self, *, files, test_content, fixture_content, target_name, target_nodes=()):
            return ExecutionResult(
                124,
                1000,
                "[输出已截断]",
                "执行超过 1s，已终止进程树。\n[输出已截断]",
                "",
                timed_out=True,
                stdout_truncated=True,
                junit_truncated=True,
            )

    service.runner = TimeoutRunner()
    run, _ = service.start_run(
        project_id=project.id,
        case_id=case.id,
        version_id=version.id,
        revision_id=project.defect_revision_id,
        mode="red",
        run_key="timeout-red",
    )
    assert run.status == "error"
    assert "终止进程树" in run.summary
    assert service.store.get_case(case.id).status == CASE_DRAFT


def test_version_change_during_run_marks_result_stale(service: FoundryService):
    project = make_project(service)
    behavior = add_behavior(service, project)
    case = add_case(service, project, behavior.id)
    version = service.store.list_versions(case.id)[0]

    class MutatingRunner(FakeRunner):
        def run(self, *, files, test_content, fixture_content, target_name, target_nodes=()):
            service.save_version(
                case_id=case.id,
                expected_version=1,
                content=TEST_CONTENT + "# concurrent v2\n",
                fixture_content=FIXTURE_CONTENT,
                repro_steps="pytest",
                note="concurrent",
            )
            return super().run(
                files=files,
                test_content=test_content,
                fixture_content=fixture_content,
                target_name=target_name,
                target_nodes=target_nodes,
            )

    service.runner = MutatingRunner()
    run, _ = service.start_run(
        project_id=project.id,
        case_id=case.id,
        version_id=version.id,
        revision_id=project.defect_revision_id,
        mode="red",
        run_key="mutating",
    )
    assert run.status == "stale"
    assert service.store.get_case(case.id).current_version == 2
    assert service.store.get_case(case.id).status == CASE_DRAFT
