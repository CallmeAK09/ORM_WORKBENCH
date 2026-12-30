import builtins
import contextlib
import contextvars
import sys
import threading

from django.db import models

from .validator import SecurityException, is_import_allowed

_validation_enabled = contextvars.ContextVar("compiler_validation_enabled", default=False)
_stdout_buffer = contextvars.ContextVar("compiler_stdout_buffer", default=None)
_patch_lock = threading.Lock()
_patched = False
_stdout_patched = False


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    """
    Restricted __import__ enforcing the same allowlist as ASTValidator.
    """
    if level and level > 0:
        raise SecurityException("Relative imports are not allowed.")
    if fromlist:
        for item in fromlist:
            if item == "*" or not is_import_allowed(name, item):
                raise SecurityException(f"Importing '{item}' from '{name}' is not allowed.")
    elif not is_import_allowed(name):
        raise SecurityException(f"Importing '{name}' is not allowed.")
    return builtins.__import__(name, globals, locals, fromlist, level)


SAFE_BUILTINS = {
    "__build_class__": builtins.__build_class__,
    "__import__": _safe_import,
    "abs": abs,
    "all": all,
    "any": any,
    "bin": bin,
    "bool": bool,
    "bytes": bytes,
    "chr": chr,
    "dict": dict,
    "divmod": divmod,
    "enumerate": enumerate,
    "filter": filter,
    "float": float,
    "frozenset": frozenset,
    "hex": hex,
    "int": int,
    "isinstance": isinstance,
    "issubclass": issubclass,
    "iter": iter,
    "len": len,
    "list": list,
    "map": map,
    "max": max,
    "min": min,
    "next": next,
    "object": object,
    "oct": oct,
    "ord": ord,
    "pow": pow,
    "print": print,
    "range": range,
    "repr": repr,
    "reversed": reversed,
    "round": round,
    "set": set,
    "slice": slice,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "super": super,
    "tuple": tuple,
    "zip": zip,
    "None": None,
    "True": True,
    "False": False,
    "Exception": Exception,
    "ValueError": ValueError,
    "TypeError": TypeError,
    "KeyError": KeyError,
    "IndexError": IndexError,
    "AttributeError": AttributeError,
    "ZeroDivisionError": ZeroDivisionError,
    "StopIteration": StopIteration,
    "NotImplementedError": NotImplementedError,
}


class ReadOnlyConnectionView:
    """
    Restricted read-only facade exposed as `connection` inside the compiler
    sandbox so user code cannot call cursor(), close(), or inspect settings.
    """

    def __init__(self, session_conn):
        self._conn = session_conn

    @property
    def vendor(self):
        return self._conn.vendor

    @property
    def alias(self):
        return self._conn.alias

    @property
    def queries(self):
        return list(self._conn.queries)


class LimitedStringIO:
    """
    StringIO-compatible buffer that caps captured stdout to avoid memory
    exhaustion from unbounded print() output.
    """

    def __init__(self, max_bytes: int = 100_000):
        self._max_bytes = max_bytes
        self._parts: list[str] = []
        self._size = 0
        self.truncated = False

    def write(self, data):
        if not isinstance(data, str):
            data = str(data)
        if self.truncated:
            return len(data)
        remaining = self._max_bytes - self._size
        encoded_len = len(data.encode("utf-8", errors="replace"))
        if encoded_len <= remaining:
            self._parts.append(data)
            self._size += encoded_len
        else:
            # Slice approximately to fit remaining budget cleanly
            clipped = data.encode("utf-8", errors="replace")[: max(remaining, 0)].decode(
                "utf-8", errors="ignore"
            )
            if clipped:
                self._parts.append(clipped)
            self._size = self._max_bytes
            self.truncated = True
        return len(data)

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def flush(self):
        pass

    def getvalue(self) -> str:
        text = "".join(self._parts)
        if self.truncated:
            text += "\n... [output truncated at size limit]"
        return text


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
