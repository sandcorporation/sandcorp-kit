-- sandcorp-kit 코어 표. Django 판 마이그레이션(kit_core)과 같은 표·열·제약이다(spec/schema/tables.json).
-- H2·PostgreSQL 판(같은 파일). MySQL 은 `../mysql/` 에 같은 이전을 MySQL 문법으로 따로 둔다 — 한 쪽을 고치면 다른 쪽도 고친다(SchemaContractTest 가 DB 마다 대조한다).

CREATE TABLE kit_core_tenant (
    id VARCHAR(26) NOT NULL,
    slug VARCHAR(63) NOT NULL,
    name VARCHAR(200) NOT NULL,
    status VARCHAR(16) NOT NULL,
    settings LONGTEXT NOT NULL,
    CONSTRAINT kit_core_tenant_pk PRIMARY KEY (id),
    CONSTRAINT kit_core_tenant_slug UNIQUE (slug)
);

CREATE TABLE kit_core_membership (
    id BIGINT NOT NULL AUTO_INCREMENT,
    tenant_id VARCHAR(26) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL,
    CONSTRAINT kit_core_membership_pk PRIMARY KEY (id),
    CONSTRAINT kit_core_membership_unique UNIQUE (tenant_id, user_id),
    CONSTRAINT kit_core_membership_tenant FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_core_opssettings (
    id BIGINT NOT NULL AUTO_INCREMENT,
    scope_key VARCHAR(26) NOT NULL,
    tenant_id VARCHAR(26),
    `values` LONGTEXT NOT NULL,
    version INTEGER NOT NULL,
    CONSTRAINT kit_core_opssettings_pk PRIMARY KEY (id),
    CONSTRAINT kit_core_opssettings_scope_key UNIQUE (scope_key),
    CONSTRAINT kit_core_opssettings_tenant FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_core_opssettingchange (
    id BIGINT NOT NULL AUTO_INCREMENT,
    scope_key VARCHAR(26) NOT NULL,
    tenant_id VARCHAR(26),
    name VARCHAR(100) NOT NULL,
    `before` LONGTEXT,
    after LONGTEXT,
    actor_user_id VARCHAR(64) NOT NULL,
    actor_sub VARCHAR(200) NOT NULL,
    via VARCHAR(16) NOT NULL,
    reason LONGTEXT NOT NULL,
    at DATETIME(6) NOT NULL,
    CONSTRAINT kit_core_opssettingchange_pk PRIMARY KEY (id),
    CONSTRAINT kit_core_opssettingchange_tenant FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);
CREATE INDEX kit_core_opschange_name ON kit_core_opssettingchange (scope_key, name);

CREATE TABLE kit_core_processedevent (
    id VARCHAR(26) NOT NULL,
    event_key VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(26),
    source VARCHAR(200) NOT NULL,
    name VARCHAR(100) NOT NULL,
    subscriber_group VARCHAR(100) NOT NULL,
    event_id VARCHAR(200) NOT NULL,
    processed_at DATETIME(6) NOT NULL,
    CONSTRAINT kit_core_processedevent_pk PRIMARY KEY (id),
    CONSTRAINT kit_core_processedevent_key UNIQUE (event_key),
    CONSTRAINT kit_core_processedevent_tenant FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_core_slotbinding (
    id BIGINT NOT NULL AUTO_INCREMENT,
    tenant_id VARCHAR(26) NOT NULL,
    slot VARCHAR(100) NOT NULL,
    `key` VARCHAR(64) NOT NULL,
    adapter VARCHAR(64) NOT NULL,
    account VARCHAR(64) NOT NULL,
    updated_at DATETIME(6) NOT NULL,
    CONSTRAINT kit_core_slotbinding_pk PRIMARY KEY (id),
    CONSTRAINT kit_core_slotbinding_key UNIQUE (tenant_id, slot, `key`),
    CONSTRAINT kit_core_slotbinding_tenant FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);
