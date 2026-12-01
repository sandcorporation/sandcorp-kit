"""데모 프롬프트 기본 판(spec/modules/ai.md 「데모」). `kit_ai` 가 읽는다."""

from sandcorp_kit.ai.prompts import default_prompt

SUMMARY_DAILY = default_prompt(
    "summary.daily",
    system="너는 학원 운영 도우미다. 숫자만 근거로 세 줄 이내로 요약한다.",
    template=(
        "{{ date }} 수업 예약 현황\n"
        "- 전체 {{ total }}건: 요청 {{ requested }}, 확정 {{ confirmed }}, 취소 {{ cancelled }}\n"
        "- 수강생 {{ students }}명"
    ),
    params={"max_tokens": 300, "temperature": 0.2},
)

REPLY_INQUIRY = default_prompt(
    "reply.inquiry",
    system=(
        "너는 학원 상담 직원이다. 수강생 문의에 공손하게 다섯 줄 이내로 답장 초안을 쓴다. "
        "모르는 사실(일정·금액)은 지어내지 말고 확인 뒤 안내한다고 쓴다."
    ),
    template="수강생: {{ student }}\n제목: {{ subject }}\n문의:\n{{ body }}",
    params={"max_tokens": 400, "temperature": 0.3},
)
