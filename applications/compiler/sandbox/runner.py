"""
Subprocess runner enforcing OS-level resource limits (wall-clock timeout, CPU,
virtual memory, file size, open descriptors, scrubbed environment, and isolated
working directory) around user-code execution in `worker.py`.
"""

import json
import logging
import os
import resource
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from django.conf import settings

logger = logging.getLogger(__name__)

_WORKER_SCRIPT = Path(__file__).resolve().parent / "worker.py"
_BASE_DIR = Path(settings.BASE_DIR).resolve()

DEFAULT_TIMEOUT_SECONDS = 5.0
DEFAULT_CPU_LIMIT_SECONDS = 4
DEFAULT_MEMORY_LIMIT_BYTES = 256 * 1024 * 1024  # 256 MB virtual address space
DEFAULT_FSIZE_LIMIT_BYTES = 20 * 1024 * 1024    # 20 MB max single file write
DEFAULT_NOFILE_LIMIT = 64
DEFAULT_MAX_OUTPUT_BYTES = 100_000


def _make_preexec_fn(cpu_limit: int, mem_limit: int, fsize_limit: int, nofile_limit: int):
    def _apply_limits():
        # Start a new session so a timeout kills the whole process group cleanly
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
    """
    Provide a strictly scrubbed environment so the worker never inherits
    SECRET_KEY, DATABASE_URL, cloud credentials, or host user variables.
    """
    return {
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": str(_BASE_DIR),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONUNBUFFERED": "1",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }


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
    Execute a compiler operation inside a short-lived subprocess with scrubbed
    environment variables, an empty working directory, and POSIX rlimits.
    """
    timeout_s = float(getattr(settings, "SANDBOX_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS))
    cpu_limit = int(getattr(settings, "SANDBOX_CPU_LIMIT_SECONDS", DEFAULT_CPU_LIMIT_SECONDS))
    mem_limit = int(getattr(settings, "SANDBOX_MEMORY_LIMIT_BYTES", DEFAULT_MEMORY_LIMIT_BYTES))
    fsize_limit = int(getattr(settings, "SANDBOX_FSIZE_LIMIT_BYTES", DEFAULT_FSIZE_LIMIT_BYTES))
    nofile_limit = int(getattr(settings, "SANDBOX_NOFILE_LIMIT", DEFAULT_NOFILE_LIMIT))
    max_output_bytes = int(getattr(settings, "SANDBOX_MAX_OUTPUT_BYTES", DEFAULT_MAX_OUTPUT_BYTES))

    payload = json.dumps({
        "mode": mode,
        "base_dir": str(_BASE_DIR),
        "db_path": str(db_path),
        "app_label": app_label,
        "models_code": models_code,
        "old_models_code": old_models_code,
        "query_code": query_code,
        "max_output_bytes": max_output_bytes,
    })

    preexec = (
        _make_preexec_fn(cpu_limit, mem_limit, fsize_limit, nofile_limit)
        if os.name == "posix"
        else None
    )

    with tempfile.TemporaryDirectory(prefix="orm_wb_sandbox_") as sandbox_cwd:
        proc = subprocess.Popen(
            [sys.executable, "-I", str(_WORKER_SCRIPT)],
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
            return {
                "status": "error",
                "output": f"Execution timed out (limit: {timeout_s:g}s). Check for infinite loops or expensive queries.",
            }

    if proc.returncode != 0:
        if stderr:
            logger.warning("Sandbox worker exited (%s): %s", proc.returncode, stderr[:500])
        return {"status": "error", "output": _describe_termination(proc.returncode)}

    if not stdout:
        if stderr:
            logger.warning("Sandbox worker produced empty stdout: %s", stderr[:500])
        return {"status": "error", "output": "Execution produced no response."}

    try:
        result = json.loads(stdout)
    except json.JSONDecodeError:
        logger.warning("Sandbox worker produced invalid JSON (len=%d)", len(stdout))
        return {"status": "error", "output": "Execution returned an unreadable response."}

    if not isinstance(result, dict) or "status" not in result:
        return {"status": "error", "output": "Execution returned an invalid response format."}

    return result
