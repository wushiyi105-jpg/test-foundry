from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    delete,
    insert,
    literal,
    select,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

from test_foundry.domain.quality import (
    RUN_INTERRUPTED,
    RUN_STALE,
    ValidationError,
    ai_config_generation,
    validation_plan_digest,
)
from test_foundry.domain.records import (
    AIConfig,
    AssistantRequestAuthorization,
    AssistantTask,
    AssistantValidationAuthorization,
    BehaviorNode,
    Project,
    RunCase,
    SourceFile,
    SourceRevision,
    TestCase,
    TestVersion,
    ValidationRun,
)


class VersionConflict(ValidationError):
    pass


class RunKeyConflict(ValidationError):
    pass


class Base(DeclarativeBase):
    pass


class ProjectRow(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    summary: Mapped[str] = mapped_column(Text)
    contract: Mapped[str] = mapped_column(Text)
    defect_revision_id: Mapped[str] = mapped_column(String(36))
    fixed_revision_id: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[str] = mapped_column(String(32))


class SourceRevisionRow(Base):
    __tablename__ = "source_revisions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    label: Mapped[str] = mapped_column(String(16))
    digest: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[str] = mapped_column(String(32))
    __table_args__ = (UniqueConstraint("project_id", "label", name="uq_revision_label"),)


class SourceFileRow(Base):
    __tablename__ = "source_files"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    revision_id: Mapped[str] = mapped_column(String(36), index=True)
    path: Mapped[str] = mapped_column(String(300))
    content: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    __table_args__ = (UniqueConstraint("revision_id", "path", name="uq_revision_path"),)


class BehaviorRow(Base):
    __tablename__ = "behavior_nodes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    title: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20))
    expected: Mapped[str] = mapped_column(Text)
    source_path: Mapped[str] = mapped_column(String(300))
    source_line: Mapped[int] = mapped_column(Integer)
    priority: Mapped[str] = mapped_column(String(10))
    created_at: Mapped[str] = mapped_column(String(32))


class TestCaseRow(Base):
    __tablename__ = "test_cases"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    behavior_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(160))
    current_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[str] = mapped_column(String(32))


class TestVersionRow(Base):
    __tablename__ = "test_versions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    case_id: Mapped[str] = mapped_column(String(36), index=True)
    version: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    fixture_content: Mapped[str] = mapped_column(Text)
    repro_steps: Mapped[str] = mapped_column(Text)
    test_sha256: Mapped[str] = mapped_column(String(64))
    source_digest: Mapped[str] = mapped_column(String(64))
    note: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String(32))
    __table_args__ = (UniqueConstraint("case_id", "version", name="uq_case_version"),)


class ValidationRunRow(Base):
    __tablename__ = "validation_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    case_id: Mapped[str] = mapped_column(String(36), index=True)
    version_id: Mapped[str] = mapped_column(String(36))
    revision_id: Mapped[str] = mapped_column(String(36))
    mode: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(24))
    command: Mapped[str] = mapped_column(Text)
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer)
    summary: Mapped[str] = mapped_column(Text)
    stdout: Mapped[str] = mapped_column(Text)
    stderr: Mapped[str] = mapped_column(Text)
    junit_xml: Mapped[str] = mapped_column(Text)
    run_key: Mapped[str] = mapped_column(String(80), unique=True)
    targets_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[str] = mapped_column(String(32))
    finished_at: Mapped[str | None] = mapped_column(String(32), nullable=True)


class RunCaseRow(Base):
    __tablename__ = "run_cases"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    nodeid: Mapped[str] = mapped_column(String(400))
    status: Mapped[str] = mapped_column(String(20))
    message: Mapped[str] = mapped_column(Text)


class AssistantTaskRow(Base):
    __tablename__ = "assistant_tasks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    behavior_id: Mapped[str] = mapped_column(String(36))
    revision_id: Mapped[str] = mapped_column(String(36))
    status: Mapped[str] = mapped_column(String(24))
    request_count: Mapped[int] = mapped_column(Integer)
    context_json: Mapped[str] = mapped_column(Text)
    trace_json: Mapped[str] = mapped_column(Text)
    proposal_json: Mapped[str] = mapped_column(Text)
    applied_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[str] = mapped_column(String(32))
    config_generation: Mapped[str] = mapped_column(String(64), default="none")


class AIConfigRow(Base):
    __tablename__ = "ai_configs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    base_url: Mapped[str] = mapped_column(String(400))
    model: Mapped[str] = mapped_column(String(160))
    encrypted_key: Mapped[str] = mapped_column(Text)
    verified_at: Mapped[str | None] = mapped_column(String(32), nullable=True)
    updated_at: Mapped[str] = mapped_column(String(32))


class SettingRow(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class Database:
    def __init__(self, url: str) -> None:
        kwargs: dict[str, object] = {"future": True}
        if url == "sqlite:///:memory:":
            kwargs["connect_args"] = {"check_same_thread": False}
            kwargs["poolclass"] = StaticPool
        elif url.startswith("sqlite"):
            kwargs["connect_args"] = {"check_same_thread": False}
        self.engine: Engine = create_engine(url, **kwargs)
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False, future=True)

    def create_all(self) -> None:
        Base.metadata.create_all(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @contextmanager
    def immediate_session(self) -> Iterator[Session]:
        """Start a SQLite write transaction before reading mutable state.

        A deferred transaction can read a current version and only later try to
        write, leaving a gap in which another connection commits a new version.
        ``BEGIN IMMEDIATE`` takes the write lock at the start, so validation and
        the dependent insert share one serialization point.  SQLite is the
        supported local store; other dialects fall back to a normal session.
        """
        if self.engine.dialect.name != "sqlite":
            with self.session() as session:
                yield session
            return
        connection = self.engine.connect()
        active: Session | None = None
        try:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            active = self.session_factory(bind=connection)
            yield active
            active.flush()
            active.commit()
            connection.commit()
        except Exception:
            if active is not None:
                active.rollback()
            connection.rollback()
            raise
        finally:
            if active is not None:
                active.close()
            connection.close()


class SQLAlchemyStore:
    def __init__(self, database: Database) -> None:
        self.db = database

    def create_project(
        self, project: Project, defect: SourceRevision, fixed: SourceRevision
    ) -> Project:
        with self.db.session() as session:
            session.add(_project_row(project))
            session.flush()
            for revision in (defect, fixed):
                session.add(_revision_row(revision))
                session.flush()
                for file in revision.files:
                    session.add(
                        SourceFileRow(
                            revision_id=revision.id,
                            path=file.path,
                            content=file.content,
                            sha256=file.sha256,
                        )
                    )
        return project

    def get_project(self, project_id: str) -> Project | None:
        with self.db.session() as session:
            row = session.get(ProjectRow, project_id)
            return None if row is None else _project(row)

    def list_projects(self) -> list[Project]:
        with self.db.session() as session:
            rows = session.scalars(select(ProjectRow).order_by(ProjectRow.created_at.desc())).all()
            return [_project(row) for row in rows]

    def get_revision(self, revision_id: str) -> SourceRevision | None:
        with self.db.session() as session:
            row = session.get(SourceRevisionRow, revision_id)
            if row is None:
                return None
            files = session.scalars(
                select(SourceFileRow)
                .where(SourceFileRow.revision_id == revision_id)
                .order_by(SourceFileRow.path)
            ).all()
            return _revision(row, files)

    def list_revisions(self, project_id: str) -> list[SourceRevision]:
        with self.db.session() as session:
            rows = session.scalars(
                select(SourceRevisionRow)
                .where(SourceRevisionRow.project_id == project_id)
                .order_by(SourceRevisionRow.created_at)
            ).all()
            return [self.get_revision(row.id) for row in rows if row.id]  # type: ignore[misc]

    def add_behavior(self, behavior: BehaviorNode) -> BehaviorNode:
        with self.db.session() as session:
            session.add(
                BehaviorRow(
                    id=behavior.id,
                    project_id=behavior.project_id,
                    parent_id=behavior.parent_id,
                    title=behavior.title,
                    kind=behavior.kind,
                    expected=behavior.expected,
                    source_path=behavior.source_path,
                    source_line=behavior.source_line,
                    priority=behavior.priority,
                    created_at=behavior.created_at,
                )
            )
        return behavior

    def get_behavior(self, behavior_id: str) -> BehaviorNode | None:
        with self.db.session() as session:
            row = session.get(BehaviorRow, behavior_id)
            return None if row is None else _behavior(row)

    def list_behaviors(self, project_id: str) -> list[BehaviorNode]:
        with self.db.session() as session:
            rows = session.scalars(
                select(BehaviorRow)
                .where(BehaviorRow.project_id == project_id)
                .order_by(BehaviorRow.created_at)
            ).all()
            return [_behavior(row) for row in rows]

    def create_case(self, case: TestCase, version: TestVersion, source_digest: str) -> TestCase:
        with self.db.session() as session:
            session.add(
                TestCaseRow(
                    id=case.id,
                    project_id=case.project_id,
                    behavior_id=case.behavior_id,
                    name=case.name,
                    current_version=case.current_version,
                    status=case.status,
                    created_at=case.created_at,
                    updated_at=case.updated_at,
                )
            )
            session.add(_version_row(version, source_digest))
        return case

    def get_case(self, case_id: str) -> TestCase | None:
        with self.db.session() as session:
            row = session.get(TestCaseRow, case_id)
            return None if row is None else _case(row)

    def list_cases(self, project_id: str) -> list[TestCase]:
        with self.db.session() as session:
            rows = session.scalars(
                select(TestCaseRow)
                .where(TestCaseRow.project_id == project_id)
                .order_by(TestCaseRow.updated_at.desc())
            ).all()
            return [_case(row) for row in rows]

    def list_versions(self, case_id: str) -> list[TestVersion]:
        with self.db.session() as session:
            rows = session.scalars(
                select(TestVersionRow)
                .where(TestVersionRow.case_id == case_id)
                .order_by(TestVersionRow.version.desc())
            ).all()
            return [_version(row) for row in rows]

    def get_version(self, version_id: str) -> TestVersion | None:
        with self.db.session() as session:
            row = session.get(TestVersionRow, version_id)
            return None if row is None else _version(row)

    def save_version(self, case_id: str, expected_version: int, version: TestVersion) -> TestCase:
        try:
            with self.db.immediate_session() as session:
                row = session.get(TestCaseRow, case_id)
                if row is None:
                    raise ValidationError("test case not found")
                if row.current_version != expected_version:
                    raise VersionConflict(
                        f"测试已被其他编辑更新（当前 v{row.current_version}，提交基于 v{expected_version}）"
                    )
                session.add(_version_row(version, version.source_digest))
                row.current_version = version.version
                row.updated_at = version.created_at
                row.status = "draft"
                session.flush()
                return _case(row)
        except IntegrityError as exc:
            raise VersionConflict("该测试版本已存在，请刷新后重试") from exc

    def recompute_case_status(self, case_id: str) -> str | None:
        """Recompute verification from current-version runs in one transaction.

        The final UPDATE is conditional on the version observed at the start, so
        a concurrent save-version either wins the status reset or prevents this
        stale computation from writing over it.
        """
        with self.db.session() as session:
            case = session.get(TestCaseRow, case_id)
            if case is None:
                return None
            current = session.scalar(
                select(TestVersionRow).where(
                    TestVersionRow.case_id == case_id,
                    TestVersionRow.version == case.current_version,
                )
            )
            if current is None:
                return case.status
            runs = session.scalars(
                select(ValidationRunRow).where(
                    ValidationRunRow.case_id == case_id,
                    ValidationRunRow.version_id == current.id,
                )
            ).all()
            red_targets: set[tuple[str, ...]] = set()
            green_targets: set[tuple[str, ...]] = set()
            for row in runs:
                targets = tuple(json.loads(row.targets_json or "[]"))
                if not targets:
                    continue
                if row.status == "reproduced":
                    red_targets.add(targets)
                elif row.status == "passed":
                    green_targets.add(targets)
            status = "verified" if red_targets & green_targets else "draft"
            session.execute(
                update(TestCaseRow)
                .where(
                    TestCaseRow.id == case_id,
                    TestCaseRow.current_version == case.current_version,
                )
                .values(status=status)
            )
            return status

    def is_current_version(self, case_id: str, version_id: str) -> bool:
        with self.db.session() as session:
            case = session.get(TestCaseRow, case_id)
            if case is None:
                return False
            version = session.get(TestVersionRow, version_id)
            return bool(version and version.case_id == case_id and version.version == case.current_version)

    def create_run(
        self,
        run: ValidationRun,
        *,
        expected_case_version: int | None = None,
        expected_test_sha256: str | None = None,
        expected_revision_digest: str | None = None,
        expected_project_revisions: tuple[str, str] | None = None,
    ) -> tuple[ValidationRun, bool]:
        try:
            with self.db.immediate_session() as session:
                has_expectations = any(
                    item is not None
                    for item in (
                        expected_case_version,
                        expected_test_sha256,
                        expected_revision_digest,
                        expected_project_revisions,
                    )
                )
                if has_expectations:
                    conditions = [
                        TestCaseRow.id == run.case_id,
                        TestCaseRow.project_id == run.project_id,
                        TestVersionRow.id == run.version_id,
                        TestVersionRow.case_id == TestCaseRow.id,
                        SourceRevisionRow.id == run.revision_id,
                        SourceRevisionRow.project_id == TestCaseRow.project_id,
                    ]
                    if expected_case_version is not None:
                        conditions.append(TestCaseRow.current_version == expected_case_version)
                    if expected_test_sha256 is not None:
                        conditions.append(TestVersionRow.test_sha256 == expected_test_sha256)
                    if expected_revision_digest is not None:
                        conditions.append(SourceRevisionRow.digest == expected_revision_digest)
                    if expected_project_revisions is not None:
                        conditions.extend(
                            [
                                ProjectRow.id == run.project_id,
                                ProjectRow.defect_revision_id == expected_project_revisions[0],
                                ProjectRow.fixed_revision_id == expected_project_revisions[1],
                            ]
                        )
                    columns = [
                        ValidationRunRow.id,
                        ValidationRunRow.project_id,
                        ValidationRunRow.case_id,
                        ValidationRunRow.version_id,
                        ValidationRunRow.revision_id,
                        ValidationRunRow.mode,
                        ValidationRunRow.status,
                        ValidationRunRow.command,
                        ValidationRunRow.exit_code,
                        ValidationRunRow.duration_ms,
                        ValidationRunRow.summary,
                        ValidationRunRow.stdout,
                        ValidationRunRow.stderr,
                        ValidationRunRow.junit_xml,
                        ValidationRunRow.run_key,
                        ValidationRunRow.targets_json,
                        ValidationRunRow.created_at,
                        ValidationRunRow.finished_at,
                    ]
                    values = [
                        literal(run.id),
                        literal(run.project_id),
                        literal(run.case_id),
                        literal(run.version_id),
                        literal(run.revision_id),
                        literal(run.mode),
                        literal(run.status),
                        literal(run.command),
                        literal(run.exit_code),
                        literal(run.duration_ms),
                        literal(run.summary),
                        literal(run.stdout),
                        literal(run.stderr),
                        literal(run.junit_xml),
                        literal(run.run_key),
                        literal(json.dumps(list(run.target_nodeids), ensure_ascii=False)),
                        literal(run.created_at),
                        literal(run.finished_at),
                    ]
                    result = session.execute(
                        insert(ValidationRunRow).from_select(
                            columns,
                            select(*values).where(*conditions),  # type: ignore[call-overload]
                        )
                    )
                    if int(getattr(result, "rowcount", 0) or 0) != 1:
                        raise ValidationError(
                            "测试版本或源码快照已更新；请刷新页面并重新确认执行对象"
                        )
                else:
                    session.add(_run_row(run))
                    session.flush()
                for item in run.cases:
                    session.add(
                        RunCaseRow(
                            run_id=run.id,
                            nodeid=item.nodeid,
                            status=item.status,
                            message=item.message,
                        )
                    )
            return run, True
        except OperationalError as exc:
            raise ValidationError(
                "执行对象正在被其他编辑更新；请刷新页面后重新确认"
            ) from exc
        except IntegrityError:
            existing = self.get_run_by_key(run.run_key)
            if existing is None:
                raise
            same_request = (
                existing.project_id == run.project_id
                and existing.case_id == run.case_id
                and existing.version_id == run.version_id
                and existing.revision_id == run.revision_id
                and existing.mode == run.mode
                and existing.target_nodeids == run.target_nodeids
            )
            if not same_request:
                raise RunKeyConflict(
                    "该 run_key 已绑定另一组项目/版本/快照/模式；请刷新后重新确认"
                ) from None
            return existing, False

    def get_run_by_key(self, run_key: str) -> ValidationRun | None:
        with self.db.session() as session:
            row = session.scalar(select(ValidationRunRow).where(ValidationRunRow.run_key == run_key))
            return None if row is None else _run(row, self._cases_for(row.id))

    def finish_run(self, run: ValidationRun) -> ValidationRun:
        with self.db.session() as session:
            row = session.get(ValidationRunRow, run.id)
            if row is None:
                raise ValidationError("run not found")
            case = session.get(TestCaseRow, run.case_id)
            version = session.get(TestVersionRow, run.version_id)
            status = run.status
            summary = run.summary
            if case is None or version is None or version.version != case.current_version:
                status = RUN_STALE
                summary = "测试版本在执行期间已更新；本次结果只保留为历史，不用于当前版本。"
            row.status = status
            row.exit_code = run.exit_code
            row.duration_ms = run.duration_ms
            row.summary = summary
            row.stdout = run.stdout
            row.stderr = run.stderr
            row.junit_xml = run.junit_xml
            row.targets_json = json.dumps(list(run.target_nodeids), ensure_ascii=False)
            row.finished_at = run.finished_at
            session.execute(delete(RunCaseRow).where(RunCaseRow.run_id == run.id))
            for item in run.cases:
                session.add(
                    RunCaseRow(
                        run_id=run.id,
                        nodeid=item.nodeid,
                        status=item.status,
                        message=item.message,
                    )
                )
        return replace(run, status=status, summary=summary)

    def get_run(self, run_id: str) -> ValidationRun | None:
        with self.db.session() as session:
            row = session.get(ValidationRunRow, run_id)
            return None if row is None else _run(row, self._cases_for(run_id))

    def list_runs(self, project_id: str, case_id: str | None = None) -> list[ValidationRun]:
        with self.db.session() as session:
            query = select(ValidationRunRow).where(ValidationRunRow.project_id == project_id)
            if case_id is not None:
                query = query.where(ValidationRunRow.case_id == case_id)
            rows = session.scalars(query.order_by(ValidationRunRow.created_at.desc())).all()
            return [_run(row, self._cases_for(row.id)) for row in rows]

    def recover_interrupted_runs(self) -> int:
        """Mark queued/running rows left by a previous process as interrupted."""
        now = datetime.now(timezone.utc).isoformat()
        with self.db.session() as session:
            result = session.execute(
                update(ValidationRunRow)
                .where(ValidationRunRow.status.in_(("queued", "running")))
                .values(
                    status=RUN_INTERRUPTED,
                    summary="服务重启时发现该运行未完成；未形成结论，可重新执行。",
                    finished_at=now,
                )
            )
            return int(getattr(result, "rowcount", 0) or 0)

    def create_assistant_task(self, task: AssistantTask) -> AssistantTask:
        with self.db.session() as session:
            session.add(_assistant_row(task))
        return task

    def claim_assistant_task(self, task_id: str) -> tuple[AssistantTask | None, bool]:
        """Atomically move a prepared/error task to running; only one caller wins."""
        with self.db.session() as session:
            row = session.get(AssistantTaskRow, task_id)
            if row is None:
                return None, False
            if row.status not in {"prepared", "error"}:
                return _assistant(row), False
            previous = row.status
            result = session.execute(
                update(AssistantTaskRow)
                .where(AssistantTaskRow.id == task_id, AssistantTaskRow.status == previous)
                .values(status="running")
            )
            if int(getattr(result, "rowcount", 0) or 0) != 1:
                session.refresh(row)
                return _assistant(row), False
            row.status = "running"
            return _assistant(row), True

    def get_ai_config_snapshot(self) -> tuple[AIConfig | None, str]:
        config = self.get_ai_config()
        return config, ai_config_generation(config)

    def authorize_assistant_request(
        self,
        task_id: str,
        *,
        expected_generation: str,
        trace_json: str,
        max_requests: int,
    ) -> AssistantRequestAuthorization:
        """Authorize one send and increment the cumulative budget atomically.

        The conditional UPDATE is the linearization point shared with cancel,
        delete-config and save-config.  A client may be constructed from the
        snapshot before this call, but it must not send unless this call wins.
        """
        with self.db.immediate_session() as session:
            task = session.get(AssistantTaskRow, task_id)
            if task is None:
                return AssistantRequestAuthorization(False, "not_found", 0, "none")
            config_row = session.get(AIConfigRow, "default")
            current_config = None if config_row is None else _ai_config(config_row)
            current_generation = ai_config_generation(current_config)
            if task.status != "running":
                return AssistantRequestAuthorization(
                    False, "cancelled", task.request_count, current_generation
                )
            if (
                task.config_generation != current_generation
                or expected_generation != current_generation
            ):
                return AssistantRequestAuthorization(
                    False, "config_changed", task.request_count, current_generation
                )
            if task.request_count >= max_requests:
                return AssistantRequestAuthorization(
                    False, "budget", task.request_count, current_generation
                )
            next_count = task.request_count + 1
            result = session.execute(
                update(AssistantTaskRow)
                .where(
                    AssistantTaskRow.id == task_id,
                    AssistantTaskRow.status == "running",
                    AssistantTaskRow.request_count == task.request_count,
                    AssistantTaskRow.config_generation == task.config_generation,
                )
                .values(
                    request_count=next_count,
                    trace_json=trace_json,
                )
            )
            if int(getattr(result, "rowcount", 0) or 0) != 1:
                return AssistantRequestAuthorization(
                    False, "state_changed", task.request_count, current_generation
                )
            return AssistantRequestAuthorization(
                True, "ok", next_count, current_generation
            )

    def authorize_assistant_validation(
        self,
        task_id: str,
        *,
        expected_generation: str,
        case_id: str,
        version_id: str,
        case_version: int,
        test_sha256: str,
        expected_revision_id: str,
        expected_revision_digest: str,
        mode: str,
        run_id: str,
        max_runs: int,
        expected_timeout_seconds: int | None = None,
        expected_command: str | None = None,
    ) -> AssistantValidationAuthorization:
        """Reserve validation budget from the task's persisted confirmation plan.

        The task context, not the caller, owns the authorization.  This
        transaction re-reads that plan and requires the current project pointers,
        test version/digest, both snapshot ids/digests and resource limits to
        still match before it appends a reservation.
        """
        with self.db.immediate_session() as session:
            task = session.get(AssistantTaskRow, task_id)
            if task is None:
                return AssistantValidationAuthorization(False, "not_found", 0, "[]", 0)
            if task.status != "running":
                return AssistantValidationAuthorization(
                    False, "cancelled", 0, task.trace_json, 0
                )
            if task.config_generation != expected_generation:
                return AssistantValidationAuthorization(
                    False, "config_changed", 0, task.trace_json, 0
                )
            try:
                context = json.loads(task.context_json or "{}")
                plan = context.get("validation_plan") if isinstance(context, dict) else None
                plan_version = int(plan["version"]) if isinstance(plan, dict) else 0
                plan_max_runs = int(plan["max_runs"]) if isinstance(plan, dict) else 0
                plan_timeout = int(plan["timeout_seconds"]) if isinstance(plan, dict) else 0
            except (TypeError, ValueError, KeyError):
                plan = None
                plan_version = plan_max_runs = plan_timeout = 0
            if not isinstance(plan, dict) or not plan:
                return AssistantValidationAuthorization(
                    False, "invalid_target", 0, task.trace_json, 0
                )
            if plan.get("plan_digest") and str(plan["plan_digest"]) != validation_plan_digest(plan):
                return AssistantValidationAuthorization(
                    False, "invalid_target", 0, task.trace_json, 0
                )
            if plan_max_runs < 1 or max_runs < 1 or max_runs > plan_max_runs:
                return AssistantValidationAuthorization(
                    False, "invalid_target", 0, task.trace_json, 0
                )
            if expected_timeout_seconds is not None and plan_timeout != expected_timeout_seconds:
                return AssistantValidationAuthorization(
                    False, "invalid_target", 0, task.trace_json, 0
                )
            if expected_command is not None and str(plan.get("command", "")) != expected_command:
                return AssistantValidationAuthorization(
                    False, "invalid_target", 0, task.trace_json, 0
                )
            expected_plan_revision_id = (
                str(plan.get("red_revision_id"))
                if mode == "red"
                else str(plan.get("green_revision_id"))
            )
            expected_plan_revision_digest = (
                str(plan.get("red_revision_digest"))
                if mode == "red"
                else str(plan.get("green_revision_digest"))
            )
            if (
                case_id != str(plan.get("case_id"))
                or version_id != str(plan.get("version_id"))
                or case_version != plan_version
                or test_sha256 != str(plan.get("test_sha256"))
                or expected_revision_id != expected_plan_revision_id
                or expected_revision_digest != expected_plan_revision_digest
            ):
                return AssistantValidationAuthorization(
                    False, "invalid_target", 0, task.trace_json, 0
                )
            trace = json.loads(task.trace_json or "[]")
            if not isinstance(trace, list):
                trace = []
            entries = [
                item
                for item in trace
                if isinstance(item, dict)
                and item.get("type") in {"validation_reserved", "validation_started", "validation"}
            ]
            for item in entries:
                raw_args = item.get("arguments")
                args: dict[Any, Any] = raw_args if isinstance(raw_args, dict) else {}
                if (
                    str(args.get("case_id", "")) == case_id
                    and str(args.get("version_id", "")) == version_id
                    and str(args.get("mode", "")) == mode
                ):
                    return AssistantValidationAuthorization(
                        False,
                        "duplicate",
                        int(item.get("step", 0)),
                        task.trace_json,
                        len(entries),
                        str(item.get("run_id", "")) or None,
                    )
            if len(entries) >= max_runs:
                return AssistantValidationAuthorization(
                    False, "budget", 0, task.trace_json, len(entries)
                )
            case = session.get(TestCaseRow, case_id)
            version = session.get(TestVersionRow, version_id)
            project = session.get(ProjectRow, task.project_id)
            revision = session.get(SourceRevisionRow, expected_revision_id)
            red_revision = session.get(SourceRevisionRow, str(plan.get("red_revision_id")))
            green_revision = session.get(SourceRevisionRow, str(plan.get("green_revision_id")))
            if (
                case is None
                or version is None
                or project is None
                or revision is None
                or red_revision is None
                or green_revision is None
                or case.project_id != task.project_id
                or version.case_id != case.id
                or version.version != plan_version
                or case.current_version != plan_version
                or version.test_sha256 != test_sha256
                or revision.project_id != task.project_id
                or revision.digest != expected_revision_digest
                or red_revision.project_id != task.project_id
                or green_revision.project_id != task.project_id
                or red_revision.digest != str(plan.get("red_revision_digest"))
                or green_revision.digest != str(plan.get("green_revision_digest"))
                or project.defect_revision_id != str(plan.get("red_revision_id"))
                or project.fixed_revision_id != str(plan.get("green_revision_id"))
            ):
                return AssistantValidationAuthorization(
                    False, "invalid_target", 0, task.trace_json, len(entries)
                )
            step = max(
                [int(item.get("step", 0)) for item in trace if isinstance(item, dict)] or [0]
            ) + 1
            trace.append(
                {
                    "step": step,
                    "type": "validation_reserved",
                    "tool": "validate_candidate",
                    "arguments": {
                        "case_id": case_id,
                        "version_id": version_id,
                        "mode": mode,
                    },
                    "plan_digest": str(plan.get("plan_digest", "")),
                    "run_id": run_id,
                    "status": "reserved",
                    "started_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            new_trace = json.dumps(trace, ensure_ascii=False)
            result = session.execute(
                update(AssistantTaskRow)
                .where(
                    AssistantTaskRow.id == task_id,
                    AssistantTaskRow.status == "running",
                    AssistantTaskRow.config_generation == task.config_generation,
                    AssistantTaskRow.trace_json == task.trace_json,
                )
                .values(trace_json=new_trace)
            )
            if int(getattr(result, "rowcount", 0) or 0) != 1:
                return AssistantValidationAuthorization(
                    False, "state_changed", 0, task.trace_json, len(entries)
                )
            return AssistantValidationAuthorization(
                True, "ok", step, new_trace, len(entries) + 1, run_id
            )

    def mark_assistant_validation_started(
        self, task_id: str, *, step: int, run_id: str
    ) -> AssistantTask:
        """Persist the actual run id before the runner starts.

        The reservation remains counted.  A cancel that already committed makes
        the conditional update a no-op, and the caller must not start the run.
        """
        for _ in range(3):
            with self.db.immediate_session() as session:
                task = session.get(AssistantTaskRow, task_id)
                if task is None:
                    raise ValidationError("assistant task not found")
                trace = json.loads(task.trace_json or "[]")
                if not isinstance(trace, list):
                    trace = []
                found = None
                for item in trace:
                    if (
                        isinstance(item, dict)
                        and int(item.get("step", 0)) == step
                        and item.get("type") in {"validation_reserved", "validation_started"}
                    ):
                        found = item
                        break
                if found is None:
                    return _assistant(task)
                if found.get("type") == "validation_started" and str(found.get("run_id", "")) == run_id:
                    return _assistant(task)
                found["type"] = "validation_started"
                found["run_id"] = run_id
                found["status"] = "running"
                new_trace = json.dumps(trace, ensure_ascii=False)
                result = session.execute(
                    update(AssistantTaskRow)
                    .where(
                        AssistantTaskRow.id == task_id,
                        AssistantTaskRow.status == "running",
                        AssistantTaskRow.trace_json == task.trace_json,
                    )
                    .values(trace_json=new_trace)
                )
                if int(getattr(result, "rowcount", 0) or 0) == 1:
                    row = session.get(AssistantTaskRow, task_id)
                    return _assistant(row) if row is not None else _assistant(task)
        found_task = self.get_assistant_task(task_id)
        if found_task is None:
            raise ValidationError("assistant task not found")
        return found_task

    def complete_assistant_validation(
        self,
        task_id: str,
        *,
        step: int,
        run_id: str,
        observation: dict[str, Any],
    ) -> AssistantTask:
        """Replace the reservation with the terminal observation.

        This intentionally does not require ``status='running'``: if the user
        cancels while a started run is finishing, the result must still be
        visible, but the cancelled status is never overwritten.
        """
        for _ in range(4):
            with self.db.immediate_session() as session:
                task = session.get(AssistantTaskRow, task_id)
                if task is None:
                    raise ValidationError("assistant task not found")
                trace = json.loads(task.trace_json or "[]")
                if not isinstance(trace, list):
                    trace = []
                found = None
                for item in trace:
                    if (
                        isinstance(item, dict)
                        and int(item.get("step", 0)) == step
                        and item.get("type") in {
                            "validation_reserved",
                            "validation_started",
                            "validation",
                        }
                    ):
                        found = item
                        break
                if found is None:
                    return _assistant(task)
                found["type"] = "validation"
                found["run_id"] = run_id
                found["status"] = str(observation.get("status", ""))[:80]
                found["observation"] = observation
                found["finished_at"] = datetime.now(timezone.utc).isoformat()
                new_trace = json.dumps(trace, ensure_ascii=False)
                result = session.execute(
                    update(AssistantTaskRow)
                    .where(
                        AssistantTaskRow.id == task_id,
                        AssistantTaskRow.trace_json == task.trace_json,
                    )
                    .values(trace_json=new_trace)
                )
                if int(getattr(result, "rowcount", 0) or 0) == 1:
                    row = session.get(AssistantTaskRow, task_id)
                    return _assistant(row) if row is not None else _assistant(task)
        current = self.get_assistant_task(task_id)
        if current is None:
            raise ValidationError("assistant task not found")
        return current

    def cancel_assistant_task(self, task_id: str) -> bool:
        with self.db.session() as session:
            result = session.execute(
                update(AssistantTaskRow)
                .where(
                    AssistantTaskRow.id == task_id,
                    AssistantTaskRow.status.in_(("prepared", "running")),
                )
                .values(status="cancelled")
            )
            return int(getattr(result, "rowcount", 0) or 0) == 1

    def recover_interrupted_tasks(self) -> int:
        with self.db.session() as session:
            result = session.execute(
                update(AssistantTaskRow)
                .where(AssistantTaskRow.status == "running")
                .values(status="interrupted")
            )
            return int(getattr(result, "rowcount", 0) or 0)

    def apply_assistant_task(
        self,
        task_id: str,
        case: TestCase,
        version: TestVersion,
        *,
        expected_version: int | None,
    ) -> tuple[TestCase, TestVersion]:
        """Insert candidate case/version and mark applied in one transaction."""
        try:
            with self.db.session() as session:
                task = session.get(AssistantTaskRow, task_id)
                if task is None:
                    raise ValidationError("助手任务不存在")
                if task.applied_version_id:
                    existing_version = session.get(TestVersionRow, task.applied_version_id)
                    existing_case = (
                        session.get(TestCaseRow, existing_version.case_id)
                        if existing_version is not None
                        else None
                    )
                    if existing_version is None or existing_case is None:
                        raise ValidationError("已应用版本缺失")
                    return _case(existing_case), _version(existing_version)
                if task.status != "completed":
                    raise ValidationError("只有已完成的候选可以应用")
                if expected_version is not None:
                    row = session.get(TestCaseRow, case.id)
                    if row is None:
                        raise ValidationError("目标测试不存在")
                    if row.current_version != expected_version:
                        raise VersionConflict(
                            f"测试已被其他编辑更新（当前 v{row.current_version}，候选基于 v{expected_version}）"
                        )
                    session.add(_version_row(version, version.source_digest))
                    row.current_version = version.version
                    row.updated_at = version.created_at
                    row.status = "draft"
                else:
                    if session.get(TestCaseRow, case.id) is not None:
                        raise VersionConflict("候选测试已存在，可能已由另一请求应用")
                    session.add(
                        TestCaseRow(
                            id=case.id,
                            project_id=case.project_id,
                            behavior_id=case.behavior_id,
                            name=case.name,
                            current_version=case.current_version,
                            status=case.status,
                            created_at=case.created_at,
                            updated_at=case.updated_at,
                        )
                    )
                    session.add(_version_row(version, version.source_digest))
                task.status = "applied"
                task.applied_version_id = version.id
                session.flush()
                return case, version
        except IntegrityError as exc:
            existing_task = self.get_assistant_task(task_id)
            if existing_task is not None and existing_task.applied_version_id:
                loaded_version = self.get_version(existing_task.applied_version_id)
                if loaded_version is not None:
                    loaded_case = self.get_case(loaded_version.case_id)
                    if loaded_case is not None:
                        return loaded_case, loaded_version
            raise VersionConflict("候选已被另一请求应用或版本冲突，请刷新") from exc

    def finish_assistant_task(
        self, task: AssistantTask, *, expected_status: str = "running"
    ) -> AssistantTask:
        """Finalize only if the task is still in the expected state.

        A user cancel or a startup recovery wins over a late model completion;
        this method never overwrites a terminal cancellation with `completed`.
        """
        with self.db.session() as session:
            result = session.execute(
                update(AssistantTaskRow)
                .where(
                    AssistantTaskRow.id == task.id,
                    AssistantTaskRow.status == expected_status,
                )
                .values(
                    status=task.status,
                    request_count=task.request_count,
                    context_json=task.context_json,
                    trace_json=task.trace_json,
                    proposal_json=task.proposal_json,
                    applied_version_id=task.applied_version_id,
                )
            )
            if int(getattr(result, "rowcount", 0) or 0) == 1:
                row = session.get(AssistantTaskRow, task.id)
                return _assistant(row) if row is not None else task
        current = self.get_assistant_task(task.id)
        if current is None:
            raise ValidationError("assistant task not found")
        return current

    def update_assistant_task(self, task: AssistantTask) -> AssistantTask:
        with self.db.session() as session:
            row = session.get(AssistantTaskRow, task.id)
            if row is None:
                raise ValidationError("assistant task not found")
            row.status = task.status
            row.request_count = task.request_count
            row.context_json = task.context_json
            row.trace_json = task.trace_json
            row.proposal_json = task.proposal_json
            row.applied_version_id = task.applied_version_id
        return task

    def get_assistant_task(self, task_id: str) -> AssistantTask | None:
        with self.db.session() as session:
            row = session.get(AssistantTaskRow, task_id)
            return None if row is None else _assistant(row)

    def list_assistant_tasks(self, project_id: str) -> list[AssistantTask]:
        with self.db.session() as session:
            rows = session.scalars(
                select(AssistantTaskRow)
                .where(AssistantTaskRow.project_id == project_id)
                .order_by(AssistantTaskRow.created_at.desc())
            ).all()
            return [_assistant(row) for row in rows]

    def get_ai_config(self) -> AIConfig | None:
        with self.db.session() as session:
            row = session.get(AIConfigRow, "default")
            return None if row is None else _ai_config(row)

    def save_ai_config(self, config: AIConfig) -> AIConfig:
        with self.db.immediate_session() as session:
            row = session.get(AIConfigRow, "default")
            if row is None:
                row = AIConfigRow(
                    id="default",
                    base_url=config.base_url,
                    model=config.model,
                    encrypted_key=config.encrypted_key,
                    verified_at=config.verified_at,
                    updated_at=config.updated_at,
                )
                session.add(row)
            else:
                row.base_url = config.base_url
                row.model = config.model
                row.encrypted_key = config.encrypted_key
                row.verified_at = config.verified_at
                row.updated_at = config.updated_at
        return config

    def delete_ai_config(self) -> None:
        with self.db.immediate_session() as session:
            session.execute(delete(AIConfigRow))

    def get_setting(self, key: str) -> str | None:
        with self.db.session() as session:
            row = session.get(SettingRow, key)
            return None if row is None else row.value

    def set_setting(self, key: str, value: str) -> None:
        with self.db.session() as session:
            row = session.get(SettingRow, key)
            if row is None:
                session.add(SettingRow(key=key, value=value))
            else:
                row.value = value

    def _cases_for(self, run_id: str) -> tuple[RunCase, ...]:
        with self.db.session() as session:
            rows = session.scalars(
                select(RunCaseRow)
                .where(RunCaseRow.run_id == run_id)
                .order_by(RunCaseRow.id)
            ).all()
            return tuple(RunCase(nodeid=row.nodeid, status=row.status, message=row.message) for row in rows)


def _project(row: ProjectRow) -> Project:
    return Project(
        id=row.id,
        name=row.name,
        summary=row.summary,
        contract=row.contract,
        defect_revision_id=row.defect_revision_id,
        fixed_revision_id=row.fixed_revision_id,
        created_at=row.created_at,
    )


def _project_row(project: Project) -> ProjectRow:
    return ProjectRow(
        id=project.id,
        name=project.name,
        summary=project.summary,
        contract=project.contract,
        defect_revision_id=project.defect_revision_id,
        fixed_revision_id=project.fixed_revision_id,
        created_at=project.created_at,
    )


def _revision(row: SourceRevisionRow, files: Sequence[SourceFileRow]) -> SourceRevision:
    return SourceRevision(
        id=row.id,
        project_id=row.project_id,
        label=row.label,
        digest=row.digest,
        files=tuple(SourceFile(path=item.path, content=item.content, sha256=item.sha256) for item in files),
        created_at=row.created_at,
    )


def _revision_row(revision: SourceRevision) -> SourceRevisionRow:
    return SourceRevisionRow(
        id=revision.id,
        project_id=revision.project_id,
        label=revision.label,
        digest=revision.digest,
        created_at=revision.created_at,
    )


def _behavior(row: BehaviorRow) -> BehaviorNode:
    return BehaviorNode(
        id=row.id,
        project_id=row.project_id,
        parent_id=row.parent_id,
        title=row.title,
        kind=row.kind,
        expected=row.expected,
        source_path=row.source_path,
        source_line=row.source_line,
        priority=row.priority,
        created_at=row.created_at,
    )


def _case(row: TestCaseRow) -> TestCase:
    return TestCase(
        id=row.id,
        project_id=row.project_id,
        behavior_id=row.behavior_id,
        name=row.name,
        current_version=row.current_version,
        status=row.status,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _version(row: TestVersionRow) -> TestVersion:
    return TestVersion(
        id=row.id,
        case_id=row.case_id,
        version=row.version,
        content=row.content,
        fixture_content=row.fixture_content,
        repro_steps=row.repro_steps,
        test_sha256=row.test_sha256,
        source_digest=row.source_digest,
        note=row.note,
        created_at=row.created_at,
    )


def _version_row(version: TestVersion, source_digest: str) -> TestVersionRow:
    return TestVersionRow(
        id=version.id,
        case_id=version.case_id,
        version=version.version,
        content=version.content,
        fixture_content=version.fixture_content,
        repro_steps=version.repro_steps,
        test_sha256=version.test_sha256,
        source_digest=source_digest,
        note=version.note,
        created_at=version.created_at,
    )


def _run(row: ValidationRunRow, cases: tuple[RunCase, ...]) -> ValidationRun:
    return ValidationRun(
        id=row.id,
        project_id=row.project_id,
        case_id=row.case_id,
        version_id=row.version_id,
        revision_id=row.revision_id,
        mode=row.mode,
        status=row.status,
        command=row.command,
        exit_code=row.exit_code,
        duration_ms=row.duration_ms,
        summary=row.summary,
        stdout=row.stdout,
        stderr=row.stderr,
        junit_xml=row.junit_xml,
        run_key=row.run_key,
        created_at=row.created_at,
        finished_at=row.finished_at,
        cases=cases,
        target_nodeids=tuple(json.loads(row.targets_json or "[]")),
    )


def _run_row(run: ValidationRun) -> ValidationRunRow:
    return ValidationRunRow(
        id=run.id,
        project_id=run.project_id,
        case_id=run.case_id,
        version_id=run.version_id,
        revision_id=run.revision_id,
        mode=run.mode,
        status=run.status,
        command=run.command,
        exit_code=run.exit_code,
        duration_ms=run.duration_ms,
        summary=run.summary,
        stdout=run.stdout,
        stderr=run.stderr,
        junit_xml=run.junit_xml,
        run_key=run.run_key,
        targets_json=json.dumps(list(run.target_nodeids), ensure_ascii=False),
        created_at=run.created_at,
        finished_at=run.finished_at,
    )


def _assistant(row: AssistantTaskRow) -> AssistantTask:
    return AssistantTask(
        id=row.id,
        project_id=row.project_id,
        behavior_id=row.behavior_id,
        revision_id=row.revision_id,
        status=row.status,
        request_count=row.request_count,
        context_json=row.context_json,
        trace_json=row.trace_json,
        proposal_json=row.proposal_json,
        applied_version_id=row.applied_version_id,
        created_at=row.created_at,
        config_generation=row.config_generation,
    )


def _assistant_row(task: AssistantTask) -> AssistantTaskRow:
    return AssistantTaskRow(
        id=task.id,
        project_id=task.project_id,
        behavior_id=task.behavior_id,
        revision_id=task.revision_id,
        status=task.status,
        request_count=task.request_count,
        context_json=task.context_json,
        trace_json=task.trace_json,
        proposal_json=task.proposal_json,
        applied_version_id=task.applied_version_id,
        created_at=task.created_at,
        config_generation=task.config_generation,
    )


def _ai_config(row: AIConfigRow) -> AIConfig:
    return AIConfig(
        id=row.id,
        base_url=row.base_url,
        model=row.model,
        encrypted_key=row.encrypted_key,
        verified_at=row.verified_at,
        updated_at=row.updated_at,
    )
