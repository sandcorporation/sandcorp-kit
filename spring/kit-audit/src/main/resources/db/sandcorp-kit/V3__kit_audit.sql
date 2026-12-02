-- 감사 표(kit_audit). 보안 기록은 업무 트랜잭션 밖의 연결로 쓰므로 tenant_id 에 외래키를 걸지 않는다.

CREATE TABLE kit_audit_event (
    id VARCHAR(26) NOT NULL,
    kind VARCHAR(16) NOT NULL,
    tenant_id VARCHAR(26),
    at TIMESTAMP WITH TIME ZONE NOT NULL,
    actor_sub VARCHAR(255) NOT NULL,
    actor_kind VARCHAR(16) NOT NULL,
    actor_display VARCHAR(255) NOT NULL,
    via VARCHAR(16) NOT NULL,
    action VARCHAR(100) NOT NULL,
    target_type VARCHAR(100) NOT NULL,
    target_id VARCHAR(64) NOT NULL,
    changes TEXT NOT NULL,
    meta TEXT NOT NULL,
    request_id VARCHAR(64) NOT NULL,
    ip VARCHAR(45) NOT NULL,
    result VARCHAR(16) NOT NULL,
    chain VARCHAR(48) NOT NULL,
    chain_seq BIGINT,
    prev_hash VARCHAR(64) NOT NULL,
    row_hash VARCHAR(64) NOT NULL,
    CONSTRAINT kit_audit_event_pk PRIMARY KEY (id),
    CONSTRAINT kit_audit_chain_seq UNIQUE (chain, chain_seq)
);
CREATE INDEX kit_audit_target ON kit_audit_event (tenant_id, target_type, target_id);
CREATE INDEX kit_audit_at ON kit_audit_event (tenant_id, at);

CREATE TABLE kit_audit_chain_head (
    chain VARCHAR(48) NOT NULL,
    last_seq BIGINT NOT NULL,
    last_hash VARCHAR(64) NOT NULL,
    CONSTRAINT kit_audit_chain_head_pk PRIMARY KEY (chain)
);
