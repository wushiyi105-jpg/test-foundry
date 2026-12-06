from __future__ import annotations

import contextlib
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from test_foundry.config import Settings
from test_foundry.domain.quality import test_functions
from test_foundry.domain.records import SourceFile
from test_foundry.ports.services import ExecutionResult

READ_CHUNK = 8192
KILL_GRACE_SECONDS = 8


def _new_generated_namespace(tests_dir: Path) -> Path:
    """Create a fresh child of ``tests`` so generated files never overwrite.

    The unique directory keeps the project's own ``tests/test_regression.py`` and
    ``tests/conftest.py`` intact while allowing pytest's normal conftest
    discovery to load the project fixtures at the parent level.
    """
    tests_dir.mkdir(parents=True, exist_ok=True)
    for _ in range(8):
        namespace = tests_dir / f"__tf_generated_{secrets.token_hex(6)}"
        try:
            namespace.mkdir(parents=False, exist_ok=False)
        except FileExistsError:
            continue
        return namespace
    raise RuntimeError("could not allocate a generated test namespace")


class LocalPytestRunner:
    """Resource-limited local subprocess. This is not a security sandbox."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.command = (
            "python -m pytest tests/__tf_generated_<run>/test_regression.py::<target> -q -s "
            "--maxfail=5 -p no:cacheprovider -p test_foundry.adapters.junit_plugin"
        )

    def run(
        self,
        *,
        files: tuple[SourceFile, ...],
        test_content: str,
        fixture_content: str,
        target_name: str,
        target_nodes: tuple[str, ...] = (),
    ) -> ExecutionResult:
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="test-foundry-run-") as raw_dir:
            root = Path(raw_dir)
            for item in files:
                destination = (root / item.path).resolve()
                if root not in destination.parents:
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(item.content, encoding="utf-8")
            tests_dir = root / "tests"
            namespace = _new_generated_namespace(tests_dir)
            test_rel = namespace.relative_to(root).as_posix() + "/test_regression.py"
            (namespace / "test_regression.py").write_text(test_content, encoding="utf-8")
            if fixture_content.strip():
                (namespace / "conftest.py").write_text(fixture_content, encoding="utf-8")
            junit_path = root / "junit.xml"
            env = {
                "PATH": os.environ.get("PATH", ""),
                "PYTHONPATH": os.pathsep.join(
                    [str(root), str(root / "src"), os.environ.get("PYTHONPATH", "")]
                ).strip(os.pathsep),
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONHASHSEED": "0",
                "LANG": "C.UTF-8",
                "TEMP": str(root),
                "TMP": str(root),
                "TF_JUNIT_PATH": str(junit_path),
                "TF_JUNIT_LIMIT": str(self.settings.max_output_bytes),
            }
            if "SYSTEMROOT" in os.environ:
                env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
            nodes = tuple(item for item in target_nodes if item.strip())
            if not nodes:
                nodes = test_functions(test_content)
            selectors = [f"{test_rel}::{name}" for name in nodes] or [test_rel]
            command = [
                sys.executable,
                "-m",
                "pytest",
                *selectors,
                "-q",
                "-s",
                "--maxfail=5",
                "-p",
                "no:cacheprovider",
                "-p",
                "test_foundry.adapters.junit_plugin",
            ]
            process = subprocess.Popen(
                command,
                cwd=root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=os.name != "nt",
                creationflags=(
                    int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
                    if os.name == "nt"
                    else 0
                ),
            )
            job = _WindowsJob(process)
            stdout_capture = _Capture(self.settings.max_output_bytes)
            stderr_capture = _Capture(self.settings.max_output_bytes)
            readers = [
                threading.Thread(
                    target=_drain, args=(process.stdout, stdout_capture), daemon=True
                ),
                threading.Thread(
                    target=_drain, args=(process.stderr, stderr_capture), daemon=True
                ),
            ]
            for thread in readers:
                thread.start()
            timed_out = False
            tree_terminated = False
            tree_incomplete = False
            try:
                process.wait(timeout=self.settings.run_timeout_seconds)
            except subprocess.TimeoutExpired:
                timed_out = True
                tree_terminated = _kill_tree(process, job)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=5)
            for thread in readers:
                thread.join(timeout=1)
            if any(thread.is_alive() for thread in readers):
                # A descendant inherited stdout/stderr after pytest exited.
                # Kill the remaining process tree, then force the pipes closed.
                if not tree_terminated:
                    tree_terminated = _kill_tree(process, job)
                for thread in readers:
                    thread.join(timeout=2)
                if any(thread.is_alive() for thread in readers):
                    _abort_pipes(process)
                    for thread in readers:
                        thread.join(timeout=1)
                tree_incomplete = any(thread.is_alive() for thread in readers)
            else:
                _close_pipes(process)
            if process.returncode is None:
                tree_terminated = _kill_tree(process, job) or tree_terminated
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=3)
            exit_code = 124 if timed_out else int(process.returncode or 0)
            junit_xml, junit_truncated = _read_limited(
                junit_path, self.settings.max_output_bytes
            )
            junit_truncated = junit_truncated or Path(str(junit_path) + ".truncated").exists()
            duration_ms = int((time.monotonic() - started) * 1000)
            stderr = stderr_capture.text()
            if timed_out:
                stderr = (
                    stderr
                    + f"\n执行超过 {self.settings.run_timeout_seconds}s，已终止进程树。"
                )[: self.settings.max_output_bytes]
            if tree_terminated and not timed_out:
                note = "\n执行结束后发现仍存活的子进程，已终止进程树。"
                stderr = (stderr + note)[: self.settings.max_output_bytes]
            if tree_incomplete:
                note = "\n子进程清理未能完全确认；已强制关闭采集管道，未形成可信结论。"
                stderr = (stderr + note)[: self.settings.max_output_bytes]
            job.close()
            return ExecutionResult(
                exit_code=exit_code,
                duration_ms=duration_ms,
                stdout=stdout_capture.text(),
                stderr=stderr,
                junit_xml=junit_xml,
                timed_out=timed_out,
                stdout_truncated=stdout_capture.truncated,
                stderr_truncated=stderr_capture.truncated,
                junit_truncated=junit_truncated,
                process_tree_terminated=tree_terminated,
                process_tree_incomplete=tree_incomplete,
            )


class _Capture:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.data = bytearray()
        self.truncated = False

    def add(self, chunk: bytes) -> None:
        remaining = self.limit - len(self.data)
        if remaining > 0:
            self.data.extend(chunk[:remaining])
        if len(chunk) > remaining:
            self.truncated = True

    def text(self) -> str:
        value = bytes(self.data).decode("utf-8", errors="replace")
        if self.truncated:
            value += "\n[输出已截断]"
        return value


def _drain(stream: object, capture: _Capture) -> None:
    if stream is None:
        return
    try:
        while True:
            chunk = stream.read(READ_CHUNK)  # type: ignore[attr-defined]
            if not chunk:
                break
            capture.add(chunk)
    except (OSError, ValueError):
        return


def _read_limited(path: Path, limit: int) -> tuple[str, bool]:
    if not path.exists():
        return "", False
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    truncated = len(raw) > limit
    if truncated:
        raw = raw[:limit]
        return raw.decode("utf-8", errors="replace") + "\n[输出已截断]", True
    return raw.decode("utf-8", errors="replace"), False


def _kill_tree(process: subprocess.Popen[bytes], job: _WindowsJob | None = None) -> bool:
    """Terminate the whole tree even when the direct parent already exited."""
    if job is not None and job.terminate():
        return True
    try:
        if os.name == "nt":
            result = subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                check=False,
                timeout=KILL_GRACE_SECONDS,
            )
            return result.returncode == 0
        killpg = getattr(os, "killpg", None)
        sigkill = getattr(signal, "SIGKILL", None)
        if killpg is not None and sigkill is not None:
            try:
                # start_new_session makes the direct child the process-group
                # leader.  The pgid remains valid while any descendant lives.
                killpg(process.pid, sigkill)
            except ProcessLookupError:
                return True
            return True
    except (PermissionError, OSError, subprocess.TimeoutExpired):
        with contextlib.suppress(OSError):
            process.kill()
    return False


def _close_pipes(process: subprocess.Popen[bytes]) -> None:
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()


def _abort_pipes(process: subprocess.Popen[bytes]) -> None:
    """Close pipe descriptors without waiting for a reader thread's lock."""
    for stream in (process.stdout, process.stderr):
        if stream is None:
            continue
        with contextlib.suppress(OSError, ValueError):
            os.close(stream.fileno())


class _WindowsJob:
    """Best-effort Job Object so descendants die when pytest exits."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self._handle: int | None = None
        self._kernel32: object | None = None
        if os.name != "nt":
            return
        try:
            import ctypes

            win_dll = getattr(ctypes, "WinDLL")  # noqa: B009
            kernel32 = win_dll("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p
            kernel32.SetInformationJobObject.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_uint,
            ]
            kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                return
            # JOBOBJECT_EXTENDED_LIMIT_INFORMATION; LimitFlags lives at byte 16
            # (two LARGE_INTEGER fields before it).
            info = ctypes.create_string_buffer(144)
            ctypes.c_uint32.from_buffer(info, 16).value = 0x00002000
            if not kernel32.SetInformationJobObject(handle, 9, info, len(info)):
                kernel32.CloseHandle(handle)
                return
            process_handle = ctypes.c_void_p(int(process._handle))  # type: ignore[attr-defined]
            if not kernel32.AssignProcessToJobObject(handle, process_handle):
                kernel32.CloseHandle(handle)
                return
            self._handle = int(handle)
            self._kernel32 = kernel32
        except (AttributeError, OSError, TypeError, ValueError):
            self._handle = None
            self._kernel32 = None

    def terminate(self) -> bool:
        if self._handle is None or self._kernel32 is None:
            return False
        try:
            self._kernel32.TerminateJobObject(self._handle, 1)  # type: ignore[attr-defined]
            return True
        except (AttributeError, OSError):
            return False

    def close(self) -> None:
        if self._handle is not None and self._kernel32 is not None:
            with contextlib.suppress(AttributeError, OSError):
                self._kernel32.CloseHandle(self._handle)  # type: ignore[attr-defined]
        self._handle = None
        self._kernel32 = None
