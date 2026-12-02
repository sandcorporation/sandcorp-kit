-- 예제 앱(고객 앱 역할)의 사용자 표 — 키트는 사용자 표를 모르고 UserDirectory 창구로만 본다.
CREATE TABLE app_user (
    id VARCHAR(64) NOT NULL,
    username VARCHAR(150) NOT NULL,
    email VARCHAR(254) NOT NULL,
    password_hash VARCHAR(255),
    active BOOLEAN NOT NULL,
    CONSTRAINT app_user_pk PRIMARY KEY (id),
    CONSTRAINT app_user_username_u UNIQUE (username)
);
