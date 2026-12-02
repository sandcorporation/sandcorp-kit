-- 인증 표(kit_auth). 사용자 칸(user_id)은 고객 사용자 표를 가리키는 문자열이라 외래키가 없다. `spec/schema/tables.json` 과 열·유일·외래키·색인이 같다(SchemaContractTest).

CREATE TABLE kit_auth_oauthclient (
    id BIGINT NOT NULL AUTO_INCREMENT,
    active BOOLEAN NOT NULL,
    allowed_scopes LONGTEXT NOT NULL,
    client_id VARCHAR(512) NOT NULL,
    created_at DATETIME(6) NOT NULL,
    first_party BOOLEAN NOT NULL,
    id_token_signed_response_alg VARCHAR(16) NOT NULL,
    metadata_expires_at DATETIME(6),
    metadata_url VARCHAR(512) NOT NULL,
    name VARCHAR(255) NOT NULL,
    redirect_uris LONGTEXT NOT NULL,
    secret_hash VARCHAR(255) NOT NULL,
    type VARCHAR(16) NOT NULL,
    CONSTRAINT kit_auth_oauthclient_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_oauthclient_u1 UNIQUE (client_id)
);

CREATE TABLE kit_auth_authorizationcode (
    id BIGINT NOT NULL AUTO_INCREMENT,
    auth_time BIGINT NOT NULL,
    client_id BIGINT NOT NULL,
    code_challenge VARCHAR(128) NOT NULL,
    code_hash VARCHAR(64) NOT NULL,
    expires_at DATETIME(6) NOT NULL,
    grant_version BIGINT NOT NULL,
    nonce VARCHAR(255) NOT NULL,
    redirect_uri VARCHAR(1024) NOT NULL,
    resource VARCHAR(512) NOT NULL,
    scope LONGTEXT NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    used_at DATETIME(6),
    user_id VARCHAR(64) NOT NULL,
    CONSTRAINT kit_auth_authorizationcode_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_authorizationcode_u1 UNIQUE (code_hash),
    CONSTRAINT kit_auth_authorizationcode_client_id_fk FOREIGN KEY (client_id) REFERENCES kit_auth_oauthclient (id),
    CONSTRAINT kit_auth_authorizationcode_tenant_id_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_auth_federatedclient (
    id BIGINT NOT NULL AUTO_INCREMENT,
    active BOOLEAN NOT NULL,
    client_id VARCHAR(255) NOT NULL,
    iss VARCHAR(255) NOT NULL,
    name VARCHAR(255) NOT NULL,
    CONSTRAINT kit_auth_federatedclient_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_federatedclient_u1 UNIQUE (client_id, iss)
);

CREATE TABLE kit_auth_clientroleassignment (
    id BIGINT NOT NULL AUTO_INCREMENT,
    client_id BIGINT NOT NULL,
    granted_at DATETIME(6) NOT NULL,
    role_id BIGINT NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    CONSTRAINT kit_auth_clientroleassignment_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_clientroleassignment_u1 UNIQUE (client_id, role_id, tenant_id),
    CONSTRAINT kit_auth_clientroleassignment_client_id_fk FOREIGN KEY (client_id) REFERENCES kit_auth_federatedclient (id),
    CONSTRAINT kit_auth_clientroleassignment_role_id_fk FOREIGN KEY (role_id) REFERENCES kit_perm_role (id),
    CONSTRAINT kit_auth_clientroleassignment_tenant_id_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_auth_consent (
    id BIGINT NOT NULL AUTO_INCREMENT,
    client_id BIGINT NOT NULL,
    granted_at DATETIME(6) NOT NULL,
    revoked_at DATETIME(6),
    scopes LONGTEXT NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    CONSTRAINT kit_auth_consent_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_consent_u1 UNIQUE (client_id, tenant_id, user_id),
    CONSTRAINT kit_auth_consent_client_id_fk FOREIGN KEY (client_id) REFERENCES kit_auth_oauthclient (id),
    CONSTRAINT kit_auth_consent_tenant_id_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_auth_externalidentity (
    id BIGINT NOT NULL AUTO_INCREMENT,
    display_name VARCHAR(255) NOT NULL,
    email VARCHAR(254) NOT NULL,
    email_verified BOOLEAN NOT NULL,
    linked_at DATETIME(6) NOT NULL,
    provider VARCHAR(32) NOT NULL,
    provider_sub VARCHAR(255) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    CONSTRAINT kit_auth_externalidentity_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_externalidentity_u1 UNIQUE (provider, provider_sub)
);

CREATE TABLE kit_auth_federatedsubject (
    id BIGINT NOT NULL AUTO_INCREMENT,
    created_at DATETIME(6) NOT NULL,
    iss VARCHAR(255) NOT NULL,
    sub VARCHAR(255) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    CONSTRAINT kit_auth_federatedsubject_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_federatedsubject_u1 UNIQUE (iss, sub)
);

CREATE TABLE kit_auth_grantversion (
    id BIGINT NOT NULL AUTO_INCREMENT,
    client_id BIGINT NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    version BIGINT NOT NULL,
    CONSTRAINT kit_auth_grantversion_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_grantversion_u1 UNIQUE (client_id, tenant_id, user_id),
    CONSTRAINT kit_auth_grantversion_client_id_fk FOREIGN KEY (client_id) REFERENCES kit_auth_oauthclient (id),
    CONSTRAINT kit_auth_grantversion_tenant_id_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_auth_loginfailure (
    id BIGINT NOT NULL AUTO_INCREMENT,
    at DATETIME(6) NOT NULL,
    `key` VARCHAR(64) NOT NULL,
    CONSTRAINT kit_auth_loginfailure_pk PRIMARY KEY (id)
);

CREATE TABLE kit_auth_passwordresettoken (
    id BIGINT NOT NULL AUTO_INCREMENT,
    expires_at DATETIME(6) NOT NULL,
    token_hash VARCHAR(64) NOT NULL,
    used_at DATETIME(6),
    user_id VARCHAR(64) NOT NULL,
    CONSTRAINT kit_auth_passwordresettoken_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_passwordresettoken_u1 UNIQUE (token_hash)
);

CREATE TABLE kit_auth_refreshtokenfamily (
    id BIGINT NOT NULL AUTO_INCREMENT,
    auth_time BIGINT NOT NULL,
    client_id BIGINT NOT NULL,
    created_at DATETIME(6) NOT NULL,
    resource VARCHAR(512) NOT NULL,
    revoke_reason VARCHAR(32) NOT NULL,
    revoked_at DATETIME(6),
    scope LONGTEXT NOT NULL,
    tenant_id VARCHAR(26) NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    CONSTRAINT kit_auth_refreshtokenfamily_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_refreshtokenfamily_client_id_fk FOREIGN KEY (client_id) REFERENCES kit_auth_oauthclient (id),
    CONSTRAINT kit_auth_refreshtokenfamily_tenant_id_fk FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_auth_refreshtoken (
    id BIGINT NOT NULL AUTO_INCREMENT,
    expires_at DATETIME(6) NOT NULL,
    family_id BIGINT NOT NULL,
    token_hash VARCHAR(64) NOT NULL,
    used_at DATETIME(6),
    CONSTRAINT kit_auth_refreshtoken_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_refreshtoken_u1 UNIQUE (token_hash),
    CONSTRAINT kit_auth_refreshtoken_family_id_fk FOREIGN KEY (family_id) REFERENCES kit_auth_refreshtokenfamily (id)
);

CREATE TABLE kit_auth_signingkey (
    id BIGINT NOT NULL AUTO_INCREMENT,
    alg VARCHAR(16) NOT NULL,
    created_at DATETIME(6) NOT NULL,
    kid VARCHAR(64) NOT NULL,
    private_key_encrypted LONGTEXT NOT NULL,
    public_jwk LONGTEXT NOT NULL,
    revoked_at DATETIME(6),
    status VARCHAR(16) NOT NULL,
    CONSTRAINT kit_auth_signingkey_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_signingkey_u1 UNIQUE (kid)
);

CREATE TABLE kit_auth_totpdevice (
    id BIGINT NOT NULL AUTO_INCREMENT,
    confirmed BOOLEAN NOT NULL,
    last_step BIGINT NOT NULL,
    secret_encrypted LONGTEXT NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    CONSTRAINT kit_auth_totpdevice_pk PRIMARY KEY (id),
    CONSTRAINT kit_auth_totpdevice_u1 UNIQUE (user_id)
);
