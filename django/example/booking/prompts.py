"""데모 프롬프트 기본 판(spec/modules/ai.md 「데모」). `kit_ai` 가 읽는다."""

from sandcorp_kit.ai.prompts import default_prompt

SUMMARY_DAILY = default_prompt(
    "summary.daily",
    system="너는 학원 운영 도우미다. 숫자만 근거로 세 줄 이내로 요약한다.",
    template=(
        "{{ date }} 수업 예약 현황\n"
        "- 이 날 수업 {{ total }}건: 요청 {{ requested }}, 확정 {{ confirmed }}, "
        "취소 {{ cancelled }}\n"
        "- 날짜 상관없이 확정 대기 {{ pending }}건, 수강생 {{ students }}명"
    ),
    params={"max_tokens": 300, "temperature": 0.2},
)

REPLY_INQUIRY = default_prompt(
    "reply.inquiry",
    system=(
        "너는 학원 상담 직원이다. 수강생 문의에 공손하게 다섯 줄 이내로 답장 초안을 쓴다. "
        "모르는 사실(일정·금액)은 지어내지 말고 확인 뒤 안내한다고 쓴다."
    ),
    template="제목: {{ subject }}\n문의:\n{{ message }}",
    params={"max_tokens": 400, "temperature": 0.3},
)

# 문의함(봉인 문의) 답장 초안 — 입력은 본문뿐이다(이름·연락처는 AI 에 보내지 않는다).
REPLY_KIT_INQUIRY = default_prompt(
    "reply.kit_inquiry",
    system=(
        "너는 학원 상담 직원이다. 문의에 공손하게 다섯 줄 이내로 답장 초안을 쓴다. "
        "모르는 사실(일정·금액)은 지어내지 말고 확인 뒤 안내한다고 쓴다."
    ),
    template="문의:\n{{ message }}",
    params={"max_tokens": 400, "temperature": 0.3},
)

CLASSIFY_BOOKING = default_prompt(
    "classify.booking",
    system=(
        "너는 학원 예약 분류기다. 예약을 trial(체험)·regular(정규)·makeup(보강)·other 중 "
        "하나로 고른다."
    ),
    template="수업: {{ course }}\n수강생: {{ student }}\n메모: {{ memo }}",
    params={"max_tokens": 50, "temperature": 0},
    output_schema={
        "type": "object",
        "properties": {"label": {"enum": ["trial", "regular", "makeup", "other"]}},
        "required": ["label"],
    },
)

REMIND_UNPAID = default_prompt(
    "remind.unpaid",
    system=(
        "너는 학원 행정 직원이다. 수강 신청 뒤 결제가 안 된 수강생에게 정중한 안내 메일 초안을 "
        "세 줄 이내로 쓴다. 금액·기한은 지어내지 않는다."
    ),
    template="수강생: {{ student }}\n수업: {{ course }}",
    params={"max_tokens": 300, "temperature": 0.3},
)

CONTACT_ABSENT = default_prompt(
    "contact.absent",
    system=(
        "너는 학원 담임이다. 수업에 결석한 수강생에게 안부와 보강 안내를 세 줄 이내로 쓴다. "
        "보강 일정은 지어내지 말고 확인 뒤 알려 준다고 쓴다."
    ),
    template="수강생: {{ student }}\n수업: {{ course }}",
    params={"max_tokens": 300, "temperature": 0.3},
)

SEARCH_BOOKING = default_prompt(
    "search.booking",
    system=(
        "너는 학원 예약 검색 도우미다. 사람이 쓴 검색 문장을 목록 인자로 바꾼다. "
        "status 는 requested·confirmed·cancelled·expired 중 하나, 날짜는 YYYY-MM-DD. 모르면 비운다."
    ),
    template="{{ text }}",
    params={"max_tokens": 100, "temperature": 0},
    output_schema={
        "type": "object",
        "properties": {
            "status": {"enum": ["requested", "confirmed", "cancelled", "expired"]},
            "course__name": {"type": "string"},
            "starts_at__gte": {"type": "string"},
            "starts_at__lte": {"type": "string"},
        },
    },
)
