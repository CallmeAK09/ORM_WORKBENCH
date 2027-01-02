# Cybersecurity Threat Assessment — ORM Workbench

**Branch:** `feat/security`
**Assessment Date:** 2026-12-31
**Assessment Type:** Read-Only Independent Threat Assessment & Adversarial Sandbox Testing
**Target Scope:** Django backend (`config/`, `applications/compiler/`, `applications/contact/`, `applications/documentation/`), Bubblewrap sandbox (`runner.py`, `worker.py`, `validator.py`, `executor.py`), per-session SQLite storage, templates/JS, dependencies, and deployment configuration.

> **Important Disclaimer:** No application code or configuration files were modified during this assessment. All active exploit probes ran exclusively inside disposable temporary directories (`tempfile.TemporaryDirectory`) with Bubblewrap isolation enabled. **This assessment does not claim the project is free from vulnerabilities.** Unexecuted scans (`pip-audit`, `bandit`, `semgrep`, `gitleaks`, OWASP ZAP) are explicitly reported as not run because those tools are not installed in this environment.

---

## 1. Executive Summary

ORM Workbench's **Bubblewrap OS-level isolation boundary (`bwrap --unshare-all`) held strongly** against every probe: host `.env`, `config/settings.py`, `/etc/passwd`, `/home`, sibling session databases, inherited file descriptors, and network interfaces were all inaccessible inside the sandbox worker.

However, adversarial testing uncovered **a Critical Python-layer sandbox escape** (`from django.db.models.functions.mixins import sys` → `sys.modules['subprocess'].check_output(...)` achieving arbitrary command execution inside the worker, and **full host RCE** if the `subprocess` fallback is ever used), along with **three High-severity findings** (`RawSQL` arbitrary SQL expressions, nested-class bypass of `inject_app_label()` / reserved `db_table` checks, and `/sandbox_db` disk quota bypass via arbitrary files created from the sandbox escape) plus **multi-worker production gaps** and **missing CI security scanners**.

### Summary Table

| ID | Title | Severity | Status | Component |
|---|---|---|---|---|
| CYB-01 | Python sandbox escape to arbitrary OS command execution via leaked `sys` module | **Critical** | Confirmed | `sandbox/validator.py`, `sandbox/executor.py` |
| CYB-02 | `/sandbox_db` storage quota bypass via arbitrary file writes (`dd` via CYB-01) | **High** | Confirmed | `sandbox/runner.py`, `sandbox/worker.py` |
| CYB-03 | Arbitrary SQL expressions via allowed `django.db.models.expressions.RawSQL` | **High** | Confirmed | `sandbox/validator.py` |
| CYB-04 | Nested class definitions bypass `inject_app_label()` & reserved `db_table` check | **High** | Confirmed | `services/model_service.py` |
| CYB-05 | Multi-worker rate limiting & concurrency limits not shared across processes | **High (multi-worker prod)** | Confirmed | `config/settings.py`, `sandbox/runner.py` |
| CYB-06 | `subprocess` fallback mode exposes full host security context (amplifies CYB-01 to host RCE) | **High (if misconfigured)** | Confirmed | `sandbox/runner.py`, `config/settings.py` |
| CYB-07 | Custom model `__str__` runs outside SQLite authorizer, row limit, and `LimitedStringIO` | **Medium** | Confirmed | `sandbox/worker.py`, `services/model_service.py` |
| CYB-08 | Unbounded `TextField` values in `tables_data` bypass `LimitedStringIO` | **Medium** | Confirmed | `serializers/serializer.py`, `services/model_service.py` |
| CYB-09 | No `seccomp-bpf` filter inside Bubblewrap (`Seccomp: 0`) | **Medium** | Confirmed | `sandbox/runner.py` |
| CYB-10 | CSP permits `'unsafe-inline'` for `script-src` and `style-src` | **Medium** | Confirmed (Accepted) | `config/middleware.py`, `templates/` |
| CYB-11 | `bwrap` exit code `137` (`128 + SIGKILL`) mismapped as generic failure | **Low** | Confirmed | `sandbox/runner.py` |
| CYB-12 | Worker JSON protocol shares `stdout` (fd 1) with sandboxed code & worker source is readable | **Low** | Confirmed | `sandbox/runner.py`, `sandbox/worker.py` |
| CYB-13 | `REMOTE_ADDR` rate-limiting behind reverse proxies (no trusted proxy layer) | **Low** | Confirmed | `compiler_service.py`, `contact_service.py` |
| CYB-14 | Automated scanners (`pip-audit`, `bandit`, `semgrep`, `gitleaks`, OWASP ZAP) unavailable | **Informational** | Not run | Tooling / CI |
| CYB-15 | `from django.utils import timezone` blocked despite `django.utils.timezone` prefix | **Informational** | Confirmed | `sandbox/validator.py` |
| CYB-16 | Unused/redundant packages in `requirements.txt` (`python-dotenv`, dual `psycopg` v2/v3) | **Informational** | Confirmed | `requirements.txt` |

---

## 2. Assessment Methodology

1. **Tool & Environment Inventory:** Checked availability of `pip-audit`, `bandit`, `semgrep`, `gitleaks`, and `zap.sh`/`zaproxy`. None were installed locally.
2. **Git & Secret Hygiene Scan:** Regex scan across all tracked files and `git log --all` history for API keys, tokens, DB URLs with credentials, and private keys.
3. **Static Code & Architecture Review:** Inspected `config/`, `applications/compiler/`, `applications/contact/`, `templates/`, and `requirements.txt`.
4. **Adversarial Sandbox Testing (Isolated Temp Dirs):** Executed targeted read-only Python probes through the real `run_in_sandbox()` Bubblewrap path:
   - Module-attribute traversal across all `ALLOWED_IMPORT_PREFIXES` submodules.
   - `RawSQL` schema dumping, `PRAGMA`, `ATTACH`, and `randomblob()` DoS probes.
   - Nested class definitions (`if True: class ...`) against `inject_app_label()`.
   - Custom model `__str__` execution during `get_tables_data()`.
   - `subprocess.check_output`, `/proc/self/status`, `/sandbox_db` file creation, and `9 ** 9 ** 8` CPU/memory bomb.
5. **OWASP ZAP Scan:** **Not performed** — neither ZAP nor an authorized isolated staging server was available in this environment.

---

## 3. Detailed Findings

### CYB-01 — Full Python Sandbox Escape to Arbitrary OS Command Execution
- **Severity:** **Critical**
- **Status:** Confirmed
- **Affected Files:** `applications/compiler/sandbox/validator.py` (`ALLOWED_IMPORT_PREFIXES`), `applications/compiler/sandbox/executor.py` (`_safe_import`)
- **Description:** `ALLOWED_IMPORT_PREFIXES` allows importing from *any* submodule under `django.db.models`. Automated inspection showed two submodules expose stdlib `sys` directly: `django.db.models.functions.mixins` and `django.db.models.sql.query`.
- **Evidence & Reproduction:**
  ```python
  from django.db.models.functions.mixins import sys
  sp = sys.modules["subprocess"]
  print(sp.check_output(["id"], text=True).strip())
  ```
  Executed via `run_in_sandbox()`:
  - `status: success`
  - Output: `uid=1000 gid=1000 groups=1000,65534`, `CapEff: 0000000000000000`, `NoNewPrivs: 1`, `Seccomp: 0`.
  - `os.system("id")` also executed and corrupted the worker's JSON stdout stream (`Execution returned an unreadable response.`).
- **Impact:**
  - **Under `bwrap` mode:** Complete bypass of Python AST restrictions, SQLite `set_authorizer`, `PRAGMA max_page_count`, `QuerySet` row limits, and `LimitedStringIO`. Host secrets, `.env`, `/etc/passwd`, `/home`, sibling DBs, and network remained inaccessible thanks to Bubblewrap.
  - **Under `subprocess` fallback mode:** **Full host RCE** with access to `.env` (`SECRET_KEY`, `DATABASE_URL`, `EMAIL_HOST_PASSWORD`), sibling session DBs, and network.
- **Recommended Remediation:**
  1. Replace the broad `django.db.models` prefix allowlist with an **explicit symbol allowlist** (no submodule wildcards).
  2. Never permit `subprocess` fallback in production (`SANDBOX_BACKEND=bwrap`).
  3. Add a `seccomp-bpf` filter in Bubblewrap (CYB-09) and isolate worker JSON IPC on a dedicated FD (CYB-12).

### CYB-02 — `/sandbox_db` Storage Quota Bypass via Arbitrary File Writes
- **Severity:** **High**
- **Status:** Confirmed
- **Affected Files:** `applications/compiler/sandbox/runner.py` (`_check_db_size_limit`), `applications/compiler/sandbox/worker.py` (`_apply_sqlite_quotas`)
- **Description:** `PRAGMA max_page_count` restricts only `session.db` SQLite pages, and `_check_db_size_limit()` sums only `session.db` + SQLite sidecars (`-wal`, `-shm`, `-journal`). Chained with CYB-01, an attacker can write arbitrary files inside `/sandbox_db` up to `RLIMIT_FSIZE` (20 MB per file, across unlimited filenames).
- **Evidence & Reproduction:**
  With `SANDBOX_MAX_DB_SIZE_BYTES=131072`:
  ```python
  from django.db.models.functions.mixins import sys
  sys.modules["subprocess"].check_call(["dd", "if=/dev/zero", "of=/sandbox_db/extra.bin", "bs=1024", "count=300", "status=none"])
  ```
  Result: `status=success`, directory contained `['extra.bin:307200', 'session.db:49152']`.
- **Impact:** Disk exhaustion of the `SESSION_DB_DIR` volume.
- **Recommended Remediation:** Fix CYB-01; sum **all** files inside `session_dir` in `_check_db_size_limit()`; enforce OS-level filesystem quota or size-bounded backing store on `SESSION_DB_DIR`.

### CYB-03 — Arbitrary SQL Expressions via `RawSQL`
- **Severity:** **High**
- **Status:** Confirmed
- **Affected Files:** `applications/compiler/sandbox/validator.py` (`ALLOWED_IMPORT_PREFIXES`)
- **Description:** `from django.db.models.expressions import RawSQL` passes the `django.db.models` prefix allowlist, bypassing the ban on `.raw()`, `.extra()`, and `.cursor()`.
- **Evidence & Reproduction:**
  - `RawSQL("SELECT group_concat(name) FROM sqlite_master", ())` → `status=success`, returned full schema table/index list.
  - `RawSQL("SELECT sql FROM sqlite_master WHERE type='table'", ())` → `status=success`, returned DDL.
  - `RawSQL("hex(randomblob(2000000))", ())` → `status=success`, output length `4,000,000` chars.
- **Impact:** Bypasses SQL abstraction restrictions and enables CPU/memory DoS via expensive SQLite expressions.
- **Recommended Remediation:** Block `RawSQL` explicitly and move to an explicit symbol allowlist for `django.db.models`.

### CYB-04 — Nested Class Definitions Bypass `inject_app_label()` & Reserved `db_table` Check
- **Severity:** **High**
- **Status:** Confirmed
- **Affected Files:** `applications/compiler/services/model_service.py` (`inject_app_label`)
- **Description:** `inject_app_label()` iterates only over top-level `tree.body`. Model classes defined inside `if True:`, functions, or loops bypass both `app_label` injection and the reserved `Meta.db_table` validation.
- **Evidence & Reproduction:**
  ```python
  if True:
      class Hijack(models.Model):
          name = models.CharField(max_length=100)
          class Meta:
              app_label = "compiler"
              db_table = "compiler_author"
  ```
  `save_models` returned `status=success` (`Models saved successfully.`), and `execute_query` queried `compiler_author` directly (`<QuerySet [5, 2]>`).
- **Impact:** Bypasses custom-model table isolation and `app_label` scoping inside the session DB.
- **Recommended Remediation:** Replace the `tree.body` loop with an `ast.NodeTransformer` walking all nested scopes, and enforce `app_label` / `db_table` rules at model-creation time inside `worker.py` (e.g., guarding `ModelBase.__new__`).

### CYB-05 — Multi-Worker Rate Limiting & Concurrency Limits Not Shared
- **Severity:** **High (multi-worker production)**
- **Status:** Confirmed
- **Affected Files:** `config/settings.py` (default `CACHES`), `applications/compiler/sandbox/runner.py` (`_exec_semaphore`)
- **Description:** Both Django's default `LocMemCache` and `_exec_semaphore = threading.BoundedSemaphore(...)` are process-local. With *N* Gunicorn workers, effective compiler/contact rate limits and concurrent sandbox caps multiply by *N*.
- **Impact:** Easier request flooding, contact spam, and CPU/RAM exhaustion in multi-worker production deployments.
- **Recommended Remediation:** Configure Redis for Django `CACHES` and enforce upstream rate/concurrency limits in Nginx/Caddy.

### CYB-06 — `subprocess` Fallback Exposes Full Host Security Context
- **Severity:** **High (if misconfigured)**
- **Status:** Confirmed (code review)
- **Affected Files:** `applications/compiler/sandbox/runner.py` (`get_sandbox_backend`), `config/settings.py` (`SANDBOX_BACKEND="auto"`)
- **Description:** When `SANDBOX_BACKEND="auto"` (default) and Bubblewrap is absent, execution falls back silently to host-UID `subprocess`. Chained with CYB-01, this becomes full host RCE.
- **Recommended Remediation:** Default `SANDBOX_BACKEND` to fail closed (`bwrap`) when `DEBUG=False`, and explicitly set `SANDBOX_BACKEND=bwrap` in production.

### CYB-07 — Custom Model `__str__` Runs Outside Authorizer, Row Limit & `LimitedStringIO`
- **Severity:** **Medium**
- **Status:** Confirmed
- **Affected Files:** `applications/compiler/sandbox/worker.py`, `applications/compiler/services/model_service.py` (`get_tables_data`)
- **Description:** `get_tables_data()` calls `get_record_dict()` → `str(related_obj)` for FK/M2M fields **after** `_set_authorizer(connection, False)` and outside `_queryset_row_limit()` and `LimitedStringIO`.
- **Evidence & Reproduction:**
  - `P2.__str__` executed `RawSQL("SELECT name FROM sqlite_master LIMIT 1", ())` and returned `parent__str: "['compiler_author']"` in `tables_data`.
  - `Parent.__str__` returning `"Z" * 200000` produced a `203,983`-byte `tables_data` payload.
- **Recommended Remediation:** Keep `_set_authorizer(True)` and `_queryset_row_limit()` active while serializing custom models, and truncate `str(related_obj)` and field previews in `serializer.py`.

### CYB-08 — Unbounded `TextField` in `tables_data` Bypasses `LimitedStringIO`
- **Severity:** **Medium**
- **Status:** Confirmed
- **Affected Files:** `applications/compiler/serializers/serializer.py` (`serialize_value`), `applications/compiler/services/model_service.py`
- **Evidence:** Creating one `Author` with `bio="H" * 500000` produced `td_len=503901` (~504 KB JSON) on every subsequent request.
- **Recommended Remediation:** Truncate serialized string previews in `serialize_value()` (e.g., max 1,000 characters) while preserving full values inside SQLite.

### CYB-09 — No `seccomp-bpf` Filter Inside Bubblewrap
- **Severity:** **Medium**
- **Status:** Confirmed
- **Evidence:** `/proc/self/status` inside `bwrap` reported `Seccomp: 0`, `CapEff: 0000000000000000`, `NoNewPrivs: 1`.
- **Impact:** Shared host Linux kernel syscall surface remains unfiltered.
- **Recommended Remediation:** Apply a `seccomp-bpf` profile via `bwrap --seccomp <fd>` or deploy hostile multi-tenant workloads inside gVisor (`runsc`) / Firecracker microVMs.

### CYB-10 — CSP Permits `'unsafe-inline'` for `script-src` and `style-src`
- **Severity:** **Medium** (Accepted architectural limitation)
- **Status:** Confirmed
- **Affected Files:** `config/middleware.py`, `templates/`
- **Description:** Inline `<script>` and `<style>` blocks require `'unsafe-inline'`, weakening CSP protection if an XSS vulnerability is introduced later.
- **Recommended Remediation:** Move inline JS/CSS to external static files or add per-request CSP nonces.

### CYB-11 — `bwrap` Exit Code `137` Mismapped as Generic Worker Error
- **Severity:** **Low**
- **Status:** Confirmed
- **Affected Files:** `applications/compiler/sandbox/runner.py` (`_describe_termination`)
- **Evidence:** `9 ** 9 ** 8` caused `bwrap` to exit with `rc=137` (`128 + SIGKILL`), producing `"Execution failed unexpectedly inside the isolated worker."` instead of `"memory or resource limit exceeded."`.
- **Recommended Remediation:** Decode positive return codes `> 128` as `sig = returncode - 128`.

### CYB-12 — Worker JSON IPC Shares `stdout` (fd 1) & Worker Source Readable
- **Severity:** **Low**
- **Status:** Confirmed
- **Evidence:** `os.system("id")` polluted stdout and broke JSON parsing; `/app/applications/compiler/sandbox/worker.py` is readable inside the sandbox.
- **Recommended Remediation:** Send worker JSON responses over a dedicated inherited pipe FD (not `stdout`).

### CYB-13 — `REMOTE_ADDR` Rate Limiting Behind Reverse Proxies
- **Severity:** **Low**
- **Status:** Confirmed (code review)
- **Affected Files:** `compiler_service.py`, `contact_service.py`
- **Description:** Both rate limiters read `REMOTE_ADDR`. Behind Nginx/Cloudflare without real-IP forwarding, all users share the proxy IP.
- **Recommended Remediation:** Configure trusted proxy IP handling strictly at the reverse proxy (`set_real_ip_from` / `real_ip_header`).

### CYB-14 — External Security Scanners Not Executed Locally
- **Severity:** **Informational**
- **Status:** Not run (tools unavailable)
- **Evidence:** `pip-audit`, `bandit`, `semgrep`, `gitleaks`, and `zap.sh`/`zaproxy` are not installed. Manual git-history regex scan found **zero** exposed secret patterns in tracked files.
- **Recommended Remediation:** Run `pip-audit`, `bandit`, `semgrep`, `gitleaks`, and an OWASP ZAP baseline scan against an isolated staging deployment in CI.

### CYB-15 — `from django.utils import timezone` Blocked
- **Severity:** **Informational** (functional bug)
- **Status:** Confirmed
- **Evidence:** Returns `Security error : Importing 'timezone' from 'django.utils' is not allowed.`
- **Recommended Remediation:** Add `'django.utils': frozenset({'timezone'})` to `ALLOWED_FROM_IMPORTS`.

### CYB-16 — Redundant / Unused Packages in `requirements.txt`
- **Severity:** **Informational**
- **Status:** Confirmed
- **Evidence:** Contains both `psycopg`/`psycopg-binary` (v3) and `psycopg2-binary` (v2), plus `python-dotenv` (config uses `python-decouple`).
- **Recommended Remediation:** Prune unused packages after verifying deployment compatibility.

---

## 4. Prioritized Remediation Plan

1. **Immediate (P0 — before any public deployment):**
   - **CYB-01:** Replace `ALLOWED_IMPORT_PREFIXES` with an explicit symbol allowlist (closing `mixins.sys`, `sql.query.sys`, and `RawSQL` simultaneously).
   - **CYB-06:** Fail closed to `SANDBOX_BACKEND=bwrap` whenever `DEBUG=False`.
   - **CYB-04:** Walk full AST in `inject_app_label()` and guard `ModelBase.__new__` in `worker.py`.
2. **High Priority (P1 — before multi-worker launch):**
   - **CYB-02:** Sum entire `session_dir` in `_check_db_size_limit()` and apply OS/volume quota on `SESSION_DB_DIR`.
   - **CYB-03:** Confirm `RawSQL` is blocked and tested.
   - **CYB-05:** Configure Redis for Django `CACHES` and upstream Nginx/Caddy rate/concurrency limits.
3. **Medium Priority (P2 — hardening pass):**
   - **CYB-07 & CYB-08:** Keep authorizer + row limit active during custom-model `get_tables_data()` serialization and truncate preview strings in `serializer.py`.
   - **CYB-09:** Add `seccomp-bpf` filter to Bubblewrap (or evaluate gVisor/Firecracker for hostile scale).
   - **CYB-10:** Externalize inline CSS/JS or introduce CSP nonces.
4. **Low / Operational (P3):**
   - **CYB-11:** Handle positive `returncode > 128` in `_describe_termination()`.
   - **CYB-12:** Move worker JSON response IPC to a dedicated pipe FD.
   - **CYB-13:** Configure trusted proxy IP handling in Nginx/WSGI.
   - **CYB-14:** Add CI jobs for `pip-audit`, `bandit`, `semgrep`, `gitleaks`, and OWASP ZAP staging baseline scan.
   - **CYB-15 & CYB-16:** Fix `from django.utils import timezone` and prune unused dependencies.

---

## 5. False Positives & Verified Controls
- **No exposed secrets in tracked files or git history** (`.env` is gitignored; manual regex scan returned zero hits).
- **Bubblewrap containment verified under live CYB-01 exploit:** Even with arbitrary OS commands executing via `sys.modules['subprocess']`, `.env`, `config/settings.py`, `/etc/passwd`, `/home`, sibling session databases, and network access remained completely unreachable, and environment variables contained only the 7 safe scrubbed keys.
- **CSRF, `415`/`413`, `escapeHtml()`, `X-Frame-Options: DENY`, `nosniff`, and fail-closed `SANDBOX_BACKEND=bwrap`** all passed earlier independent verification and remain intact.

## 6. Overall Security Readiness Assessment
**Not ready for unrestricted public multi-tenant launch until P0 (`CYB-01`, `CYB-04`, `CYB-06`) and P1 (`CYB-02`, `CYB-03`, `CYB-05`) are remediated and CI security scans (`pip-audit`, `bandit`, `semgrep`, `gitleaks`, ZAP staging scan) are completed.** Bubblewrap successfully contained the CYB-01 exploit from the host, which demonstrates strong defense in depth — fixing the Python allowlist and multi-worker infrastructure controls will bring ORM Workbench to a solid production posture for an interactive educational developer tool.

