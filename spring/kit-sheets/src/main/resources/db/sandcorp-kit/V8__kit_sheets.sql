-- 엑셀 가져오기 표(kit_sheets). `spec/schema/tables.json` 과 열·유일·외래키·색인이 같다(SchemaContractTest).

CREATE TABLE kit_sheets_importjob (
    id VARCHAR(26) NOT NULL,
    claims INTEGER NOT NULL,
    commit_mode VARCHAR(16) NOT NULL,
    committed_at TIMESTAMP WITH TIME ZONE,
    committed_hash VARCHAR(64),
    content BYTEA NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    created_by VARCHAR(300) NOT NULL,
    error TEXT NOT NULL,
    errors TEXT NOT NULL,
    file_hash VARCHAR(64) NOT NULL,
    file_name VARCHAR(255) NOT NULL,
    invalid INTEGER NOT NULL,
    locked_until TIMESTAMP WITH TIME ZONE,
    purged_at TIMESTAMP WITH TIME ZONE,
    spec_key VARCHAR(100) NOT NULL,
    status VARCHAR(16) NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    total INTEGER NOT NULL,
    valid INTEGER NOT NULL,
    CONSTRAINT kit_sheets_importjob_pk PRIMARY KEY (id),
    CONSTRAINT kit_sheets_import_once UNIQUE (committed_hash, tenant_id),
    CONSTRAINT kit_sheets_importjob_tenant_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE INDEX kit_sheets_import_created ON kit_sheets_importjob (created_at);
