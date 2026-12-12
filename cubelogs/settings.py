# STANDARD LIBRARY
import logging
import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

# THIRD PARTY
import environ

# DJANGO

# APPLICATION SPECIFIC


# ------------------------------------------------------------------------------
#       Project Paths
# ------------------------------------------------------------------------------
# Configures directories and filesystem path definitions used across
# the application settings.
# ------------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------------------
#       Environment Configuration
# ------------------------------------------------------------------------------
# Initializes and sets up environment variable parsing via django-environ
# to ensure secure configurations.
# ------------------------------------------------------------------------------
env = environ.Env(
    DEBUG=(bool, False),
    DJANGO_DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, []),
    DJANGO_ALLOWED_HOSTS=(list, []),
    CORS_ALLOW_ALL_ORIGINS=(bool, False),
    CORS_ALLOWED_ORIGINS=(list, []),
    CORS_ALLOW_CREDENTIALS=(bool, True),
    CSRF_TRUSTED_ORIGINS=(list, []),
    EMAIL_PORT=(int, 587),
    EMAIL_TIMEOUT=(int, 30),
    EMAIL_USE_TLS=(bool, True),
    EMAIL_USE_SSL=(bool, False),
    CELERY_TASK_ALWAYS_EAGER=(bool, False),
    DB_CONN_MAX_AGE=(int, 60),
    DB_CONN_HEALTH_CHECKS=(bool, True),
    DB_CONNECT_TIMEOUT=(int, 10),
    DB_STATEMENT_TIMEOUT_MS=(int, 0),
)

environ.Env.read_env(os.path.join(BASE_DIR, '.env'))

ENVIRONMENT = env('ENVIRONMENT', default='development').strip().lower()
is_dev = ENVIRONMENT == 'development'
is_testing = 'test' in sys.argv or 'pytest' in sys.modules

FRONTEND_URL = env('FRONTEND_URL', default='http://localhost:3000' if is_dev else 'https://cubelogs-dashboard.vercel.app')
SUPPORT_EMAIL = env('SUPPORT_EMAIL', default='support@cubelogs.com')
COMPANY_NAME = env('COMPANY_NAME', default='CubeLogs Inc.')
COMPANY_WEBSITE = env('COMPANY_WEBSITE', default='https://cubelogs.com')


# ------------------------------------------------------------------------------
#       Security Configuration
# ------------------------------------------------------------------------------
# Contains base security parameters including keys, debug modes, host
# limits, and CORS origin controls.
# ------------------------------------------------------------------------------
SECRET_KEY = env('DJANGO_SECRET_KEY', default='').strip() or env('SECRET_KEY')
DEBUG = env.bool('DJANGO_DEBUG') if 'DJANGO_DEBUG' in os.environ else env.bool('DEBUG', default=False)
_raw_hosts = env.list('DJANGO_ALLOWED_HOSTS') if 'DJANGO_ALLOWED_HOSTS' in os.environ else env.list('ALLOWED_HOSTS', default=[])
ALLOWED_HOSTS = [h.strip() for h in _raw_hosts if h.strip()]
CORS_ALLOW_ALL_ORIGINS = env.bool(
    "CORS_ALLOW_ALL_ORIGINS",
    default=False,
)

CORS_ALLOWED_ORIGINS = env.list(
    "CORS_ALLOWED_ORIGINS",
    default=[],
)

CSRF_TRUSTED_ORIGINS = env.list(
    "CSRF_TRUSTED_ORIGINS",
    default=[
        "http://localhost:3000",
        "http://localhost:3001",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:3001",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
        "http://192.168.220.36:3000",
        "http://192.168.220.36:3001",
        "http://192.168.220.39:3000",
        "http://192.168.220.39:3001",
        "http://192.168.220.44:3000",
        "http://192.168.220.44:3001",
        "https://cubelogs-dashboard.vercel.app",
        "https://cubelogs-website.vercel.app",
    ],
)

if is_dev:
    dev_origins = [
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ]
    for port in ("3000", "3001", "3002", "3003", "3004"):
        dev_origins.extend([
            f"http://localhost:{port}",
            f"http://127.0.0.1:{port}",
            f"http://192.168.220.36:{port}",
            f"http://192.168.220.42:{port}",
            f"http://192.168.220.44:{port}",
        ])

    import socket
    try:
        hostname = socket.gethostname()
        for ip in socket.gethostbyname_ex(hostname)[2]:
            if not ip.startswith("127."):
                for port in ("3000", "3001", "3002", "3003", "3004", "8000"):
                    dev_origins.append(f"http://{ip}:{port}")
    except Exception:
        pass

    for origin in dev_origins:
        if origin not in CORS_ALLOWED_ORIGINS:
            CORS_ALLOWED_ORIGINS.append(origin)
        if origin not in CSRF_TRUSTED_ORIGINS:
            CSRF_TRUSTED_ORIGINS.append(origin)

CORS_ALLOW_CREDENTIALS = env.bool('CORS_ALLOW_CREDENTIALS', default=True)
from corsheaders.defaults import default_headers

CORS_ALLOW_HEADERS = list(default_headers) + [
    'x-organization-id',
]


# ------------------------------------------------------------------------------
#       Razorpay Configuration
# ------------------------------------------------------------------------------
# Integration key settings for Razorpay payment gateway.
# ------------------------------------------------------------------------------
RAZORPAY_KEY_ID = env('RAZORPAY_KEY_ID', default=None)
RAZORPAY_KEY_SECRET = env('RAZORPAY_KEY_SECRET', default=None)
RAZORPAY_WEBHOOK_SECRET = env('RAZORPAY_WEBHOOK_SECRET', default=None)
ALLOW_MOCK_PAYMENTS = env.bool('ALLOW_MOCK_PAYMENTS', default=False)


# ------------------------------------------------------------------------------
#       Email Configuration
# ------------------------------------------------------------------------------
# Configures SMTP settings used by Django's email backend.
# Celery executes email sending asynchronously, but Django
# still uses these settings to connect to the SMTP server.
# ------------------------------------------------------------------------------
EMAIL_BACKEND = env('EMAIL_BACKEND', default='django.core.mail.backends.smtp.EmailBackend')
EMAIL_HOST = env('EMAIL_HOST', default='smtp.gmail.com')
EMAIL_PORT = env('EMAIL_PORT')
EMAIL_HOST_USER = env('EMAIL_HOST_USER', default='muhsalman.cubixmet@gmail.com')
EMAIL_HOST_PASSWORD = env('EMAIL_HOST_PASSWORD', default='')
EMAIL_USE_TLS = env('EMAIL_USE_TLS')
EMAIL_USE_SSL = env('EMAIL_USE_SSL')
EMAIL_TIMEOUT = env.int('EMAIL_TIMEOUT', default=30)
DEFAULT_FROM_EMAIL = env('DEFAULT_FROM_EMAIL', default='muhsalman.cubixmet@gmail.com')

# File Upload Configuration
DATA_UPLOAD_MAX_MEMORY_SIZE = env.int('DATA_UPLOAD_MAX_MEMORY_SIZE', default=2 * 1024 * 1024 * 1024)  # 2 GB
FILE_UPLOAD_MAX_MEMORY_SIZE = env.int('FILE_UPLOAD_MAX_MEMORY_SIZE', default=20 * 1024 * 1024)        # 20 MB (spools to disk)
MAX_ATTACHMENT_UPLOAD_SIZE = env.int('MAX_ATTACHMENT_UPLOAD_SIZE', default=2 * 1024 * 1024 * 1024)   # 2 GB


# ------------------------------------------------------------------------------
#       Installed Applications
# ------------------------------------------------------------------------------
# Lists core Django apps, third-party libraries, and internal applications
# integrated into this project.
# ------------------------------------------------------------------------------
INSTALLED_APPS = [
    'daphne',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'channels',
    'rest_framework',
    'rest_framework_simplejwt',
    'rest_framework_simplejwt.token_blacklist',
    'corsheaders',
    'django_celery_results',
    'core',
    'users',
    'attendance',
    'company',
    'projects',
    'subscribers',
    'payroll',
    'storage_billing',
]


# ------------------------------------------------------------------------------
#       Middleware
# ------------------------------------------------------------------------------
# Order-dependent components processing request and response cycles.
# ------------------------------------------------------------------------------
MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'core.middleware.APICSRFExemptMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'core.middleware.TenantContextMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'cubelogs.urls'
WSGI_APPLICATION = 'cubelogs.wsgi.application'
ASGI_APPLICATION = 'cubelogs.asgi.application'

USE_REDIS_IN_DEV = env.bool('USE_REDIS_IN_DEV', default=False)
REDIS_URL = env('REDIS_URL', default='').strip() or None
_use_redis = bool(REDIS_URL) and not is_testing and (not is_dev or USE_REDIS_IN_DEV)

if _use_redis:
    CHANNEL_LAYERS = {
        'default': {
            'BACKEND': 'channels_redis.core.RedisChannelLayer',
            'CONFIG': {
                'hosts': [REDIS_URL],
                'capacity': env.int('CHANNEL_LAYER_CAPACITY', default=1500),
                'expiry': env.int('CHANNEL_LAYER_EXPIRY', default=60),
            },
        },
    }
else:
    CHANNEL_LAYERS = {
        'default': {
            'BACKEND': 'channels.layers.InMemoryChannelLayer',
        },
    }

CACHE_URL = env('CACHE_URL', default='').strip() or REDIS_URL
if CACHE_URL and not is_testing and (not is_dev or USE_REDIS_IN_DEV):
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': CACHE_URL,
            'KEY_PREFIX': env('CACHE_KEY_PREFIX', default='cubelogs'),
            'TIMEOUT': env.int('CACHE_DEFAULT_TIMEOUT', default=300),
        },
    }
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'cubelogs-local-cache',
        },
    }


# ------------------------------------------------------------------------------
#       Templates
# ------------------------------------------------------------------------------
# Template engine configurations and processors.
# ------------------------------------------------------------------------------
TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]


# ------------------------------------------------------------------------------
#       Database Configuration
# ------------------------------------------------------------------------------
# Connection settings for relational database engines.
# ------------------------------------------------------------------------------
def _build_sqlite_config():
    """Return SQLite database configuration for local development and tests."""
    sqlite_override = env('SQLITE_DATABASE_PATH', default='').strip()
    db_path = sqlite_override or env('SQLITE_DB_NAME', default='db.sqlite3').strip() or 'db.sqlite3'
    if db_path != ':memory:' and not os.path.isabs(db_path):
        db_path = str(BASE_DIR / db_path)
    return {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': db_path,
        'CONN_MAX_AGE': 0,
        'ATOMIC_REQUESTS': False,
        'OPTIONS': {'timeout': 20},
    }


def _build_database_config():
    """Select SQLite when ENVIRONMENT=development, or PostgreSQL in production."""
    from django.core.exceptions import ImproperlyConfigured

    if is_testing and env.bool('USE_SQLITE_FOR_TESTS', default=False):
        return {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'test_db.sqlite3',
            'CONN_MAX_AGE': 0,
            'ATOMIC_REQUESTS': False,
            'OPTIONS': {'timeout': 20},
        }

    if is_dev:
        return _build_sqlite_config()

    # Production / non-development environments require PostgreSQL
    db_name = env('DB_NAME', default='').strip()
    database_url = env('DATABASE_URL', default='').strip()

    if db_name:
        config = {
            'ENGINE': env('DB_ENGINE', default='django.db.backends.postgresql').strip() or 'django.db.backends.postgresql',
            'NAME': db_name,
            'USER': env('DB_USER', default=''),
            'PASSWORD': env('DB_PASSWORD', default=''),
            'HOST': env('DB_HOST', default='localhost'),
            'PORT': env('DB_PORT', default='5432'),
        }
    elif database_url:
        config = env.db('DATABASE_URL')
    else:
        raise ImproperlyConfigured(
            "Production database is not configured. Set DB_NAME/DB_USER/DB_PASSWORD/DB_HOST (or DATABASE_URL) in .env."
        )

    engine = config.get('ENGINE', '')
    if not is_testing and engine == 'django.db.backends.sqlite3':
        raise ImproperlyConfigured(
            "Production environment detected (ENVIRONMENT != 'development'), but database is configured for SQLite. "
            "PostgreSQL (django.db.backends.postgresql) is required for production deployment."
        )

    config['CONN_MAX_AGE'] = env.int('DB_CONN_MAX_AGE', default=60)
    config['CONN_HEALTH_CHECKS'] = env.bool('DB_CONN_HEALTH_CHECKS', default=True)
    config['ATOMIC_REQUESTS'] = False

    if 'postgresql' in engine or 'postgis' in engine:
        pg_options = dict(config.get('OPTIONS', {}))
        pg_options.setdefault('connect_timeout', env.int('DB_CONNECT_TIMEOUT', default=10))
        db_sslmode = env('DB_SSLMODE', default='').strip()
        if db_sslmode:
            pg_options['sslmode'] = db_sslmode
        statement_timeout_ms = env.int('DB_STATEMENT_TIMEOUT_MS', default=0)
        if statement_timeout_ms > 0:
            pg_options['options'] = f'-c statement_timeout={statement_timeout_ms}'
        config['OPTIONS'] = pg_options

    return config


DATABASES = {
    'default': _build_database_config()
}

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# ------------------------------------------------------------------------------
#       Authentication
# ------------------------------------------------------------------------------
# Validation rules and model hooks for handling secure password limits and users.
# ------------------------------------------------------------------------------
AUTH_USER_MODEL = 'users.Employee'

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]


# ------------------------------------------------------------------------------
#       REST Framework
# ------------------------------------------------------------------------------
# Configures Django REST Framework globally (authentication/permissions).
REST_FRAMEWORK = {
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
        "rest_framework.renderers.BrowsableAPIRenderer",
    ],
    'DEFAULT_SCHEMA_CLASS': 'rest_framework.schemas.coreapi.AutoSchema',
    "DEFAULT_PAGINATION_CLASS": "core.pagination.StandardResultsSetPagination",
    "PAGE_SIZE": 50,
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.ScopedRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "100/day",
        "user": "1000/hour",
        "auth": "10/minute",
        "uploads": "20/minute",
        "webhooks": "60/minute",
        "burst": "60/minute",
        "public_write": "30/hour",
    },
}

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'None' if not is_dev else 'Lax'
SESSION_COOKIE_SECURE = not is_dev   # True in production (HTTPS only)
CSRF_COOKIE_HTTPONLY = False          # Must stay False — JS needs to read the CSRF token
CSRF_COOKIE_SAMESITE = 'None' if not is_dev else 'Lax'
CSRF_COOKIE_SECURE = not is_dev       # True in production (HTTPS only)


# ------------------------------------------------------------------------------
#       JWT Configuration
# ------------------------------------------------------------------------------
# Configures JSON Web Token lifetime scopes, refresh limits, and algorithms.
# ------------------------------------------------------------------------------
def _positive_int_env(name):
    raw = os.environ.get(name, '').strip()
    if raw.isdigit() and int(raw) > 0:
        return int(raw)
    return None


# ACCESS_TOKEN_LIFETIME is minutes (SimpleJWT's usual unit). JWT_ACCESS_MINUTES wins when set.
# REFRESH_TOKEN_LIFETIME is days. JWT_REFRESH_DAYS wins when set.
_jwt_access_minutes = _positive_int_env('JWT_ACCESS_MINUTES') or 0
_access_alias_minutes = _positive_int_env('ACCESS_TOKEN_LIFETIME')
_jwt_access_days = _positive_int_env('JWT_ACCESS_DAYS')
if _jwt_access_minutes > 0:
    _access_lifetime = timedelta(minutes=_jwt_access_minutes)
elif _access_alias_minutes:
    _access_lifetime = timedelta(minutes=_access_alias_minutes)
elif _jwt_access_days:
    _access_lifetime = timedelta(days=_jwt_access_days)
else:
    _access_lifetime = timedelta(days=7)

_refresh_days = _positive_int_env('JWT_REFRESH_DAYS') or _positive_int_env('REFRESH_TOKEN_LIFETIME') or 60
SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': _access_lifetime,
    'REFRESH_TOKEN_LIFETIME': timedelta(days=_refresh_days),
    'ROTATE_REFRESH_TOKENS': env.bool('ROTATE_REFRESH_TOKENS', default=False),
    'BLACKLIST_AFTER_ROTATION': env.bool('BLACKLIST_AFTER_ROTATION', default=False),
    'UPDATE_LAST_LOGIN': False,
    'ALGORITHM': 'HS256',
    'SIGNING_KEY': SECRET_KEY,
    'VERIFYING_KEY': None,
    'AUDIENCE': None,
    'ISSUER': None,
    'JWK_URL': None,
    'LEEWAY': 0,
    'AUTH_HEADER_TYPES': ('Bearer',),
    'AUTH_HEADER_NAME': 'HTTP_AUTHORIZATION',
    'USER_ID_FIELD': 'id',
    'USER_ID_CLAIM': 'user_id',
    'USER_AUTHENTICATION_RULE': 'rest_framework_simplejwt.authentication.default_user_authentication_rule',
    'AUTH_TOKEN_CLASSES': ('rest_framework_simplejwt.tokens.AccessToken',),
    'TOKEN_TYPE_CLAIM': 'token_type',
    'TOKEN_USER_CLASS': 'rest_framework_simplejwt.models.TokenUser',
    'JTI_CLAIM': 'jti',
}


# ------------------------------------------------------------------------------
#       Internationalization
# ------------------------------------------------------------------------------
# Configures language mappings, local timezone boundaries, and localization.
# ------------------------------------------------------------------------------
LANGUAGE_CODE = 'en-us'
TIME_ZONE = env('DJANGO_TIME_ZONE', default='').strip() or env('TIME_ZONE', default='Asia/Kolkata').strip()
USE_I18N = True
USE_I18N = True
USE_TZ = True


# ------------------------------------------------------------------------------
#       Static & Media Files
# ------------------------------------------------------------------------------
# Physical folder definitions and URLs for serving system assets and files.
# ------------------------------------------------------------------------------
STATIC_URL = env('STATIC_URL', default='static/')
STATIC_ROOT = Path(env('STATIC_ROOT', default='').strip() or BASE_DIR / 'staticfiles')
STATICFILES_DIRS = [BASE_DIR / 'static'] if (BASE_DIR / 'static').exists() else []

STORAGES = {
    'default': {
        'BACKEND': 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': (
            'whitenoise.storage.CompressedStaticFilesStorage'
            if not is_dev and not is_testing
            else 'django.contrib.staticfiles.storage.StaticFilesStorage'
        ),
    },
}

MEDIA_URL = env('MEDIA_URL', default='/media/')
MEDIA_ROOT = Path(env('MEDIA_ROOT', default='').strip() or BASE_DIR / 'media')
PRIVATE_MEDIA_ROOT = Path(env('PRIVATE_MEDIA_ROOT', default='').strip() or BASE_DIR / 'private_media')

if is_testing:
    _test_media_dir = Path(tempfile.mkdtemp(prefix='cubelogs_test_media_'))
    MEDIA_ROOT = _test_media_dir / 'media'
    PRIVATE_MEDIA_ROOT = _test_media_dir / 'private_media'


# ------------------------------------------------------------------------------
#       Celery Configuration
# ------------------------------------------------------------------------------
# Background broker targets, beat recurrence schedules, and queues.
# ------------------------------------------------------------------------------
_use_dev_celery = is_testing or (is_dev and not USE_REDIS_IN_DEV)
if _use_dev_celery:
    os.environ['CELERY_BROKER_URL'] = 'memory://'
    os.environ['CELERY_RESULT_BACKEND'] = 'django-db'

CELERY_BROKER_URL = 'memory://' if _use_dev_celery else env('CELERY_BROKER_URL', default=REDIS_URL or 'redis://127.0.0.1:6379/0')
CELERY_RESULT_BACKEND = 'django-db' if _use_dev_celery else env('CELERY_RESULT_BACKEND', default='redis://127.0.0.1:6379/1')
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_ALWAYS_EAGER = (
    True
    if is_testing
    else (env.bool('CELERY_TASK_ALWAYS_EAGER_DEV', default=True) if is_dev and not USE_REDIS_IN_DEV else env.bool('CELERY_TASK_ALWAYS_EAGER', default=False))
)
CELERY_TASK_STORE_EAGER_RESULT = True if is_testing else env.bool('CELERY_TASK_STORE_EAGER_RESULT', default=True)
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_BROKER_POOL_LIMIT = env.int('CELERY_BROKER_POOL_LIMIT', default=10)
CELERY_TASK_ACKS_LATE = env.bool('CELERY_TASK_ACKS_LATE', default=True)
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = env.int('CELERY_WORKER_PREFETCH_MULTIPLIER', default=1)
CELERY_RESULT_EXPIRES = env.int('CELERY_RESULT_EXPIRES', default=86400)
CELERY_TASK_SOFT_TIME_LIMIT = env.int('CELERY_TASK_SOFT_TIME_LIMIT', default=300)
CELERY_TASK_TIME_LIMIT = env.int('CELERY_TASK_TIME_LIMIT', default=360)

ALLOW_MOCK_PAYMENTS = env('ALLOW_MOCK_PAYMENTS', cast=bool, default=False)
TEST_MODE = False

# ------------------------------------------------------------------------------
#       Storage Billing Metering Settings
# ------------------------------------------------------------------------------
STORAGE_METERING_START_DATE = env('STORAGE_METERING_START_DATE', default='2026-09-09')
STORAGE_BILLING_FIRST_USAGE_MONTH = env('STORAGE_BILLING_FIRST_USAGE_MONTH', default='2026-10-01')
STORAGE_FIRST_BILLABLE_USAGE_MONTH = STORAGE_BILLING_FIRST_USAGE_MONTH

if TEST_MODE:
    CELERY_BEAT_SCHEDULE = {
        'sweep-workspace-subscriptions-every-15-seconds': {
            'task': 'company.tasks.sweep_workspace_subscriptions',
            'schedule': timedelta(seconds=15),
        },
    }
else:
    from celery.schedules import crontab
    CELERY_BEAT_SCHEDULE = {
        'sweep-workspace-subscriptions-daily': {
            'task': 'company.tasks.sweep_workspace_subscriptions',
            'schedule': crontab(hour='0,12', minute=15),
        },
        'reconcile-pending-wallet-transactions': {
            'task': 'company.tasks.reconcile_pending_wallet_transactions',
            'schedule': crontab(hour='*/6', minute=30),
        },
        'audit-workspace-storage-daily': {
            'task': 'storage_billing.tasks.audit_workspace_storage',
            'schedule': crontab(hour='0,12', minute=5),
        },
    }


# ------------------------------------------------------------------------------
#       Logging
# ------------------------------------------------------------------------------
# Stream targets and filters for system debug and warning warnings logs.
# ------------------------------------------------------------------------------
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'WARNING',
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': 'INFO' if is_dev else 'WARNING',
            'propagate': False,
        },
    },
}


# ------------------------------------------------------------------------------
#       Production Security
# ------------------------------------------------------------------------------
# Enhanced HTTP headers, cookies, and redirect configs enforced in production.
# ------------------------------------------------------------------------------
if not is_dev:
    import re
    from django.core.exceptions import ImproperlyConfigured

    if DEBUG and not is_testing:
        raise ImproperlyConfigured("DEBUG must be False when ENVIRONMENT is not 'development'.")
    if (
        not is_testing
        and (
            SECRET_KEY.startswith('cubelogs-development-secret-key')
            or SECRET_KEY.startswith('change-me')
            or SECRET_KEY.startswith('change-this')
            or SECRET_KEY.startswith('django-insecure')
        )
    ):
        raise ImproperlyConfigured("A secure production SECRET_KEY must be set when ENVIRONMENT is not 'development'.")
    if CORS_ALLOW_ALL_ORIGINS and CORS_ALLOW_CREDENTIALS:
        raise ImproperlyConfigured("CORS_ALLOW_ALL_ORIGINS cannot be True when CORS_ALLOW_CREDENTIALS is True in production.")
    if not REDIS_URL and not is_testing:
        logging.getLogger(__name__).warning(
            "REDIS_URL is not configured in production; falling back to in-memory cache and channel layers (not safe for multi-worker scaling)."
        )

    CSRF_TRUSTED_ORIGINS = [origin for origin in CSRF_TRUSTED_ORIGINS if not re.search(r'localhost|127\.0\.0\.1|192\.168\.', origin)]

    SECURE_HSTS_SECONDS = 31536000  # 1 year
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_SSL_REDIRECT = env.bool('SECURE_SSL_REDIRECT', default=True)
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_BROWSER_XSS_FILTER = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    X_FRAME_OPTIONS = 'DENY'
    SECURE_REFERRER_POLICY = 'same-origin'

