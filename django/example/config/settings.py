"""데모(booking-settlement) 설정. 개발·시험 전용이며 운영에 쓰지 않는다."""

import os
import secrets

import django

# 커밋된 비밀값을 두지 않는다. 환경변수가 없으면 프로세스마다 새로 만든다.
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or secrets.token_urlsafe(48)
DEBUG = False
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "testserver"]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "sandcorp_kit.core",
    "sandcorp_kit.audit",
    "sandcorp_kit.perm",
    "sandcorp_kit.auth",
    "sandcorp_kit.mcp",
    "sandcorp_kit.notify",
    "sandcorp_kit.jobs",
    "sandcorp_kit.sheets",
    "sandcorp_kit.ai",
    "sandcorp_kit.usage",
    "sandcorp_kit.storage",
    "sandcorp_kit.payments",
    "sandcorp_kit.commerce",
    "sandcorp_kit.documents",
    "sandcorp_kit.privacy",
    "sandcorp_kit.inquiry",
    "sandcorp_kit.mailbox",
    "sandcorp_kit.slack",
    "booking",
    "public",
]


MIDDLEWARE = [
    "sandcorp_kit.auth.middleware.CredentialBoundary",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "public.middleware.PublicDemoMiddleware",
    "sandcorp_kit.audit.middleware.AuditMiddleware",
    "sandcorp_kit.auth.resource.BearerMiddleware",
    "sandcorp_kit.core.middleware.TenantMiddleware",
    "sandcorp_kit.perm.effective.ScopeMiddleware",
    # 경로 표(`USAGE["HTTP"]["ROUTES"]`)의 요청 수 한도 — 테넌트·인증 미들웨어 뒤.
    "sandcorp_kit.usage.middleware.UsageGuardMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
    }
]
WSGI_APPLICATION = "config.wsgi.application"


def _database() -> dict[str, object]:
    engine = os.environ.get("DB_ENGINE", "sqlite")
    if engine == "sqlite":
        # 데모 서버(`runserver`)는 `DB_NAME=<파일>` 로 파일 DB 를 쓴다. 단위 시험은 메모리.
        # 트랜잭션을 IMMEDIATE 로 연다. DEFERRED 면 「읽은 뒤 쓰기」(감사 사슬 머리 등)가
        # 동시 요청에서 쓰기 잠금으로 올릴 때 SQLITE_BUSY 를 기다림 없이 받아 500 이 난다.
        # 시작부터 쓰기 잠금을 잡으면 다른 요청은 `timeout` 초까지 기다린다(Django 5.1+).
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": os.environ.get("DB_NAME", ":memory:"),
            "OPTIONS": {"transaction_mode": "IMMEDIATE", "timeout": 20},
        }
    backend = {"postgres": "postgresql", "mysql": "mysql"}[engine]
    return {
        "ENGINE": f"django.db.backends.{backend}",
        "NAME": os.environ.get("DB_NAME", "sandcorp_kit"),
        "USER": os.environ.get("DB_USER", ""),
        "PASSWORD": os.environ.get("DB_PASSWORD", ""),
        "HOST": os.environ.get("DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("DB_PORT", ""),
    }


DATABASES = {"default": _database()}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "Asia/Seoul"
LANGUAGE_CODE = "ko-kr"

# 공개 데모 모드 — 환경 변수를 옮기는 것은 프로젝트 settings 다(키트는 환경 변수를 읽지 않는다).
# 공개 데모(K33): `DEMO_PUBLIC=1` 이면 체험 계정·IP 한도·방문자 임시 테넌트·끈 입구가 켜지고
# `DEMO_MODE` 도 함께 켜진다(fake 만).
DEMO_PUBLIC = os.environ.get("DEMO_PUBLIC") == "1"
DEMO_MODE = DEMO_PUBLIC or os.environ.get("DEMO_MODE") == "1"
# 검토 환경: `kit_mailbox fake-server` 가 뜬 주소(예 http://127.0.0.1:8811)를 주면 메일함 공급자
# 주소를 거기로 돌린다(공개 데모는 제외 — fake 아닌 바인딩을 거부한다).
MAILBOX_FAKE_SERVER = "" if DEMO_MODE else os.environ.get("KIT_MAILBOX_FAKE_SERVER", "").rstrip("/")
CLAUDE_CLIENT = "https://claude.ai/oauth/mcp-oauth-client-metadata"
STORAGE_ROOT = os.environ.get("KIT_STORAGE_ROOT", "")
# 파기 원장 폴더 — 백업 경로·운영 DB 와 따로 둔다. 없으면 암묵 fake(데모·시험).
PURGE_LEDGER_ROOT = os.environ.get("KIT_PURGE_LEDGER_ROOT", "")

# 데모는 학원 여럿을 한 서버에 둔다. `TENANT_DOMAIN` 은 예약 도메인(.test)만 쓴다.
SANDCORP_KIT = {
    "TENANCY": os.environ.get("KIT_TENANCY", "multi"),
    "TENANT_DOMAIN": "academy.test",
    # 감사 행마다 앞 행 해시를 잇는다(spec/modules/audit.md 「해시 사슬」).
    "AUDIT": {
        "HASH_CHAIN": True,
        # 프록시(Next·Caddy) 뒤에서 방문자 IP 를 읽는다 — 신뢰할 프록시 CIDR(쉼표).
        **(
            {"TRUSTED_PROXIES": os.environ["KIT_TRUSTED_PROXIES"].split(",")}
            if os.environ.get("KIT_TRUSTED_PROXIES")
            else {}
        ),
    },
    # 서명 링크의 바깥 주소 — documents Router 를 붙인 곳(placeholder, 실제 주소는 배포가 정한다).
    "DOCUMENTS": {"SIGN_BASE_URL": "https://demo.example.com/kit/documents"},
    # 개인정보 접속기록(spec/modules/privacy.md) — 보관 1년, 내보내기엔 사유를 받는다.
    # 백업 보관 기간은 키 폐기(`kit_privacy destroy`)의 대기 기간. 키는 환경 변수
    # `KIT_ENCRYPTION_KEYS`·`KIT_BLIND_INDEX_KEY` — 없으면 데모·시험에서만 개발 키.
    "PRIVACY": {"ACCESS_LOG_RETENTION": "1y", "REQUIRE_REASON": True, "BACKUP_RETENTION": "6m"},
    # 문의함 종류 — 옛 앱의 분류를 `booking.legacy_inquiries.KINDS` 가 옮긴다.
    # 접수 알림·답장 템플릿은 `booking.notify` 가 테넌트마다 깐다. 수신 주소는 자리 값이다.
    "INQUIRY": {
        "KINDS": ["general", "enrollment", "payment", "schedule"],
        "REPLY_TEMPLATE": "inquiry.kit_reply",
        "NOTIFY": {
            "TEMPLATE": "inquiry.kit_received",
            "TO": ["desk@example.com"],
            "ADMIN_URL": "https://demo.example.com/inquiries?open={id}",
        },
    },
    # 메일함 연결(spec/modules/mailbox.md). 클라이언트 키는 계정 `OPTIONS`, 데모는 fake 공급자.
    "MAILBOX": {
        "REDIRECT_URI": "https://demo.example.com/kit/mailbox/oauth/callback/",
        "RETURN_URL": "https://demo.example.com/settings/mailbox",
        "STATE_TTL": "10m",
        **(
            {
                "ENDPOINTS": {
                    name: f"{MAILBOX_FAKE_SERVER}/{name}"
                    for name in (
                        "google_authorize",
                        "google_oauth",
                        "gmail",
                        "ms_login",
                        "graph",
                    )
                }
            }
            if MAILBOX_FAKE_SERVER
            else {}
        ),
    },
    **({"OUTBOUND": {"ALLOW": [MAILBOX_FAKE_SERVER]}} if MAILBOX_FAKE_SERVER else {}),
    # Slack 연결·카드(spec/modules/slack.md). 서명 키는 문서 예시 값 — 실제 키는 배포가 정한다.
    "SLACK": {
        "SIGNING_SECRET": os.environ.get(
            "KIT_SLACK_SIGNING_SECRET", "8f742231b10e8888abcd99yyyzzz85a5"
        ),
        # Slack 앱에 등록하는 콜백 주소 — 데모 도메인은 자리 값이다.
        "REDIRECT_URI": "https://demo.example.com/kit/slack/oauth/callback/",
        "RETURN_URL": "/settings/slack",
    },
    "EMAIL_BACKEND": "django.core.mail.backends.console.EmailBackend",
    # 관리자 로그인(spec/modules/auth.md). 재설정 메일은 콘솔로 나간다.
    "AUTH": {
        "MODES": ["session", "authorization_server", "resource_server"],
        "RESET_URL": "https://admin.academy.test/password/reset",
        "TOTP_ISSUER": "booking-settlement",
        "KEY_ENCRYPTION_KEY": os.environ.get("KIT_KEY_ENCRYPTION_KEY") or secrets.token_urlsafe(32),
        # 소셜 로그인. 시험은 가짜 제공자(`sandcorp_kit.auth.testing.FakeProviders`)로 돈다.
        # 공개 데모는 소셜 로그인을 끈다(공용 체험 계정만).
        "PROVIDERS": (
            {}
            if DEMO_PUBLIC
            else {
                name: {
                    "client_id": os.environ.get(f"KIT_{name.upper()}_CLIENT_ID", f"demo-{name}"),
                    "client_secret": os.environ.get(f"KIT_{name.upper()}_CLIENT_SECRET", "demo"),
                }
                for name in ("google", "kakao", "naver")
            }
        ),
        # 인가 서버(spec/modules/auth.md 「인가 서버」): 학원 앱·MCP 커넥터가 토큰을 받는다.
        "ISSUER": "https://api.academy.test",
        "RESOURCES": ["https://api.academy.test/api", "https://api.academy.test/mcp"],
        "SCOPES": [
            "booking.read",
            "booking.update",
            "inquiry.read",
            "inquiry.reply",
            "payments.refund",
        ],
        "LOGIN_URL": "/kit/auth/login/",
        # claude.ai 처럼 메타데이터 문서 주소를 client_id 로 쓰는 공개 클라이언트.
        "CIMD": True,
        "CIMD_SCOPES": ["booking.read", "booking.update", "inquiry.read", "inquiry.reply"],
        # 공개 데모는 claude.ai 의 고정 클라이언트만 받는다(그 밖의 주소는 조회하지 않는다).
        **({"CIMD_ALLOW": [CLAUDE_CLIENT]} if DEMO_PUBLIC else {}),
        # 자원 서버: 학원 본사 IdP(가상)의 토큰으로 예약 API 를 부른다. 시험은 가짜 IdP.
        "TRUSTED_ISSUERS": [
            {
                "iss": "https://idp.academy.test",
                "jwks_uri": "https://idp.academy.test/.well-known/jwks.json",
                "audience": "https://api.academy.test/api",
                "tenant_claim": "academy",
            }
        ],
        # Bearer 401 의 사유를 로그로 남긴다(응답은 그대로).
        "ON_BEARER_REJECTED": "booking.federated.log_rejection",
    },
    # MCP 서버(spec/modules/mcp.md). claude.ai 커넥터가 K10 토큰으로 부른다.
    "MCP": {
        "RESOURCE": "https://api.academy.test/mcp",
        "ALLOWED_ORIGINS": ["https://claude.ai"],
        "SERVER_NAME": "booking-settlement",
        "SERVER_VERSION": "0.1.0",
    },
    # 알림(spec/modules/notify.md). 메일은 Django 메일 설정(아래 콘솔)으로 나간다.
    # 데모 AI 는 fake 제공자(spec/modules/ai.md 「데모」). 실 LLM 은 L04.
    "AI": {
        "ROUTES": {
            "summary.daily": ["fake:demo-small", "fake:demo-backup"],
            "reply.inquiry": ["fake:demo-small", "fake:demo-backup"],
            "reply.kit_inquiry": ["fake:demo-small", "fake:demo-backup"],
            "classify.booking": ["fake:demo-small"],
            "remind.unpaid": ["fake:demo-small", "fake:demo-backup"],
            "contact.absent": ["fake:demo-small", "fake:demo-backup"],
            "search.booking": ["fake:demo-small"],
        },
        # 자동화 화면의 사람 읽는 이름(spec/modules/ai.md 「표시 이름」).
        "LABELS": {
            "booking.created": "새 예약이 들어오면",
            "booking.unpaid": "미납 하루가 지나면",
            "booking.absent": "결석 처리 시",
            "booking.daily": "매일 아침",
            "classify.booking": "예약 분류",
            "remind.unpaid": "미납 안내 문안",
            "contact.absent": "결석 연락 문안",
            "summary.daily": "일일 요약",
            "reply.inquiry": "문의 답장",
            "reply.kit_inquiry": "문의함 답장 초안",
            "kit_inquiry.reply": "문의함 답장 보내기",
            "search.booking": "예약 검색 조건",
            "booking.classify": "예약에 분류 붙이기",
            "booking.remind_unpaid": "보호자에게 미납 안내 발송",
            "booking.contact_absent": "보호자에게 결석 연락 발송",
            "booking.daily_summary": "대시보드에 요약 싣기",
            "booking.read": "예약 보기",
            "booking.update": "예약 고치기",
            "inquiry.read": "문의 보기",
            "inquiry.reply": "문의 답장 보내기",
            "payments.refund": "결제 환불 요청(직원 승인 필요)",
        },
    },
    # 사용량·한도(spec/modules/usage.md). 규칙 선언은 앱의 `usage.py`(`booking/usage.py`).
    "USAGE": {
        "TZ": "Asia/Seoul",
        # 응답의 원화 칸(`*_krw`) 표시용 환율 하나 — 저장·한도·집계는 USD(실시간 환율 조회는 없다).
        "DISPLAY_KRW_PER_USD": 1400,
        # USD / 100만 토큰. 표에 없는 모델은 비용을 모른다(`unpriced_requests`).
        "PRICES": {
            "fake:demo-small": {"input": 3, "output": 15, "cached": 0.3},
            "fake:demo-backup": {"input": 1, "output": 5},
        },
        # AI 월 예산(규칙 `ai.monthly.cost`, 기본 USD 36)은 데모에서 USD 1 로 낮춘다 — 마이크로달러.
        "RULES": [{"key": "ai.monthly.cost", "limit": 1_000_000}],
        # 채팅 앞문 — 방문자·IP 키는 `key:<이름>` 범위 규칙(`booking/usage.py`)이 읽는다. IP 는 감사
        # 신뢰 프록시 규칙(`AUDIT["TRUSTED_PROXIES"]`)으로만 얻는다(날 `X-Forwarded-For` 무시).
        "HTTP": {
            "ROUTES": [
                {
                    "prefix": "/api/chat",
                    "call_type": "chat.edge",
                    "keys": {"visitor": "header:X-Visitor-Id", "ip": "ip"},
                }
            ]
        },
    },
    # 바깥 구현 자리(M0.1). 공개 데모는 `DEMO_MODE=1` — 모든 알림 채널이 fake 이고 fake 아닌
    # 바인딩은 기동·해석에서 거부된다. 개발 중 fake 를 쓰려면 `KIT_ALLOW_FAKE=1`.
    "DEMO_MODE": DEMO_MODE,
    **(
        {
            # 공개 데모(K33): 요청은 서명한 방문자 쿠키의 임시 테넌트로만 해석한다.
            "TENANT_RESOLVERS": [
                "sandcorp_kit.core.tenancy.from_token_claim",
                "public.resolver.from_visitor",
            ],
            "DEMO_PUBLIC": {"PASSWORD": os.environ.get("DEMO_PASSWORD", "demo-pass-1234")},
        }
        if DEMO_PUBLIC
        else {}
    ),
    "ALLOW_FAKE": os.environ.get("KIT_ALLOW_FAKE") == "1",
    "SLOTS": {
        "notify.channel": (
            dict.fromkeys(("email", "sms", "lms", "alimtalk"), "fake")
            if DEMO_MODE
            else {"email": "smtp"}
        ),
        # 판매 채널(M15): 공개 데모는 fake 채널 하나만 묶는다(실제 채널 어댑터는 없다).
        **({"commerce.channel": {"market": "fake"}} if DEMO_MODE else {}),
        # 파일 저장소(M11): `KIT_STORAGE_ROOT` 가 있으면 그 폴더(local), 없으면 암묵 fake.
        **({"storage.backend": "local"} if STORAGE_ROOT and not DEMO_MODE else {}),
        **({"privacy.ledger": "local"} if PURGE_LEDGER_ROOT and not DEMO_MODE else {}),
        **({"mailbox.provider": "http"} if MAILBOX_FAKE_SERVER else {}),
    },
    # 공개 데모(DEMO_MODE)는 저장소·원장 폴더 환경 변수가 와도 local 계정을 만들지 않는다 —
    # `kit_check --demo` 가 fake 아닌 어댑터를 거부한다(SLOTS 와 같은 조건).
    "ADAPTERS": {
        **(
            {
                "storage.backend": {
                    "local": {"default": {"ID": "local-demo", "OPTIONS": {"ROOT": STORAGE_ROOT}}}
                }
            }
            if STORAGE_ROOT and not DEMO_MODE
            else {}
        ),
        **(
            {
                "privacy.ledger": {
                    "local": {
                        "default": {"ID": "ledger-demo", "OPTIONS": {"ROOT": PURGE_LEDGER_ROOT}}
                    }
                }
            }
            if PURGE_LEDGER_ROOT and not DEMO_MODE
            else {}
        ),
        # 검토 환경의 메일함 공급자 — 클라이언트 키는 가짜 값(가짜 서버만 받는다).
        **(
            {
                "mailbox.provider": {
                    "http": {
                        "default": {
                            "ID": "mailbox-review",
                            "OPTIONS": {
                                "MICROSOFT_CLIENT_ID": "00000000-0000-0000-0000-000000000001",
                                "MICROSOFT_CLIENT_SECRET": "review-client-secret",
                                "GOOGLE_CLIENT_ID": "000000000001-review.apps.example",
                                "GOOGLE_CLIENT_SECRET": "review-google-secret",
                            },
                        }
                    }
                }
            }
            if MAILBOX_FAKE_SERVER
            else {}
        ),
    },
    # 학원 역할(spec/modules/perm.md 「데모」). owner 는 `*`.
    "PERM": {
        # 초대 받기 직전의 앱 거절 — 한 사람은 학원 하나(spec/modules/perm.md 「초대 링크」).
        "INVITE_CHECK": "booking.invites.one_academy_only",
        "ROLES": {
            "admin": {
                "name": "원장",
                "scopes": [
                    "role.*",
                    "member.manage",
                    "audit.read",
                    "booking.*",
                    "student.*",
                    "course.*",
                    "sheets.import",
                    "ai.read",
                    "ai.approve",
                    "ai.manage",
                    "usage.read",
                    "usage.manage",
                    "usage.metrics",
                    "inquiry.*",
                    "mailbox.*",
                    "payments.*",
                    "commerce.*",
                    "documents.*",
                    "privacy.reveal",
                    "privacy.read",
                ],
            },
            "staff": {
                "name": "강사",
                "scopes": [
                    "booking.read",
                    "booking.update",
                    "audit.read",
                    "payments.pay",
                    "payments.read",
                    "commerce.order",
                    "documents.issue",
                    "documents.read",
                ],
            },
            "viewer": {"name": "열람자", "scopes": ["booking.read"]},
            # 수강생 정보를 고치고 연락처는 마스킹으로만 본다 — `privacy.reveal`(원문)은 없다.
            "registrar": {
                "name": "교무",
                "scopes": ["booking.read", "student.update", "student.read_contact"],
            },
            # 문의함 — 목록·처리·답장. 본문 원문은 사유를 적어 연다(AI 초안은 다른 직원이 승인).
            "inquiry_desk": {
                "name": "문의 담당",
                "scopes": [
                    "inquiry.read",
                    "inquiry.read_contact",
                    "inquiry.handle",
                    "privacy.reveal",
                    "ai.approve",
                ],
            },
            # 문의 답장 — AI 초안을 올리고 다른 상담 직원의 초안을 승인한다(spec/modules/ai.md).
            "counselor": {
                "name": "상담",
                "scopes": ["booking.read", "inquiry.read", "inquiry.reply", "ai.approve"],
            },
        },
    },
}

# 화면 캡처용 멈춘 시각(e2e `serve-django.sh`). 없으면 시스템 시각.
if os.environ.get("DEMO_NOW"):
    SANDCORP_KIT["CLOCK"] = "booking.clock.DemoClock"

# 세션 쿠키 경계(spec/modules/auth.md 「세션 경계」).
SESSION_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = True
# Django 6.1 부터 메일 설정은 MAILERS(EMAIL_BACKEND 는 사용 중단 경고 → 시험에서 오류).
# 기본 연결은 구독자 메일 가드(kit_core.E141), 원래 백엔드는 SANDCORP_KIT["EMAIL_BACKEND"].
if django.VERSION >= (6, 1):
    MAILERS = {"default": {"BACKEND": "sandcorp_kit.core.mail.GuardedBackend"}}
else:
    EMAIL_BACKEND = "sandcorp_kit.core.mail.GuardedBackend"
DEFAULT_FROM_EMAIL = "no-reply@academy.test"

# `secret` 필드(학생 `access_code_hash` 등)는 로그에서 지운다.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"kit_secrets": {"()": "sandcorp_kit.core.logs.RedactSecrets"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "filters": ["kit_secrets"]}},
    "root": {"handlers": ["console"], "level": "WARNING"},
}
ALLOWED_HOSTS += [".academy.test"]
ALLOWED_HOSTS += [h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",") if h]

# 운영 배포(ops/django/compose.yml) — 환경 변수가 있을 때만 켠다. 시험·개발은 그대로.
if os.environ.get("DJANGO_BEHIND_PROXY") == "1":  # TLS 는 앞단 프록시(caddy)가 끝낸다
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS", "0"))
if os.environ.get("EMAIL_HOST"):  # 알림·감시 메일 — 시험용 SMTP 포획기(MailHog)도 이 길로 받는다
    SANDCORP_KIT["EMAIL_BACKEND"] = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = os.environ["EMAIL_HOST"]
    EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "25"))
    EMAIL_TIMEOUT = int(os.environ.get("EMAIL_TIMEOUT", "10"))
    EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS") == "1"
if os.environ.get("KIT_BACKUP_STATUS_FILE"):
    SANDCORP_KIT["BACKUP"] = {
        "STATUS_FILE": os.environ["KIT_BACKUP_STATUS_FILE"],
        "DESTINATION": os.environ.get("KIT_BACKUP_DESTINATION", "/backup"),
    }
if os.environ.get("KIT_WATCHDOG_EMAIL"):
    SANDCORP_KIT["WATCHDOG"] = {
        "EMAIL": [a for a in os.environ["KIT_WATCHDOG_EMAIL"].split(",") if a],
        "TENANT": os.environ.get("KIT_WATCHDOG_TENANT", ""),
        "STATE_FILE": os.environ.get("KIT_WATCHDOG_STATE", "/state/watchdog.json"),
        "INTERVAL": int(os.environ.get("KIT_WATCHDOG_INTERVAL", "300")),
        "DISK": {"PATHS": [p for p in os.environ.get("KIT_WATCHDOG_DISK", "/").split(",") if p]},
    }

# 데모 프런트(`example/web`, Next.js)가 `/kit/*`·`/api/*` 를 이 서버로 넘긴다.
# 브라우저 Origin 은 프런트 주소다(쉼표로 여럿).
CSRF_TRUSTED_ORIGINS = [o for o in os.environ.get("DEMO_WEB_ORIGINS", "").split(",") if o]
if DEMO_PUBLIC:
    # 공개 데모는 화면(Next)이 `/kit/*`·`/api/*` 를 compose 망 안의 이 서버(`app`)로 넘긴다.
    # 그 요청의 Host 는 안쪽 이름(`app:8000`), 브라우저 Origin 은 공개 주소다(쿠키·CSRF 는 그대로).
    ALLOWED_HOSTS.append("app")
    if not CSRF_TRUSTED_ORIGINS and os.environ.get("DJANGO_BEHIND_PROXY") == "1":
        # TLS 는 앞단 프록시가 끝낸다: 공개 주소 = https + 허용 호스트(점 시작은 하위 이름 전체).
        CSRF_TRUSTED_ORIGINS = [
            f"https://*{h}" if h.startswith(".") else f"https://{h}"
            for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",")
            if h
        ]
