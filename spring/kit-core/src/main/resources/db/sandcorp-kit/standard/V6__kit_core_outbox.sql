-- Outbox·워커 박동 표. `spec/schema/tables.json` 과 열·유일·외래키·색인이 같다(SchemaContractTest).

CREATE TABLE kit_core_outbox (
    id VARCHAR(26) NOT NULL,
    tenant_id VARCHAR(26),
    topic VARCHAR(100) NOT NULL,
    payload TEXT NOT NULL,
    idempotency_key VARCHAR(200) NOT NULL,
    due_at TIMESTAMP WITH TIME ZONE NOT NULL,
    attempts INTEGER NOT NULL,
    max_attempts INTEGER NOT NULL,
    locked_until TIMESTAMP WITH TIME ZONE,
    lookup_first BOOLEAN NOT NULL,
    status VARCHAR(16) NOT NULL,
    last_error TEXT NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    finished_at TIMESTAMP WITH TIME ZONE,
    CONSTRAINT kit_core_outbox_pk PRIMARY KEY (id),
    CONSTRAINT kit_core_outbox_key UNIQUE (idempotency_key, topic),
    CONSTRAINT kit_core_outbox_tenant FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);
CREATE INDEX kit_core_outbox_due ON kit_core_outbox (due_at, status);

CREATE TABLE kit_core_workerheartbeat (
    worker_id VARCHAR(100) NOT NULL,
    at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT kit_core_workerheartbeat_pk PRIMARY KEY (worker_id)
);
