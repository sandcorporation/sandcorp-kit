"""데모 알림 템플릿. 학원(테넌트)을 만들 때 `install_templates()` 로 깐다."""

from sandcorp_kit.notify.models import ChannelKind, Template

BOOKING_CONFIRMED = "booking.confirmed"
CLASS_REMINDER = "booking.reminder"
INQUIRY_REPLY = "inquiry.reply"
KIT_INQUIRY_REPLY = "inquiry.kit_reply"
KIT_INQUIRY_RECEIVED = "inquiry.kit_received"
UNPAID_REMINDER = "booking.unpaid"
ABSENT_CONTACT = "booking.absent"

TEMPLATES = [
    {
        "key": BOOKING_CONFIRMED,
        "channel": ChannelKind.EMAIL,
        "subject": "[#{academy}] 예약이 확정됐습니다",
        "body": "#{student} 님, #{course} 수업 예약이 확정됐습니다.",
    },
    {
        # 수업 전날 알림톡. 카카오 심사 통과를 가정한다(데모 — 실제 코드는 L02).
        "key": CLASS_REMINDER,
        "channel": ChannelKind.ALIMTALK,
        "body": "#{student} 님, 내일 #{time} #{course} 수업이 있습니다.",
        "kakao_template_code": "DEMO_REMINDER",
        "kakao_status": Template.KakaoStatus.APPROVED,
        "fallback_template": "#{student} 님, 내일 #{time} 수업이 있습니다.",
    },
    {
        # 문의 답장 — 사람이 승인한 초안을 그대로 보낸다.
        "key": INQUIRY_REPLY,
        "channel": ChannelKind.EMAIL,
        "subject": "문의하신 「#{subject}」 답변입니다",
        "body": "#{student} 님,\n\n#{body}",
    },
    {
        # 문의함 답장 — 본문은 승인된 초안. 받는 이의 이름은 싣지 않는다.
        "key": KIT_INQUIRY_REPLY,
        "channel": ChannelKind.EMAIL,
        "subject": "문의하신 내용에 대한 답변입니다 (#{id})",
        "body": "#{body}",
    },
    {
        # 문의함 접수 알림(직원용) — 번호·종류·시각·주소만, 이름·연락처·본문은 없다.
        "key": KIT_INQUIRY_RECEIVED,
        "channel": ChannelKind.EMAIL,
        "subject": "새 문의 (#{kind})",
        "body": "문의 #{id} 가 #{received_at} 에 접수됐습니다. #{url}",
    },
    {
        # 미납 독촉 — 규칙 초안을 사람이 승인한 뒤 보낸다.
        "key": UNPAID_REMINDER,
        "channel": ChannelKind.EMAIL,
        "subject": "[#{academy}] #{course} 수강료 안내",
        "body": "#{student} 님,\n\n#{body}",
    },
    {
        # 결석 연락 — 규칙 초안을 사람이 승인한 뒤 보낸다.
        "key": ABSENT_CONTACT,
        "channel": ChannelKind.EMAIL,
        "subject": "[#{academy}] #{course} 결석 안내",
        "body": "#{student} 님,\n\n#{body}",
    },
]


def install_templates() -> None:
    """지금 문맥 테넌트에 템플릿을 깐다. 이미 있으면 그대로 둔다."""
    for values in TEMPLATES:
        if not Template.objects.filter(key=values["key"]).exists():
            Template(**values).save()
