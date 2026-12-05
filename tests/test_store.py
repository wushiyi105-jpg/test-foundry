from __future__ import annotations

import threading
import uuid

import pytest
from sqlalchemy import event

from test_foundry.adapters.db import Database, RunKeyConflict, SQLAlchemyStore, VersionConflict
from test_foundry.domain.quality import sha256_text
from test_foundry.domain.records import (
    AIConfig,
    BehaviorNode,
    Project,
    RunCase,
    SourceFile,
    SourceRevision,
    TestCase,
    TestVersion,
    ValidationRun,
)
from tests.conftest import TEST_CONTENT


def now() -> str:
    return "2026-12-05T10:00:00+00:00"


def seed_project(store: SQLAlchemyStore) -> Project:
    project_id = str(uuid.uuid4())
    defect_files = (SourceFile("src/a.py", "VALUE = 1\n", sha256_text("VALUE = 1\n")),)
    fixed_files = (SourceFile("src/a.py", "VALUE = 2\n", sha256_text("VALUE = 2\n")),)
    defect = SourceRevision(str(uuid.uuid4()), project_id, "defect", "d" * 64, defect_files, now())
    fixed = SourceRevision(str(uuid.uuid4()), project_id, "fixed", "f" * 64, fixed_files, now())
    project = Project(project_id, "P", "summary", "contract", defect.id, fixed.id, now())
    store.create_project(project, defect, fixed)
    return project


def seed_case(store: SQLAlchemyStore, project: Project):
    behavior = BehaviorNode(
        str(uuid.uuid4()),
        project.id,
        None,
        "behavior",
        "boundary",
        "expected",
        "src/a.py",
        1,
        "high",
        now(),
    )
    store.add_behavior(behavior)
    case_id = str(uuid.uuid4())
    version = TestVersion(
        str(uuid.uuid4()),
        case_id,
        1,
        TEST_CONTENT,
        "import pytest\n",
        "pytest",
        sha256_text(TEST_CONTENT),
        "digest",
        "note",
        now(),
    )
    case = TestCase(case_id, project.id, behavior.id, "case", 1, "draft", now(), now())
    store.create_case(case, version, "digest")
    return case, version


def run_row(project: Project, case: TestCase, version: TestVersion, key: str) -> ValidationRun:
    return ValidationRun(
        str(uuid.uuid4()),
        project.id,
        case.id,
        version.id,
        project.defect_revision_id,
        "red",
        "queued",
        "pytest",
        None,
        0,
        "waiting",
        "",
        "",
        "",
        key,
        now(),
        None,
        (),
    )


def test_project_and_revision_round_trip(store: SQLAlchemyStore):
    project = seed_project(store)
    loaded = store.get_project(project.id)
    assert loaded == project
    revisions = store.list_revisions(project.id)
    assert {item.label for item in revisions} == {"defect", "fixed"}
    defect = next(item for item in revisions if item.label == "defect")
    assert defect.files[0].path == "src/a.py"
    assert store.get_revision("missing") is None


def test_behavior_and_case_round_trip(store: SQLAlchemyStore):
    project = seed_project(store)
    case, version = seed_case(store, project)
    assert store.get_case(case.id).name == "case"
    assert store.get_version(version.id).content == TEST_CONTENT
    assert [item.version for item in store.list_versions(case.id)] == [1]
    assert store.list_behaviors(project.id)[0].title == "behavior"


def test_save_version_is_compare_and_swap(store: SQLAlchemyStore):
    project = seed_project(store)
    case, _ = seed_case(store, project)
    new_version = TestVersion(
        str(uuid.uuid4()),
        case.id,
        2,
        TEST_CONTENT + "# v2\n",
        "",
        "pytest",
        sha256_text(TEST_CONTENT + "# v2\n"),
        "digest",
        "v2",
        now(),
    )
    updated = store.save_version(case.id, 1, new_version)
    assert updated.current_version == 2
    with pytest.raises(VersionConflict, match="v2"):
        store.save_version(case.id, 1, new_version)


def test_run_key_is_idempotent(store: SQLAlchemyStore):
    project = seed_project(store)
    case, version = seed_case(store, project)
    run = run_row(project, case, version, "same-key")
    first, created = store.create_run(run)
    second, created_again = store.create_run(run)
    assert created is True
    assert created_again is False
    assert first.id == second.id
    assert len(store.list_runs(project.id)) == 1


def test_finish_run_replaces_assertions(store: SQLAlchemyStore):
    project = seed_project(store)
    case, version = seed_case(store, project)
    run, _ = store.create_run(run_row(project, case, version, "finish-key"))
    finished = ValidationRun(
        **{
            **run.__dict__,
            "status": "reproduced",
            "exit_code": 1,
            "summary": "failed as expected",
            "cases": (RunCase("tests.test_regression::test_x", "failed", "assert 300 == 0"),),
        }
    )
    saved = store.finish_run(finished)
    assert saved.status == "reproduced"
    loaded = store.get_run(run.id)
    assert loaded is not None
    assert loaded.cases[0].message == "assert 300 == 0"


def test_settings_and_ai_config(store: SQLAlchemyStore):
    assert store.get_setting("x") is None
    store.set_setting("x", "1")
    store.set_setting("x", "2")
    assert store.get_setting("x") == "2"
    config = AIConfig("default", "http://localhost:9/v1", "model", "cipher", None, now())
    store.save_ai_config(config)
    loaded = store.get_ai_config()
    assert loaded is not None
    assert loaded.model == "model"
    store.delete_ai_config()
    assert store.get_ai_config() is None


def test_update_assistant_task(store: SQLAlchemyStore):
    from dataclasses import replace

    from test_foundry.domain.records import AssistantTask

    project = seed_project(store)
    task = AssistantTask(
        str(uuid.uuid4()),
        project.id,
        "b",
        project.defect_revision_id,
        "prepared",
        0,
        "{}",
        "[]",
        "{}",
        None,
        now(),
    )
    store.create_assistant_task(task)
    store.update_assistant_task(replace(task, status="completed", request_count=3))
    loaded = store.get_assistant_task(task.id)
    assert loaded is not None
    assert loaded.status == "completed"
    assert loaded.request_count == 3


def test_run_key_conflict_detects_a_different_request(store: SQLAlchemyStore):
    project = seed_project(store)
    case, version = seed_case(store, project)
    first = run_row(project, case, version, "bound-key")
    store.create_run(first)
    second = ValidationRun(
        **{**first.__dict__, "id": str(uuid.uuid4()), "mode": "green"}
    )
    with pytest.raises(RunKeyConflict, match="run_key"):
        store.create_run(second)


def test_recompute_verification_requires_same_target_set(store: SQLAlchemyStore):
    project = seed_project(store)
    case, version = seed_case(store, project)
    red = run_row(project, case, version, "target-red")
    green = run_row(project, case, version, "target-green")
    red = ValidationRun(**{**red.__dict__, "status": "reproduced", "target_nodeids": ("test_x",)})
    green = ValidationRun(
        **{**green.__dict__, "status": "passed", "target_nodeids": ("test_y",)}
    )
    store.create_run(red)
    store.create_run(green)
    store.finish_run(red)
    store.finish_run(green)
    assert store.recompute_case_status(case.id) == "draft"
    same_green = ValidationRun(
        **{**run_row(project, case, version, "target-green-same").__dict__,
           "status": "passed", "target_nodeids": ("test_x",)}
    )
    store.create_run(same_green)
    store.finish_run(same_green)
    assert store.recompute_case_status(case.id) == "verified"


def test_recover_interrupted_runs_is_visible(store: SQLAlchemyStore):
    project = seed_project(store)
    case, version = seed_case(store, project)
    run = run_row(project, case, version, "interrupted-key")
    store.create_run(run)
    assert store.recover_interrupted_runs() == 1
    loaded = store.get_run(run.id)
    assert loaded is not None
    assert loaded.status == "interrupted"


def test_assistant_task_claim_is_atomic(store: SQLAlchemyStore):
    from test_foundry.domain.records import AssistantTask

    project = seed_project(store)
    task = AssistantTask(
        str(uuid.uuid4()),
        project.id,
        "b",
        project.defect_revision_id,
        "prepared",
        0,
        "{}",
        "[]",
        "{}",
        None,
        now(),
    )
    store.create_assistant_task(task)
    first, claimed_first = store.claim_assistant_task(task.id)
    second, claimed_second = store.claim_assistant_task(task.id)
    assert claimed_first is True
    assert claimed_second is False
    assert first is not None and first.status == "running"
    assert second is not None and second.status == "running"


def test_apply_assistant_task_is_idempotent(store: SQLAlchemyStore):
    from test_foundry.domain.records import AssistantTask

    project = seed_project(store)
    task = AssistantTask(
        str(uuid.uuid4()),
        project.id,
        "b",
        project.defect_revision_id,
        "completed",
        1,
        "{}",
        "[]",
        "{}",
        None,
        now(),
    )
    store.create_assistant_task(task)
    case_id = str(uuid.uuid4())
    case = TestCase(case_id, project.id, "b", "case", 1, "draft", now(), now())
    version = TestVersion(
        str(uuid.uuid4()),
        case_id,
        1,
        TEST_CONTENT,
        "",
        "pytest",
        sha256_text(TEST_CONTENT),
        "digest",
        "note",
        now(),
    )
    first_case, first_version = store.apply_assistant_task(
        task.id, case, version, expected_version=None
    )
    second_case, second_version = store.apply_assistant_task(
        task.id, case, version, expected_version=None
    )
    assert first_version.id == second_version.id
    assert first_case.id == second_case.id
    assert store.get_case(case_id) is not None
    assert len(store.list_versions(case_id)) == 1
    assert store.get_assistant_task(task.id).applied_version_id == version.id


def test_create_run_rejects_stale_confirmation_after_concurrent_update(tmp_path):
    database = Database(f"sqlite:///{(tmp_path / 'race.db').as_posix()}")
    database.create_all()
    store = SQLAlchemyStore(database)
    project = seed_project(store)
    case, version = seed_case(store, project)
    next_version = TestVersion(
        str(uuid.uuid4()),
        case.id,
        2,
        TEST_CONTENT + "# concurrent\n",
        "",
        "pytest",
        sha256_text(TEST_CONTENT + "# concurrent\n"),
        "digest",
        "concurrent",
        now(),
    )
    locked = threading.Event()
    release = threading.Event()
    errors: list[BaseException] = []
    result: dict[str, object] = {}

    def pause_writer(
        conn: object, cursor: object, statement: str, parameters: object, context: object, executemany: object
    ) -> None:
        del conn, cursor, parameters, context, executemany
        if (
            threading.current_thread().name == "version-writer"
            and "UPDATE TEST_CASES" in str(statement).upper()
        ):
            locked.set()
            assert release.wait(5)

    event.listen(database.engine, "before_cursor_execute", pause_writer)

    def write_version() -> None:
        try:
            store.save_version(case.id, 1, next_version)
        except BaseException as exc:
            errors.append(exc)

    def read_old_confirmation() -> None:
        try:
            result["value"] = store.create_run(
                run_row(project, case, version, "stale-race"),
                expected_case_version=1,
                expected_test_sha256=version.test_sha256,
                expected_revision_digest="d" * 64,
            )
        except BaseException as exc:
            errors.append(exc)

    writer = threading.Thread(target=write_version, name="version-writer")
    writer.start()
    assert locked.wait(5)
    reader = threading.Thread(target=read_old_confirmation, name="old-confirmation")
    reader.start()
    release.set()
    writer.join(5)
    reader.join(5)
    event.remove(database.engine, "before_cursor_execute", pause_writer)
    assert not writer.is_alive()
    assert not reader.is_alive()
    assert "value" not in result
    assert errors
    assert "已更新" in str(errors[0])
    assert store.list_runs(project.id) == []
