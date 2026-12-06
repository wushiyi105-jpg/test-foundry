from __future__ import annotations

import hashlib
import os
import stat
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from test_foundry.config import Settings
from test_foundry.domain.quality import ValidationError, sha256_text
from test_foundry.domain.records import SourceFile, SourceRevision

TEXT_SUFFIXES = {".py", ".toml", ".txt", ".md", ".cfg", ".ini", ".json"}
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "node_modules", "dist", "build"}


class FileSystemSourceImporter:
    """Import a bounded text snapshot without following links out of the root.

    File links are accepted only when their resolved target stays inside the
    selected source directory. Directory links are rejected rather than
    traversed. On POSIX the file is opened through directory descriptors with
    ``O_NOFOLLOW``; on Windows the resolved target is checked and its inode is
    verified after open, which is a documented best-effort boundary.
    """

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
        for path in _walk_files(candidate):
            if len(files) >= self.settings.max_source_files:
                raise ValidationError(f"源码文件超过 {self.settings.max_source_files} 个")
            if path.suffix.lower() not in TEXT_SUFFIXES:
                continue
            raw, logical_path = _read_candidate(candidate, path, self.settings.max_source_bytes)
            total += len(raw)
            if total > self.settings.max_source_files * self.settings.max_source_bytes:
                raise ValidationError("源码快照总大小超出限制")
            try:
                content = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise ValidationError(f"源码不是 UTF-8：{logical_path}") from exc
            files.append(
                SourceFile(
                    path=logical_path,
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


def _walk_files(root: Path) -> list[Path]:
    """Walk regular files without traversing directory links.

    ``os.walk`` is used instead of ``rglob`` so symlinked directories are
    surfaced explicitly and rejected, never silently followed or skipped.
    """
    result: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        base = Path(dirpath)
        for name in list(dirnames):
            child = base / name
            if name in SKIP_DIRS:
                dirnames.remove(name)
                continue
            if child.is_symlink():
                try:
                    target = child.resolve(strict=True)
                except OSError as exc:
                    raise ValidationError(f"无法解析目录链接：{child.name}") from exc
                try:
                    target.relative_to(root)
                except ValueError as exc:
                    raise ValidationError(f"目录链接越界：{child.name}") from exc
                dirnames.remove(name)
                raise ValidationError(f"不支持符号链接目录：{child.name}")
        if any(part in SKIP_DIRS for part in base.relative_to(root).parts):
            continue
        for name in sorted(filenames):
            result.append(base / name)
    return sorted(result)


def _read_candidate(candidate: Path, path: Path, max_bytes: int) -> tuple[bytes, str]:
    logical_path = path.relative_to(candidate).as_posix()
    try:
        before = path.lstat()
    except OSError as exc:
        raise ValidationError(f"无法读取文件信息：{logical_path}") from exc
    if stat.S_ISLNK(before.st_mode):
        try:
            target = path.resolve(strict=True)
        except OSError as exc:
            raise ValidationError(f"无法解析文件链接：{logical_path}") from exc
        try:
            target.relative_to(candidate)
        except ValueError as exc:
            raise ValidationError(f"文件链接越界：{logical_path}") from exc
        if target.is_dir():
            raise ValidationError(f"不支持符号链接目录：{logical_path}")
        read_path = target
    else:
        if not stat.S_ISREG(before.st_mode):
            raise ValidationError(f"不是普通文件：{logical_path}")
        read_path = path
    try:
        before = read_path.stat()
    except OSError as exc:
        raise ValidationError(f"无法读取文件信息：{logical_path}") from exc
    if not stat.S_ISREG(before.st_mode):
        raise ValidationError(f"不是普通文件：{logical_path}")
    if before.st_size > max_bytes:
        raise ValidationError(f"文件过大：{logical_path}")
    try:
        fd = _open_beneath(candidate, read_path)
    except OSError as exc:
        raise ValidationError(f"文件在读取前发生变化或被拒绝：{logical_path}") from exc
    try:
        after = os.fstat(fd)
        if not stat.S_ISREG(after.st_mode):
            raise ValidationError(f"不是普通文件：{logical_path}")
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            raise ValidationError(f"文件在读取期间发生变化：{logical_path}")
        if after.st_size > max_bytes:
            raise ValidationError(f"文件过大：{logical_path}")
        raw = os.read(fd, max_bytes + 1)
    finally:
        os.close(fd)
    if len(raw) > max_bytes:
        raise ValidationError(f"文件过大：{logical_path}")
    return raw, logical_path


def _open_beneath(candidate: Path, path: Path) -> int:
    """Open a resolved path with link-race checks where the platform supports it."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    relative = path.relative_to(candidate)
    if os.open in os.supports_dir_fd and hasattr(os, "O_DIRECTORY"):
        parts = PurePosixPath(relative.as_posix()).parts
        if not parts:
            raise OSError("empty path")
        directory_flags = flags | os.O_DIRECTORY | nofollow
        dir_fd = os.open(candidate, directory_flags)
        try:
            for part in parts[:-1]:
                next_fd = os.open(part, directory_flags, dir_fd=dir_fd)
                os.close(dir_fd)
                dir_fd = next_fd
            return os.open(parts[-1], flags | nofollow, dir_fd=dir_fd)
        finally:
            os.close(dir_fd)
    return os.open(path, flags | nofollow)
