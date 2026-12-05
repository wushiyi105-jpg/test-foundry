from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from test_foundry.config import Settings
from test_foundry.domain.quality import ValidationError, sha256_text
from test_foundry.domain.records import SourceFile, SourceRevision

TEXT_SUFFIXES = {".py", ".toml", ".txt", ".md", ".cfg", ".ini", ".json"}
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "node_modules", "dist", "build"}


class FileSystemSourceImporter:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def import_revision(
        self, *, project_id: str, label: str, relative_path: str, revision_id: str
    ) -> SourceRevision:
        if label not in {"defect", "fixed"}:
            raise ValidationError("source label must be defect or fixed")
        root = self.settings.import_root.resolve()
        candidate = (root / relative_path.strip()).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise ValidationError("源码路径超出允许的导入根目录") from exc
        if not candidate.is_dir():
            raise ValidationError(f"源码目录不存在：{relative_path}")
        files: list[SourceFile] = []
        total = 0
        for path in sorted(candidate.rglob("*")):
            if len(files) >= self.settings.max_source_files:
                raise ValidationError(f"源码文件超过 {self.settings.max_source_files} 个")
            if not path.is_file() or any(part in SKIP_DIRS for part in path.parts):
                continue
            if path.suffix.lower() not in TEXT_SUFFIXES:
                continue
            raw = path.read_bytes()
            total += len(raw)
            if len(raw) > self.settings.max_source_bytes:
                raise ValidationError(f"文件过大：{path.relative_to(candidate).as_posix()}")
            if total > self.settings.max_source_files * self.settings.max_source_bytes:
                raise ValidationError("源码快照总大小超出限制")
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValidationError(f"源码不是 UTF-8：{path.name}") from exc
            files.append(
                SourceFile(
                    path=path.relative_to(candidate).as_posix(),
                    content=content,
                    sha256=hashlib.sha256(raw).hexdigest(),
                )
            )
        if not files:
            raise ValidationError("源码目录没有可读取的文本文件")
        if not any(item.path.endswith(".py") for item in files):
            raise ValidationError("源码目录至少需要一个 Python 文件")
        canonical = "\n".join(f"{item.path}:{item.sha256}" for item in files)
        return SourceRevision(
            id=revision_id,
            project_id=project_id,
            label=label,
            digest=sha256_text(canonical),
            files=tuple(files),
            created_at=datetime.now(timezone.utc).isoformat(),
        )
