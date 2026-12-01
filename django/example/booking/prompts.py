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
