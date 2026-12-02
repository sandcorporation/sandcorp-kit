-- AI 표(kit_ai). `spec/schema/tables.json` 과 열·유일·외래키·색인이 같다(SchemaContractTest).

CREATE TABLE kit_ai_promptversion (
    active BOOLEAN NOT NULL,
    created_at DATETIME(6) NOT NULL,
    created_by VARCHAR(300) NOT NULL,
    id BIGINT NOT NULL AUTO_INCREMENT,
    `key` VARCHAR(100) NOT NULL,
    output_schema LONGTEXT,
    params LONGTEXT NOT NULL,
    `system` LONGTEXT NOT NULL,
    template LONGTEXT NOT NULL,
    version INTEGER NOT NULL,
    CONSTRAINT kit_ai_promptversion_pk PRIMARY KEY (id),
    CONSTRAINT kit_ai_promptversion_uq1 UNIQUE (`key`, version)
);

CREATE TABLE kit_ai_rule (
    action_key VARCHAR(100) NOT NULL,
    `condition` LONGTEXT NOT NULL,
    created_at DATETIME(6) NOT NULL,
    enabled BOOLEAN NOT NULL,
    id BIGINT NOT NULL AUTO_INCREMENT,
    mode VARCHAR(8) NOT NULL,
    name VARCHAR(200) NOT NULL,
    owner VARCHAR(64) NOT NULL,
    prompt_key VARCHAR(100) NOT NULL,
    purpose VARCHAR(100) NOT NULL,
    scopes LONGTEXT NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    `trigger` VARCHAR(100) NOT NULL,
    updated_at DATETIME(6) NOT NULL,
    version INTEGER NOT NULL,
    CONSTRAINT kit_ai_rule_pk PRIMARY KEY (id),
    CONSTRAINT kit_ai_rule_tenant_id_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);
CREATE INDEX kit_ai_rule_ix1 ON kit_ai_rule (enabled, tenant_id, `trigger`);

CREATE TABLE kit_ai_airun (
    cost_krw DECIMAL(14,4) NOT NULL,
    created_at DATETIME(6) NOT NULL,
    error LONGTEXT NOT NULL,
    error_code VARCHAR(40) NOT NULL,
    fallback_from_id VARCHAR(26),
    id VARCHAR(26) NOT NULL,
    input_digest VARCHAR(64) NOT NULL,
    input_ref VARCHAR(200) NOT NULL,
    input_text LONGTEXT NOT NULL,
    latency_ms INTEGER NOT NULL,
    model VARCHAR(100) NOT NULL,
    `month` VARCHAR(7) NOT NULL,
    output LONGTEXT,
    principal VARCHAR(300) NOT NULL,
    principal_kind VARCHAR(16) NOT NULL,
    prompt_version_id BIGINT,
    provider VARCHAR(32) NOT NULL,
    purpose VARCHAR(100) NOT NULL,
    reserved_krw DECIMAL(14,4) NOT NULL,
    settled_at DATETIME(6),
    status VARCHAR(16) NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    `usage` LONGTEXT NOT NULL,
    CONSTRAINT kit_ai_airun_pk PRIMARY KEY (id),
    CONSTRAINT kit_ai_airun_fallback_from_id_fk FOREIGN KEY (fallback_from_id) REFERENCES kit_ai_airun (id),
    CONSTRAINT kit_ai_airun_prompt_version_id_fk FOREIGN KEY (prompt_version_id) REFERENCES kit_ai_promptversion (id),
    CONSTRAINT kit_ai_airun_tenant_id_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);
CREATE INDEX kit_ai_airun_ix1 ON kit_ai_airun (created_at, settled_at);
CREATE INDEX kit_ai_airun_ix2 ON kit_ai_airun (created_at, tenant_id);

CREATE TABLE kit_ai_proposal (
    action_key VARCHAR(100) NOT NULL,
    ai_run_id VARCHAR(26),
    attempts INTEGER NOT NULL,
    created_at DATETIME(6) NOT NULL,
    decided_at DATETIME(6),
    decided_by_user VARCHAR(64) NOT NULL,
    decision_kind VARCHAR(8) NOT NULL,
    decision_note LONGTEXT NOT NULL,
    draft_text LONGTEXT NOT NULL,
    edited BOOLEAN NOT NULL,
    executed_at DATETIME(6),
    execution_key VARCHAR(26) NOT NULL,
    executor_principal VARCHAR(100) NOT NULL,
    expires_at DATETIME(6) NOT NULL,
    failure VARCHAR(64) NOT NULL,
    id VARCHAR(26) NOT NULL,
    lease_until DATETIME(6),
    origin VARCHAR(8) NOT NULL,
    payload LONGTEXT NOT NULL,
    reason LONGTEXT NOT NULL,
    requested_by_user VARCHAR(64) NOT NULL,
    requested_scopes LONGTEXT NOT NULL,
    requested_via VARCHAR(8) NOT NULL,
    result LONGTEXT,
    rule_id BIGINT,
    rule_owner_user VARCHAR(64) NOT NULL,
    status VARCHAR(10) NOT NULL,
    target_id VARCHAR(64) NOT NULL,
    target_type VARCHAR(100) NOT NULL,
    target_version VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    version INTEGER NOT NULL,
    CONSTRAINT kit_ai_proposal_pk PRIMARY KEY (id),
    CONSTRAINT kit_ai_proposal_ai_run_id_fk FOREIGN KEY (ai_run_id) REFERENCES kit_ai_airun (id),
    CONSTRAINT kit_ai_proposal_rule_id_fk FOREIGN KEY (rule_id) REFERENCES kit_ai_rule (id),
    CONSTRAINT kit_ai_proposal_tenant_id_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);
CREATE INDEX kit_ai_proposal_ix1 ON kit_ai_proposal (created_at, status, tenant_id);
CREATE INDEX kit_ai_proposal_ix2 ON kit_ai_proposal (lease_until, status);

CREATE TABLE kit_ai_aiauthored (
    ai_run_id VARCHAR(26),
    edited BOOLEAN NOT NULL,
    field VARCHAR(100) NOT NULL,
    id BIGINT NOT NULL AUTO_INCREMENT,
    proposal_id VARCHAR(26),
    target_id VARCHAR(64) NOT NULL,
    target_type VARCHAR(100) NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    updated_at DATETIME(6) NOT NULL,
    CONSTRAINT kit_ai_aiauthored_pk PRIMARY KEY (id),
    CONSTRAINT kit_ai_aiauthored_uq1 UNIQUE (field, target_id, target_type, tenant_id),
    CONSTRAINT kit_ai_aiauthored_ai_run_id_fk FOREIGN KEY (ai_run_id) REFERENCES kit_ai_airun (id),
    CONSTRAINT kit_ai_aiauthored_proposal_id_fk FOREIGN KEY (proposal_id) REFERENCES kit_ai_proposal (id),
    CONSTRAINT kit_ai_aiauthored_tenant_id_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_ai_rulerun (
    ai_run_id VARCHAR(26),
    attempts INTEGER NOT NULL,
    created_at DATETIME(6) NOT NULL,
    dedupe_key VARCHAR(200) NOT NULL,
    depth INTEGER NOT NULL,
    event VARCHAR(100) NOT NULL,
    failure VARCHAR(64) NOT NULL,
    fields LONGTEXT NOT NULL,
    finished_at DATETIME(6),
    id VARCHAR(26) NOT NULL,
    lease_until DATETIME(6),
    proposal_id VARCHAR(26),
    rule_id BIGINT NOT NULL,
    status VARCHAR(8) NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    CONSTRAINT kit_ai_rulerun_pk PRIMARY KEY (id),
    CONSTRAINT kit_ai_rulerun_uq1 UNIQUE (dedupe_key, rule_id),
    CONSTRAINT kit_ai_rulerun_ai_run_id_fk FOREIGN KEY (ai_run_id) REFERENCES kit_ai_airun (id),
    CONSTRAINT kit_ai_rulerun_proposal_id_fk FOREIGN KEY (proposal_id) REFERENCES kit_ai_proposal (id),
    CONSTRAINT kit_ai_rulerun_rule_id_fk FOREIGN KEY (rule_id) REFERENCES kit_ai_rule (id),
    CONSTRAINT kit_ai_rulerun_tenant_id_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);
CREATE INDEX kit_ai_rulerun_ix1 ON kit_ai_rulerun (created_at, rule_id);
CREATE INDEX kit_ai_rulerun_ix2 ON kit_ai_rulerun (lease_until, status);

CREATE TABLE kit_ai_aibudget (
    id BIGINT NOT NULL AUTO_INCREMENT,
    `month` VARCHAR(7) NOT NULL,
    reserved DECIMAL(14,4) NOT NULL,
    spent DECIMAL(14,4) NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    CONSTRAINT kit_ai_aibudget_pk PRIMARY KEY (id),
    CONSTRAINT kit_ai_aibudget_uq1 UNIQUE (`month`, tenant_id),
    CONSTRAINT kit_ai_aibudget_tenant_id_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);
