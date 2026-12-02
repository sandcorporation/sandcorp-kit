-- 알림 표(kit_notify). `spec/schema/tables.json` 과 열·유일·외래키·색인이 같다(SchemaContractTest).

CREATE TABLE kit_notify_template (
    id BIGINT NOT NULL AUTO_INCREMENT,
    body LONGTEXT NOT NULL,
    buttons LONGTEXT NOT NULL,
    channel VARCHAR(16) NOT NULL,
    fallback_template LONGTEXT NOT NULL,
    kakao_status VARCHAR(16) NOT NULL,
    kakao_template_code VARCHAR(100) NOT NULL,
    `key` VARCHAR(100) NOT NULL,
    purpose VARCHAR(8) NOT NULL,
    subject VARCHAR(200) NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    CONSTRAINT kit_notify_template_pk PRIMARY KEY (id),
    CONSTRAINT kit_notify_template_key_tenant UNIQUE (`key`, tenant_id),
    CONSTRAINT kit_notify_template_tenant_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_notify_message (
    id BIGINT NOT NULL AUTO_INCREMENT,
    accepted_at DATETIME(6),
    account_id VARCHAR(200) NOT NULL,
    adapter VARCHAR(64) NOT NULL,
    attempts INTEGER NOT NULL,
    body LONGTEXT NOT NULL,
    channel VARCHAR(16) NOT NULL,
    created_at DATETIME(6) NOT NULL,
    default_alias VARCHAR(200),
    delivered_at DATETIME(6),
    due_at DATETIME(6) NOT NULL,
    error LONGTEXT NOT NULL,
    fallback_of_id BIGINT,
    idempotency_key VARCHAR(200) NOT NULL,
    provider_id VARCHAR(200) NOT NULL,
    recipient VARCHAR(254) NOT NULL,
    related_id VARCHAR(64) NOT NULL,
    related_type VARCHAR(100) NOT NULL,
    status VARCHAR(16) NOT NULL,
    subject VARCHAR(200) NOT NULL,
    template_id BIGINT NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    vars LONGTEXT NOT NULL,
    CONSTRAINT kit_notify_message_pk PRIMARY KEY (id),
    CONSTRAINT kit_notify_message_default_alias_tenant UNIQUE (default_alias, tenant_id),
    CONSTRAINT kit_notify_message_fallback_of UNIQUE (fallback_of_id),
    CONSTRAINT kit_notify_message_idempotency_key_tenant UNIQUE (idempotency_key, tenant_id),
    CONSTRAINT kit_notify_message_fallback_of_fk FOREIGN KEY (fallback_of_id) REFERENCES kit_notify_message (id),
    CONSTRAINT kit_notify_message_template_fk FOREIGN KEY (template_id) REFERENCES kit_notify_template (id),
    CONSTRAINT kit_notify_message_tenant_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_notify_optout (
    id BIGINT NOT NULL AUTO_INCREMENT,
    created_at DATETIME(6) NOT NULL,
    recipient VARCHAR(254) NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    CONSTRAINT kit_notify_optout_pk PRIMARY KEY (id),
    CONSTRAINT kit_notify_optout_recipient_tenant UNIQUE (recipient, tenant_id),
    CONSTRAINT kit_notify_optout_tenant_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_notify_optoutmerge (
    id BIGINT NOT NULL AUTO_INCREMENT,
    at DATETIME(6) NOT NULL,
    kept_id BIGINT NOT NULL,
    kept_recipient VARCHAR(254) NOT NULL,
    merged_created_at DATETIME(6) NOT NULL,
    merged_recipient VARCHAR(254) NOT NULL,
    migration VARCHAR(100) NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    CONSTRAINT kit_notify_optoutmerge_pk PRIMARY KEY (id),
    CONSTRAINT kit_notify_optoutmerge_tenant_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_notify_webhookendpoint (
    id VARCHAR(26) NOT NULL,
    account_id VARCHAR(200) NOT NULL,
    adapter VARCHAR(64) NOT NULL,
    provider VARCHAR(32) NOT NULL,
    secret LONGTEXT NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    CONSTRAINT kit_notify_webhookendpoint_pk PRIMARY KEY (id),
    CONSTRAINT kit_notify_webhookendpoint_tenant_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

-- 웹훅 본문 id 의 조회 범위(Django 판 `kit_notify_message_provider_id`) — 빈 provider_id·account_id 는 식에서 NULL 이 되어 서로 걸리지 않는다. MySQL 8.0.13+ 의 함수형 키 부분.
CREATE UNIQUE INDEX kit_notify_message_provider_id ON kit_notify_message (tenant_id, adapter, account_id, (CASE WHEN provider_id = '' OR account_id = '' THEN NULL ELSE provider_id END));
