"""데모 알림 템플릿. 학원(테넌트)을 만들 때 `install_templates()` 로 깐다."""

from sandcorp_kit.notify.models import ChannelKind, Template

BOOKING_CONFIRMED = "booking.confirmed"

TEMPLATES = [
    {
        "key": BOOKING_CONFIRMED,
        "channel": ChannelKind.EMAIL,
        "subject": "[#{academy}] 예약이 확정됐습니다",
        "body": "#{student} 님, #{course} 수업 예약이 확정됐습니다.",
    },
]


def install_templates() -> None:
    """지금 문맥 테넌트에 템플릿을 깐다. 이미 있으면 그대로 둔다."""
    for values in TEMPLATES:
        if not Template.objects.filter(key=values["key"]).exists():
            Template(**values).save()
