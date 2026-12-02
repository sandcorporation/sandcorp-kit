-- MCP 표(kit_mcp). `spec/schema/tables.json` 과 열·유일·외래키·색인이 같다(SchemaContractTest).

CREATE TABLE kit_mcp_usedconfirmtoken (
    jti VARCHAR(32) NOT NULL,
    used_at TIMESTAMP WITH TIME ZONE NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    CONSTRAINT kit_mcp_usedconfirmtoken_pk PRIMARY KEY (jti)
);
