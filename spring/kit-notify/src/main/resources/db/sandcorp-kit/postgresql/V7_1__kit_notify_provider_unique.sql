-- 웹훅 본문 id 의 조회 범위 — 같은 테넌트 두 계정의 겹친 바깥 id 가 섞이지 않는다(Django 판 `kit_notify_message_provider_id`).
-- 빈 provider_id·account_id 는 식에서 NULL 이 되어 서로 걸리지 않는다. PostgreSQL 전용: H2 는 식 색인을 못 만든다(`standard/` 에는 없다).
CREATE UNIQUE INDEX kit_notify_message_provider_id ON kit_notify_message (tenant_id, adapter, account_id, (CASE WHEN provider_id = '' OR account_id = '' THEN NULL ELSE provider_id END));
