import contextlib
import contextvars
import sys
import threading

from django.db import models

_validation_enabled = contextvars.ContextVar("compiler_validation_enabled", default=False)
_stdout_buffer = contextvars.ContextVar("compiler_stdout_buffer", default=None)
_patch_lock = threading.Lock()
_patched = False
_stdout_patched = False


class _ContextStdoutProxy:
    """
    Thread- and async-task-safe stdout proxy that routes writes to the active
    ContextVar buffer when set, and delegates to the original stdout otherwise.
    """

    def __init__(self, fallback):
        self._fallback = fallback

    def _target(self):
        buf = _stdout_buffer.get()
        return buf if buf is not None else self._fallback

    def write(self, data):
        return self._target().write(data)

    def writelines(self, lines):
        return self._target().writelines(lines)

    def flush(self):
        return self._target().flush()

    def __getattr__(self, name):
        return getattr(self._target(), name)


def _ensure_stdout_patched():
    global _stdout_patched
    if _stdout_patched:
        return
    with _patch_lock:
        if _stdout_patched:
            return
        if not isinstance(sys.stdout, _ContextStdoutProxy):
            sys.stdout = _ContextStdoutProxy(sys.stdout)
        _stdout_patched = True


@contextlib.contextmanager
def capture_stdout(buffer):
    """
    Capture stdout writes into `buffer` for the current thread/task context
    only, avoiding races caused by contextlib.redirect_stdout on global
    sys.stdout under concurrent requests.
    """
    _ensure_stdout_patched()
    token = _stdout_buffer.set(buffer)
    try:
        yield buffer
    finally:
        _stdout_buffer.reset(token)


def _ensure_save_patched():
    """
    Install a single thread-safe wrapper around models.Model.save.
    Validation is toggled per-execution-context via a ContextVar so concurrent
    requests never clobber each other or affect unrelated Django saves.
    """
    global _patched
    if _patched:
        return
    with _patch_lock:
        if _patched:
            return
        original_save = models.Model.save

        def save_validated(self, *args, **kwargs):
            if _validation_enabled.get():
                self.full_clean()
            return original_save(self, *args, **kwargs)

        models.Model.save = save_validated
        _patched = True


@contextlib.contextmanager
def enforce_validation():
    """
    Enable Django full_clean() validation for Model.save() calls within the
    current thread/task context only.
    """
    _ensure_save_patched()
    token = _validation_enabled.set(True)
    try:
        yield
    finally:
        _validation_enabled.reset(token)
