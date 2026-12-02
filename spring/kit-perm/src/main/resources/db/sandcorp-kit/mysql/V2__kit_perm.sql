-- 권한 표(kit_perm). 역할의 tenant_id 가 비면 전역 역할이다.

CREATE TABLE kit_perm_role (
    id BIGINT NOT NULL AUTO_INCREMENT,
    tenant_id VARCHAR(26),
    `key` VARCHAR(63) NOT NULL,
    name VARCHAR(200) NOT NULL,
    scopes LONGTEXT NOT NULL,
    `system` BOOLEAN NOT NULL,
    CONSTRAINT kit_perm_role_pk PRIMARY KEY (id),
    CONSTRAINT kit_perm_role_unique UNIQUE (tenant_id, `key`),
    CONSTRAINT kit_perm_role_tenant FOREIGN KEY (tenant_id) REFERENCES kit_core_tenant (id)
);

CREATE TABLE kit_perm_roleassignment (
    id BIGINT NOT NULL AUTO_INCREMENT,
    membership_id BIGINT NOT NULL,
    role_id BIGINT NOT NULL,
    granted_by_id VARCHAR(64),
    granted_at DATETIME(6) NOT NULL,
    CONSTRAINT kit_perm_roleassignment_pk PRIMARY KEY (id),
    CONSTRAINT kit_perm_assignment_unique UNIQUE (membership_id, role_id),
    CONSTRAINT kit_perm_roleassignment_membership FOREIGN KEY (membership_id) REFERENCES kit_core_membership (id),
    CONSTRAINT kit_perm_roleassignment_role FOREIGN KEY (role_id) REFERENCES kit_perm_role (id)
);
