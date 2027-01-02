"""
Isolated subprocess runner supporting two runtime backends:

1. `bwrap` (Bubblewrap — default when available):
   Enforces Linux kernel namespace isolation (`--unshare-all` for user, pid,
   ipc, uts, network, and cgroup namespaces), a clean minimal root filesystem
   with read-only mounts of only the Python runtime and `applications/compiler`,
   a writable mount of ONLY the single active session's DB directory at
   `/sandbox_db`, `--die-with-parent`, `--clearenv`, and POSIX `rlimit`s.
   Host files (`.env`, `config/`, `/etc/passwd`, sibling session DBs) and all
   network interfaces are completely unreachable at the kernel level.

2. `subprocess` (fallback when Bubblewrap is unavailable):
   Runs `python -I worker.py` in a scrubbed environment, empty temp working
   directory, and POSIX `rlimit`s. Provides resource caps and process isolation
   from the Django worker, but shares the host UID and filesystem permissions.
"""

import json
import logging
import os
import resource
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

_WORKER_SCRIPT = Path(__file__).resolve().parent / "worker.py"
_BASE_DIR = Path(settings.BASE_DIR).resolve()
_APP_DIR = _BASE_DIR / "applications"
_COMPILER_DIR = _APP_DIR / "compiler"
_VENV_DIR = Path(sys.prefix).resolve()
_SANDBOX_APP_ROOT = "/app"
_SANDBOX_VENV_ROOT = "/opt/venv"
_SANDBOX_DB_DIR = "/sandbox_db"
_SANDBOX_DB_PATH = f"{_SANDBOX_DB_DIR}/session.db"

DEFAULT_TIMEOUT_SECONDS = 5.0
DEFAULT_CPU_LIMIT_SECONDS = 4
DEFAULT_MEMORY_LIMIT_BYTES = 256 * 1024 * 1024   # 256 MB virtual address space
DEFAULT_FSIZE_LIMIT_BYTES = 20 * 1024 * 1024     # 20 MB max single file write
DEFAULT_NOFILE_LIMIT = 64
DEFAULT_MAX_OUTPUT_BYTES = 100_000
DEFAULT_MAX_RESULT_ROWS = 200
DEFAULT_MAX_DB_SIZE_BYTES = 10 * 1024 * 1024     # 10 MB per session SQLite DB
DEFAULT_TMPFS_SIZE_BYTES = 16 * 1024 * 1024      # 16 MB bounded /tmp inside bwrap
DEFAULT_MAX_CONCURRENT_EXECUTIONS = 4

_bwrap_probe_lock = threading.Lock()
_bwrap_available: bool | None = None

_semaphore_lock = threading.Lock()
_exec_semaphore: threading.BoundedSemaphore | None = None
_exec_semaphore_size: int | None = None


def _get_execution_semaphore() -> threading.BoundedSemaphore:
    global _exec_semaphore, _exec_semaphore_size
    limit = max(1, int(getattr(settings, "SANDBOX_MAX_CONCURRENT_EXECUTIONS", DEFAULT_MAX_CONCURRENT_EXECUTIONS)))
    with _semaphore_lock:
        if _exec_semaphore is None or _exec_semaphore_size != limit:
            _exec_semaphore = threading.BoundedSemaphore(limit)
            _exec_semaphore_size = limit
        return _exec_semaphore


def is_bwrap_available() -> bool:
    global _bwrap_available
    if _bwrap_available is not None:
        return _bwrap_available
    with _bwrap_probe_lock:
        if _bwrap_available is not None:
            return _bwrap_available
        bwrap = shutil.which("bwrap")
        if not bwrap or os.name != "posix":
            _bwrap_available = False
            return False
        try:
            probe = subprocess.run(
                [
                    bwrap,
                    "--ro-bind", "/usr", "/usr",
                    "--ro-bind", "/lib", "/lib",
                    "--ro-bind", "/lib64", "/lib64",
                    "--ro-bind", "/bin", "/bin",
                    "--unshare-all",
                    "--die-with-parent",
                    "--clearenv",
                    "/bin/true",
                ],
                capture_output=True,
                timeout=3,
            )
            _bwrap_available = probe.returncode == 0
        except Exception:
            _bwrap_available = False
        return _bwrap_available


def get_sandbox_backend() -> str:
    """
    Return the active sandbox backend name: `'bwrap'` or `'subprocess'`.
    """
    configured = str(getattr(settings, "SANDBOX_BACKEND", "auto")).strip().lower()
    if configured == "subprocess":
        return "subprocess"
    if configured == "bwrap":
        if is_bwrap_available():
            return "bwrap"
        raise RuntimeError("SANDBOX_BACKEND='bwrap' is configured, but Bubblewrap is unavailable on this host.")
    return "bwrap" if is_bwrap_available() else "subprocess"


def _make_preexec_fn(cpu_limit: int, mem_limit: int, fsize_limit: int, nofile_limit: int):
    def _apply_limits():
        os.setsid()
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if hasattr(resource, "RLIMIT_CPU"):
            resource.setrlimit(resource.RLIMIT_CPU, (cpu_limit, cpu_limit))
        if hasattr(resource, "RLIMIT_AS"):
            resource.setrlimit(resource.RLIMIT_AS, (mem_limit, mem_limit))
        if hasattr(resource, "RLIMIT_FSIZE"):
            resource.setrlimit(resource.RLIMIT_FSIZE, (fsize_limit, fsize_limit))
        if hasattr(resource, "RLIMIT_NOFILE"):
            resource.setrlimit(resource.RLIMIT_NOFILE, (nofile_limit, nofile_limit))

    return _apply_limits


def _build_minimal_env() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONUNBUFFERED": "1",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }


def _build_bwrap_command(db_path: Path, tmpfs_size_bytes: int | None = None) -> list[str]:
    bwrap = shutil.which("bwrap")
    worker_inside = f"{_SANDBOX_APP_ROOT}/applications/compiler/sandbox/worker.py"
    session_dir = db_path.parent
    tmpfs_size = int(
        tmpfs_size_bytes
        if tmpfs_size_bytes is not None
        else getattr(settings, "SANDBOX_TMPFS_SIZE_BYTES", DEFAULT_TMPFS_SIZE_BYTES)
    )

    cmd = [
        bwrap,
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--setenv", "PATH", f"{_SANDBOX_VENV_ROOT}/bin:/usr/bin:/bin",
        "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        "--setenv", "PYTHONNOUSERSITE", "1",
        "--setenv", "PYTHONUNBUFFERED", "1",
        "--setenv", "LANG", "C.UTF-8",
        "--setenv", "LC_ALL", "C.UTF-8",
    ]

    # Minimal read-only OS runtime directories
    for sys_dir in ("/usr", "/lib", "/lib64", "/bin", "/etc/alternatives"):
        if os.path.exists(sys_dir):
            cmd.extend(["--ro-bind", sys_dir, sys_dir])

    # Mount virtualenv at /opt/venv so the host path/username is never exposed
    python_exec = f"{_SANDBOX_VENV_ROOT}/bin/python"
    if _VENV_DIR.exists() and not str(_VENV_DIR).startswith("/usr/"):
        cmd.extend([
            "--dir", "/opt",
            "--ro-bind", str(_VENV_DIR), _SANDBOX_VENV_ROOT,
        ])
    else:
        python_exec = os.path.normpath(os.path.abspath(sys.executable))

    # Read-only compiler app ONLY (no config/, no .env, no contact/, no templates/)
    cmd.extend([
        "--dir", _SANDBOX_APP_ROOT,
        "--dir", f"{_SANDBOX_APP_ROOT}/applications",
        "--ro-bind", str(_APP_DIR / "__init__.py"), f"{_SANDBOX_APP_ROOT}/applications/__init__.py",
        "--ro-bind", str(_COMPILER_DIR), f"{_SANDBOX_APP_ROOT}/applications/compiler",
    ])

    # Writable mount of ONLY the single active session directory (DB + journal),
    # bounded /tmp tmpfs, and read-only root filesystem (remount-ro /).
    cmd.extend([
        "--bind", str(session_dir), _SANDBOX_DB_DIR,
        "--proc", "/proc",
        "--dev", "/dev",
        "--size", str(max(1024 * 1024, tmpfs_size)),
        "--tmpfs", "/tmp",
        "--remount-ro", "/",
        "--chdir", "/tmp",
        python_exec, "-I", worker_inside,
    ])
    return cmd


def _describe_termination(returncode: int) -> str:
    if returncode < 0:
        sig = -returncode
        if sig == getattr(signal, "SIGXCPU", -1):
            return "Execution stopped: CPU time limit exceeded."
        if sig == getattr(signal, "SIGXFSZ", -1):
            return "Execution stopped: file size limit exceeded."
        if sig in (
            getattr(signal, "SIGKILL", -1),
            getattr(signal, "SIGABRT", -1),
            getattr(signal, "SIGSEGV", -1),
        ):
            return "Execution stopped: memory or resource limit exceeded."
        return "Execution terminated unexpectedly due to a resource restriction."
    return "Execution failed unexpectedly inside the isolated worker."


def _check_db_size_limit(db_path: Path, max_bytes: int) -> bool:
    total = 0
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = db_path.parent / (db_path.name + suffix)
        if candidate.exists() and not candidate.is_symlink():
            try:
                total += candidate.stat().st_size
            except OSError:
                pass
    return total <= max_bytes


def run_in_sandbox(
    *,
    mode: str,
    db_path: Path,
    app_label: str,
    models_code: str = "",
    old_models_code: str = "",
    query_code: str = "",
) -> dict:
    """
    Execute a compiler operation inside an isolated worker using the configured
    runtime backend (`bwrap` namespace isolation when available, else hardened
    `subprocess` fallback). Protected by a process-level concurrency semaphore
    and per-session SQLite storage quota.
    """
    timeout_s = float(getattr(settings, "SANDBOX_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS))
    cpu_limit = int(getattr(settings, "SANDBOX_CPU_LIMIT_SECONDS", DEFAULT_CPU_LIMIT_SECONDS))
    mem_limit = int(getattr(settings, "SANDBOX_MEMORY_LIMIT_BYTES", DEFAULT_MEMORY_LIMIT_BYTES))
    fsize_limit = int(getattr(settings, "SANDBOX_FSIZE_LIMIT_BYTES", DEFAULT_FSIZE_LIMIT_BYTES))
    nofile_limit = int(getattr(settings, "SANDBOX_NOFILE_LIMIT", DEFAULT_NOFILE_LIMIT))
    max_output_bytes = int(getattr(settings, "SANDBOX_MAX_OUTPUT_BYTES", DEFAULT_MAX_OUTPUT_BYTES))
    max_result_rows = int(getattr(settings, "SANDBOX_MAX_RESULT_ROWS", DEFAULT_MAX_RESULT_ROWS))
    max_db_size_bytes = int(getattr(settings, "SANDBOX_MAX_DB_SIZE_BYTES", DEFAULT_MAX_DB_SIZE_BYTES))

    if mode != "inspect" and not _check_db_size_limit(db_path, max_db_size_bytes):
        return {
            "status": "error",
            "output": "Session database storage limit exceeded. Please delete records or reset your session.",
        }

    semaphore = _get_execution_semaphore()
    if not semaphore.acquire(timeout=2.0):
        return {
            "status": "error",
            "output": "Server is currently busy executing other queries. Please try again in a moment.",
        }

    try:
        try:
            backend = get_sandbox_backend()
        except RuntimeError as exc:
            logger.error("Sandbox backend configuration error: %s", exc)
            return {
                "status": "error",
                "output": "Execution sandbox is currently unavailable.",
            }

        use_bwrap = backend == "bwrap"
        worker_base_dir = _SANDBOX_APP_ROOT if use_bwrap else str(_BASE_DIR)
        worker_db_path = _SANDBOX_DB_PATH if use_bwrap else str(db_path)

        payload = json.dumps({
            "mode": mode,
            "base_dir": worker_base_dir,
            "db_path": worker_db_path,
            "app_label": app_label,
            "models_code": models_code,
            "old_models_code": old_models_code,
            "query_code": query_code,
            "max_output_bytes": max_output_bytes,
            "max_result_rows": max_result_rows,
            "max_db_size_bytes": max_db_size_bytes,
        })

        # Bubblewrap spawns Python as a child; give bwrap itself no tighter AS limit than Python needs
        effective_nofile = max(nofile_limit, 96) if use_bwrap else nofile_limit
        preexec = (
            _make_preexec_fn(cpu_limit, mem_limit, fsize_limit, effective_nofile)
            if os.name == "posix"
            else None
        )

        with tempfile.TemporaryDirectory(prefix="orm_wb_sandbox_") as sandbox_cwd:
            cmd = (
                _build_bwrap_command(db_path)
                if use_bwrap
                else [sys.executable, "-I", str(_WORKER_SCRIPT)]
            )
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=sandbox_cwd,
                env=_build_minimal_env(),
                preexec_fn=preexec,
            )
            try:
                stdout, stderr = proc.communicate(input=payload, timeout=timeout_s)
            except subprocess.TimeoutExpired:
                try:
                    if os.name == "posix":
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except ProcessLookupError:
                    pass
                proc.communicate()
                logger.warning("Sandbox execution timed out (backend=%s, mode=%s, limit=%ss)", backend, mode, timeout_s)
                return {
                    "status": "error",
                    "output": f"Execution timed out (limit: {timeout_s:g}s). Check for infinite loops or expensive queries.",
                }

        if proc.returncode != 0:
            logger.warning(
                "Sandbox worker exited abnormally (backend=%s, mode=%s, rc=%s): %s",
                backend,
                mode,
                proc.returncode,
                (stderr or "")[:500],
            )
            return {"status": "error", "output": _describe_termination(proc.returncode)}

        if not stdout:
            logger.warning("Sandbox worker returned empty stdout (backend=%s, mode=%s)", backend, mode)
            return {"status": "error", "output": "Execution produced no response."}

        try:
            result = json.loads(stdout)
        except json.JSONDecodeError:
            logger.warning("Sandbox worker produced invalid JSON (backend=%s, len=%d)", backend, len(stdout))
            return {"status": "error", "output": "Execution returned an unreadable response."}

        if not isinstance(result, dict) or "status" not in result:
            return {"status": "error", "output": "Execution returned an invalid response format."}

        return result
    finally:
        semaphore.release()
