from pathlib import Path

import dj_database_url
from decouple import Csv, config

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent

# ---------------------------------------------------------------------------
# Core Settings
# ---------------------------------------------------------------------------
DEBUG = config("DEBUG", default=True, cast=bool)

if DEBUG:
    SECRET_KEY = config("SECRET_KEY", default="django-insecure-local-dev-only")
else:
    SECRET_KEY = config("SECRET_KEY")

ALLOWED_HOSTS = config("ALLOWED_HOSTS", default="127.0.0.1,localhost", cast=Csv())
CSRF_TRUSTED_ORIGINS = config("CSRF_TRUSTED_ORIGINS", default="", cast=Csv())

# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sitemaps",
]

LOCAL_APPS = [
    "applications.documentation",
    "applications.compiler.apps.CompilerConfig",
    "applications.contact.apps.ContactConfig",
]

INSTALLED_APPS = DJANGO_APPS + LOCAL_APPS

# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "config.middleware.SecurityHeadersMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

# ---------------------------------------------------------------------------
# URLs, Templates, WSGI & ASGI
# ---------------------------------------------------------------------------
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "config.context_processors.site_settings",
            ],
        },
    },
]

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
DATABASES = {
    "default": dj_database_url.config(
        default=config("DATABASE_URL", default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}"),
        conn_max_age=config("DB_CONN_MAX_AGE", default=600, cast=int),
    )
}

SESSION_DB_DIR = Path(
    config("SESSION_DB_DIR", default=str(BASE_DIR / "session_database"))
)

DATABASE_ROUTERS = [
    "applications.compiler.services.session_db.SessionDatabaseRouter",
]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# Authentication & Password Validation
# ---------------------------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ---------------------------------------------------------------------------
# Internationalization
# ---------------------------------------------------------------------------
LANGUAGE_CODE = config("LANGUAGE_CODE", default="en-us")
TIME_ZONE = config("TIME_ZONE", default="UTC")
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# Static Files
# ---------------------------------------------------------------------------
STATIC_URL = config("STATIC_URL", default="/static/")
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

# ---------------------------------------------------------------------------
# Email & Contact Form
# ---------------------------------------------------------------------------
EMAIL_BACKEND = config(
    "EMAIL_BACKEND",
    default="django.core.mail.backends.console.EmailBackend",
)
EMAIL_HOST = config("EMAIL_HOST", default="smtp.gmail.com")
EMAIL_PORT = config("EMAIL_PORT", default=587, cast=int)
EMAIL_USE_TLS = config("EMAIL_USE_TLS", default=True, cast=bool)
EMAIL_HOST_USER = config("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = config("EMAIL_HOST_PASSWORD", default="")
EMAIL_TIMEOUT = config("EMAIL_TIMEOUT", default=10, cast=int)
DEFAULT_FROM_EMAIL = config("DEFAULT_FROM_EMAIL", default="contact.ormworkbench@gmail.com")
CONTACT_EMAIL = config("CONTACT_EMAIL", default="contact.ormworkbench@gmail.com")

CONTACT_RATE_LIMIT_MAX = config("CONTACT_RATE_LIMIT_MAX", default=5, cast=int)
CONTACT_RATE_LIMIT_WINDOW_SECONDS = config(
    "CONTACT_RATE_LIMIT_WINDOW_SECONDS",
    default=3600,
    cast=int,
)

# ---------------------------------------------------------------------------
# Compiler Sandbox Resource Limits & Rate Limiting
# ---------------------------------------------------------------------------
SANDBOX_BACKEND = config("SANDBOX_BACKEND", default="auto")  # auto | bwrap | subprocess
SANDBOX_TIMEOUT_SECONDS = config("SANDBOX_TIMEOUT_SECONDS", default=5.0, cast=float)
SANDBOX_CPU_LIMIT_SECONDS = config("SANDBOX_CPU_LIMIT_SECONDS", default=4, cast=int)
SANDBOX_MEMORY_LIMIT_BYTES = config(
    "SANDBOX_MEMORY_LIMIT_BYTES",
    default=256 * 1024 * 1024,
    cast=int,
)
SANDBOX_FSIZE_LIMIT_BYTES = config(
    "SANDBOX_FSIZE_LIMIT_BYTES",
    default=20 * 1024 * 1024,
    cast=int,
)
SANDBOX_NOFILE_LIMIT = config("SANDBOX_NOFILE_LIMIT", default=64, cast=int)
SANDBOX_MAX_OUTPUT_BYTES = config("SANDBOX_MAX_OUTPUT_BYTES", default=100_000, cast=int)
SANDBOX_MAX_RESULT_ROWS = config("SANDBOX_MAX_RESULT_ROWS", default=200, cast=int)
SANDBOX_MAX_DB_SIZE_BYTES = config(
    "SANDBOX_MAX_DB_SIZE_BYTES",
    default=10 * 1024 * 1024,
    cast=int,
)
SANDBOX_TMPFS_SIZE_BYTES = config(
    "SANDBOX_TMPFS_SIZE_BYTES",
    default=16 * 1024 * 1024,
    cast=int,
)
SANDBOX_MAX_CONCURRENT_EXECUTIONS = config(
    "SANDBOX_MAX_CONCURRENT_EXECUTIONS",
    default=4,
    cast=int,
)
SESSION_CLEANUP_GRACE_SECONDS = config(
    "SESSION_CLEANUP_GRACE_SECONDS",
    default=60,
    cast=int,
)
COMPILER_RATE_LIMIT_MAX = config("COMPILER_RATE_LIMIT_MAX", default=60, cast=int)
COMPILER_RATE_LIMIT_WINDOW_SECONDS = config(
    "COMPILER_RATE_LIMIT_WINDOW_SECONDS",
    default=60,
    cast=int,
)

# ---------------------------------------------------------------------------
# Future Google AdSense (disabled by default)
# ---------------------------------------------------------------------------
ADSENSE_ENABLED = config("ADSENSE_ENABLED", default=False, cast=bool)
ADSENSE_PUBLISHER_ID = config("ADSENSE_PUBLISHER_ID", default="").strip()
ADSENSE_SLOT_HOMEPAGE = config("ADSENSE_SLOT_HOMEPAGE", default="").strip()
ADSENSE_SLOT_DOCUMENTATION = config("ADSENSE_SLOT_DOCUMENTATION", default="").strip()
ADSENSE_SLOT_ARTICLE = config("ADSENSE_SLOT_ARTICLE", default="").strip()
ADSENSE_SLOT_SIDEBAR = config("ADSENSE_SLOT_SIDEBAR", default="").strip()

# ---------------------------------------------------------------------------
# Security & Request Limits
# ---------------------------------------------------------------------------
DATA_UPLOAD_MAX_MEMORY_SIZE = config("DATA_UPLOAD_MAX_MEMORY_SIZE", default=262_144, cast=int)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
# Keep CSRF_COOKIE_HTTPONLY False so existing console JS can read csrftoken cookie
CSRF_COOKIE_HTTPONLY = False
CSRF_COOKIE_SAMESITE = "Lax"
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

if not DEBUG:
    SESSION_COOKIE_SECURE = config("SESSION_COOKIE_SECURE", default=True, cast=bool)
    CSRF_COOKIE_SECURE = config("CSRF_COOKIE_SECURE", default=True, cast=bool)
    SECURE_SSL_REDIRECT = config("SECURE_SSL_REDIRECT", default=True, cast=bool)
    SECURE_HSTS_SECONDS = config("SECURE_HSTS_SECONDS", default=31536000, cast=int)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = config(
        "SECURE_HSTS_INCLUDE_SUBDOMAINS", default=True, cast=bool
    )
    SECURE_HSTS_PRELOAD = config("SECURE_HSTS_PRELOAD", default=True, cast=bool)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "standard": {
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "standard",
        },
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": config("DJANGO_LOG_LEVEL", default="WARNING"),
            "propagate": False,
        },
        "applications": {
            "handlers": ["console"],
            "level": config("APP_LOG_LEVEL", default="INFO"),
            "propagate": False,
        },
        "config": {
            "handlers": ["console"],
            "level": config("APP_LOG_LEVEL", default="INFO"),
            "propagate": False,
        },
    },
}
