CREATE TABLE kit_testapp_doc (
    id VARCHAR(26) NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    owner VARCHAR(64) NOT NULL,
    CONSTRAINT kit_testapp_doc_pk PRIMARY KEY (id),
    CONSTRAINT kit_testapp_doc_tenant FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);
