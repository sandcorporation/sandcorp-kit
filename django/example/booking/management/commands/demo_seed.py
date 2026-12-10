"""데모 자료 — 가상 학원 「한빛수학학원」과 직원 계정.

    python manage.py demo_seed [--password <비밀번호>]

다시 돌려도 같은 상태가 된다(있으면 건너뛴다). 비밀번호 기본값은 `DEMO_PASSWORD` 환경 변수,
없으면 데모 전용 값이다 — 운영에서 쓰지 않는다.

예약 날짜: 기본은 고정 날짜(`BOOKINGS` — 시험·화면 캡처 기준선이 쓴다).
공개 데모가 실제 시계로 돌 때는 `today`(오늘, 서울)를 받아 오늘·앞으로의 날짜로 깐다
(`TODAY_PLAN`) — 매일 새로 까는 시드에 오늘 볼 것이 있다.
"""

from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction

from booking import automation, dashboard
from booking.models import Booking, Course, Student
from booking.notify import install_templates
from sandcorp_kit.ai import rules, service
from sandcorp_kit.ai.models import AiRun
from sandcorp_kit.commerce import catalog
from sandcorp_kit.commerce.models import Product
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.fields import masked_value
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.perm.models import Role, RoleAssignment
from sandcorp_kit.usage import counters as usage_counters
from sandcorp_kit.usage import exporting as usage_exporting
from sandcorp_kit.usage import pricing as usage_pricing
from sandcorp_kit.usage import service as usage
from sandcorp_kit.usage import windows as usage_windows
from sandcorp_kit.usage.add import add as usage_add
from sandcorp_kit.usage.models import UsageBucket

TENANT_SLUG = "hanbit"
TENANT_NAME = "한빛수학학원"
# 사용자 이름 → 전역 역할 키.
STAFF = {"owner": "owner", "director": "admin", "teacher": "staff", "viewer": "viewer"}
# 수업 이름 → 담당 강사(사용자 이름). 비면 원장만 고친다.
COURSES = {"수학 1반": "teacher", "수학 2반": None, "심화 수학": None}
# 수강료(원) — 견적·결제(가짜 토스)를 데모에서 해 볼 수 있게 한다.
FEE = 150_000
# (학생, 연락처, 수업, 상태, 시작 KST) — 가상 이름·010-0000-xxxx(§7).
BOOKINGS = [
    ("가상 학생 김", "010-0000-0101", "수학 1반", "requested", "2026-11-03T16:00"),
    ("가상 학생 이", "010-0000-0102", "수학 1반", "confirmed", "2026-11-03T16:00"),
    ("가상 학생 박", "010-0000-0103", "수학 1반", "requested", "2026-11-05T16:00"),
    ("가상 학생 최", "010-0000-0104", "수학 2반", "confirmed", "2026-11-04T18:00"),
    ("가상 학생 정", "010-0000-0105", "수학 2반", "cancelled", "2026-11-04T18:00"),
    ("가상 학생 강", "010-0000-0106", "심화 수학", "requested", "2026-11-06T19:30"),
    ("가상 학생 조", "010-0000-0107", "심화 수학", "expired", "2026-11-01T19:30"),
]
# 공개 데모(`today` 가 있을 때)의 예약 일정 — `BOOKINGS` 와 같은 순서.
# (오늘로부터 며칠 뒤, 시작 시각 KST). 오늘 넷(확정 대기·확정 둘·취소)과 앞으로 둘,
# 사흘 전 만료 하나. 신청은 `CREATED_DAYS_AGO` 일 전 아침이다
# (미납 규칙이 하루 뒤부터, 요약 첫 줄이 「사흘 넘게」라 4일 전).
TODAY_PLAN = [
    (0, "16:00"),
    (0, "16:00"),
    (1, "16:00"),
    (0, "18:00"),
    (0, "18:00"),
    (2, "19:30"),
    (-3, "19:30"),
]
CREATED_DAYS_AGO = 4
# (며칠 전, 용도, 모델, 입력 토큰, 출력 토큰, 호출 수) — 지난 사흘의 가상 AI 사용량.
# 마지막 줄은 단가표에 없는 모델이라 `unpriced_requests` 로 잡힌다(요약이 단가 없는 호출을 보인다).
USAGE_DAYS = [
    (3, "chat", "demo-small", 400, 220, 6),
    (3, "summary.daily", "demo-small", 900, 160, 1),
    (2, "chat", "demo-small", 520, 300, 9),
    (2, "summary.daily", "demo-small", 910, 170, 1),
    (1, "chat", "demo-small", 610, 340, 12),
    (1, "chat", "demo-experimental", 300, 100, 2),
]
# 오늘 AI 요약(이상 징후 세 줄) — 위 예약과 맞춘 가상의 글. 대시보드 기준선이 채운 카드를 담는다.
# 첫 줄의 건수는 시드한 확정 대기 예약 수에서 센다(예약을 바꿔도 숫자가 어긋나지 않는다).
SUMMARY = (
    "확정 대기 {requested}건이 모두 사흘 넘게 처리되지 않았습니다.\n"
    "수학 2반에서 이번 달 첫 취소({cancelled})가 나왔습니다.\n"
    "심화 수학 {expired} 예약이 만료된 뒤 다시 신청이 없습니다."
)


class Command(BaseCommand):
    help = "데모 학원과 직원 계정을 만든다"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--password", default=os.environ.get("DEMO_PASSWORD", "demo-pass-1234"))

    def handle(self, *args: Any, **options: Any) -> None:
        from public import conf, seedstamp  # 앱 사이 순환을 피해 늦게 부른다

        first = not Tenant.objects.filter(slug=TENANT_SLUG).exists()
        tenant = seed(TENANT_SLUG, TENANT_NAME, options["password"], today=conf.seed_day())
        _seed_slack(tenant)
        _seed_mailbox(tenant)
        if first and conf.enabled():  # 빈 DB 에 깐 시드는 이 코드의 판 — 있던 DB 는 그대로
            seedstamp.record()
        self.stdout.write(f"demo_seed: {TENANT_SLUG} 직원 {len(STAFF)}명, 예약 {len(BOOKINGS)}건")


def seed(slug: str, name: str, password: str, *, today: date | None = None) -> Tenant:
    """테넌트 하나를 시드로 채운다 — 공개 데모(K33)가 방문자 임시 테넌트를 만들 때도 쓴다.

    `today`(서울 기준 오늘)가 있으면 예약을 그날 기준으로 깐다. 없으면 고정 날짜.
    """
    with transaction.atomic():
        tenant, _ = Tenant.objects.get_or_create(slug=slug, defaults={"name": name})
        for username, role_key in STAFF.items():
            user, created = User.objects.get_or_create(username=username)
            if created:
                user.set_password(password)
                user.save(update_fields=["password"])
            membership, _ = Membership.objects.update_or_create(
                tenant=tenant, user=user, defaults={"status": "active"}
            )
            role = Role.objects.get(key=role_key, tenant__isnull=True)
            RoleAssignment.objects.get_or_create(membership=membership, role=role)
        with with_tenant(tenant):
            fresh = not Course.objects.exists()
            if fresh:
                # 규칙을 먼저 깔아 예약 저장 때 「신규 예약 분류」가 걸리게 한다.
                install_templates()
                automation.install_rules(_web(tenant, "director"))
                _seed_bookings(tenant, today)
            # 상품은 수업 시드와 따로 본다 — 수업만 있는 기존 데모 DB 에서 다시 돌려도 채워진다
            _seed_catalog(tenant)
    if fresh:
        with with_tenant(tenant):
            rules.process_due()
            automation.fire_unpaid(now())
            rules.process_due()
            _seed_summary(tenant)
            _seed_usage(tenant)
    return tenant


def _seed_slack(tenant: Tenant) -> None:
    """한빛이 Slack 작업 공간 하나(가짜 team·토큰)를 연결한 상태 — 관리 화면·`kit_slack status` 가
    빈 표가 아니게. 이 토큰은 어느 Slack 에도 없다. 설치 줄이 하나라도 있으면 건너뛴다."""
    from sandcorp_kit.slack import service as slack
    from sandcorp_kit.slack.models import SlackInstallation

    if SlackInstallation.objects.filter(tenant=tenant).exists():
        return
    with with_tenant(tenant):
        slack.store_installation(
            tenant,
            team_id="T0HANBIT01",
            bot_token="xoxb-demo-not-a-real-token",
            bot_user_id="U0HANBITBOT",
        )


def _seed_mailbox(tenant: Tenant) -> None:
    """한빛이 Microsoft 메일함 하나(가짜 토큰)를 연결한 상태, 그리고 다른 테넌트(다솜)가
    가짜 서버의 `taken` 계정을 이미 연결해 둔 상태 — 검토 환경의 「다른 테넌트 계정」 길이 이
    줄 때문에 `account_taken` 으로 돌아온다. 토큰은 어느 공급자에도 없다. 줄이 있으면 건너뛴다."""
    from sandcorp_kit.mailbox import conf as mailbox_conf
    from sandcorp_kit.mailbox import fake_server
    from sandcorp_kit.mailbox.models import MailConnection

    # 검토 환경(`ENDPOINTS` 가 가짜 서버를 가리킬 때)에서만 — 공개 데모는 테넌트 하나(한빛)만 둔다.
    if not mailbox_conf.endpoint_overrides():
        return
    with with_tenant(tenant):
        if MailConnection.objects.exists():
            return
    other, _ = Tenant.objects.get_or_create(slug="dasom", defaults={"name": "다솜 학원"})
    with with_tenant(other):  # 점검 inquiry_template 은 모든 테넌트에 알림 템플릿을 요구한다
        install_templates()
    moment = now()
    for owner, address, account_id in (
        (tenant, "desk@example.com", "00000000-0000-4000-8000-0000000000a1"),
        (other, fake_server.TAKEN.mail, fake_server.TAKEN.account_id),
    ):
        with with_tenant(owner):
            MailConnection.objects.create(
                provider="microsoft",
                address=address,
                account_id=account_id,
                live_account_key=f"microsoft:{account_id}",
                refresh_token="demo-refresh-not-a-real-token",
                access_token="demo-access-not-a-real-token",
                access_expires_at=moment + timedelta(hours=1),
                scopes=["Mail.Send", "offline_access"],
                connected_by="demo",
                connected_at=moment,
            )


def _seed_bookings(tenant: Tenant, today: date | None = None) -> None:
    kst = timezone(timedelta(hours=9))
    courses = {}
    for name, instructor in COURSES.items():
        teacher = (
            Membership.objects.get(tenant=tenant, user__username=instructor) if instructor else None
        )
        courses[name] = Course.objects.create(name=name, instructor=teacher, fee=FEE)
    for (student_name, phone, course, status, fixed), (offset, at) in zip(
        BOOKINGS, TODAY_PLAN, strict=True
    ):
        if today is None:
            starts_at = datetime.fromisoformat(fixed).replace(tzinfo=kst)
            created_at = datetime(2026, 11, 1, 9, 0, tzinfo=kst)
        else:
            starts_at = datetime.combine(
                today + timedelta(days=offset), time.fromisoformat(at), tzinfo=kst
            )
            created_at = datetime.combine(
                today - timedelta(days=CREATED_DAYS_AGO), time(9, 0), tzinfo=kst
            )
        student = Student.objects.create(
            name=student_name,
            phone=phone,
            email=f"student{phone[-4:]}@example.com",
            course=courses[course],
        )
        Booking.objects.create(
            course=courses[course],
            student=student,
            status=status,
            starts_at=starts_at,
            created_at=created_at,
        )


def _seed_catalog(tenant: Tenant) -> None:
    """상품 둘 — 옵션 있는 교재(학년·권 두 축)와 옵션 없는 문구(SKU 하나 자동).
    상품이 하나라도 있으면 건너뛴다(다시 돌려도 겹치지 않는다)."""
    if Product.objects.exists():
        return
    who = _web(tenant, "director")
    book = catalog.create_product(
        who,
        name="수학 교재",
        description="학년별 교재",
        cost=7000,
        axes=[
            {"name": "학년", "values": ["중1", "중2"]},
            {"name": "권", "values": ["상", "하"]},
        ],
    )
    for grade in ("중1", "중2"):
        for volume in ("상", "하"):
            catalog.create_sku(
                who, book.pk, values={"학년": grade, "권": volume}, price=12000, stock=20
            )
    catalog.create_product(who, name="볼펜", cost=300, price=1000, stock=100)


def _masked_student(status: str) -> str:
    """그 상태 예약의 수강생 이름 — 목록 머리와 같은 마스킹(`masked_value`)을 거친다."""
    booking = Booking.objects.select_related("student").filter(status=status).first()
    assert booking is not None
    return str(masked_value(Student, "name", booking.student.name))


def _seed_summary(tenant: Tenant) -> None:
    """오늘 요약 한 건 — 대시보드와 같은 길(`service.run`, Slot `ai.provider`)로 만들고 본문만
    정한 요약으로 바꾼다(시험 밖이라 `override` 를 쓰지 않는다)."""
    counts = dashboard.today_counts()
    run = service.run(
        _web(tenant, "director"),
        dashboard.PURPOSE,
        variables=counts,
        input_ref=f"dashboard:{counts['date']}",
    )
    # 아침에 만든 요약으로 앞당긴다 — 얼린 시계에서도 뒤에 만든 요약이 최신이다
    # (같은 시각 ULID 는 순서가 없다).
    text = SUMMARY.format(
        requested=Booking.objects.filter(status="requested").count(),
        cancelled=_masked_student("cancelled"),
        expired=_masked_student("expired"),
    )
    AiRun.objects.filter(pk=run.pk).update(
        output={"text": text, "model": run.model}, created_at=now() - timedelta(hours=1)
    )


def _seed_usage(tenant: Tenant) -> None:
    """지난 사흘의 사용량 — `usage.record` 와 같은 쓰기(일 버킷·카운터·내보내기)를 줄마다 한 번에
    한다. `record` 를 `calls` 번 돌린 것과 합계가 같다(요청 수·토큰·비용이 모두 호출 수에 비례).

    오늘은 비워 둔다(오늘 요약 한 건은 `_seed_summary` 가 이미 센다). 한도 카운터는 지난 창에만 쌓여
    오늘 채팅 한도를 줄이지 않는다. 시드마다 `record` 31번(쓰기 수백 줄)이던 것을 6번으로 줄였다.
    """
    for days, call_type, model, tokens_in, tokens_out, calls in USAGE_DAYS:
        at = now() - timedelta(days=days)
        name = f"fake:{model}"
        used = usage.Usage(input=tokens_in * calls, output=tokens_out * calls)
        unit = usage_pricing.price(model, "fake")
        per_call = (
            None
            if unit is None
            else usage_pricing.cost(unit, usage.Usage(input=tokens_in, output=tokens_out))
        )
        spent = None if per_call is None else per_call * calls
        deltas: dict[str, int | Decimal] = {
            "requests": calls,
            "input_tokens": used.input,
            "output_tokens": used.output,
            "cached_tokens": 0,
        }
        if spent is None:
            deltas["unpriced_requests"] = calls
        else:
            deltas["cost_usd"] = spent
        day = usage_windows.local_date(at)
        with transaction.atomic():
            fast = usage_counters.observe(
                call_type,
                name,
                at=at,
                subject="",
                amounts=usage.Amounts(
                    requests=calls,
                    tokens=used.tokens,
                    cost_usd=Decimal(0) if spent is None else spent,
                ),
            )
            usage_add(
                UsageBucket,
                {"date": day, "subject": "", "call_type": call_type, "model": name},
                deltas,
            )
            usage_exporting.emit(
                kind="record",
                day=day,
                call_type=call_type,
                model=name,
                subject="",
                requests=calls,
                usage=used,
                cost_usd=spent,
            )
            usage_counters.observe_cached(fast)


def _web(tenant: Tenant, username: str) -> Principal:
    """규칙 owner — 원장의 웹 세션 주체(spec/modules/ai.md 「데모」)."""
    m = Membership.objects.get(tenant=tenant, user__username=username)
    return Principal(
        iss=SESSION_ISSUER,
        sub=str(m.user_id),
        kind="user",
        via="web",
        user_id=str(m.user_id),
        tenant_id=m.tenant_id,
        membership_id=m.pk,
        scopes=membership_scopes(m.pk),
    )
