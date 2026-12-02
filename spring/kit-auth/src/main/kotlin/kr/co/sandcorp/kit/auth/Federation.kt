package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.core.clock.KitClock
import org.springframework.dao.DuplicateKeyException
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.transaction.support.TransactionTemplate

class FederatedClientRow(val id: Long, val iss: String, val clientId: String, val name: String, val active: Boolean)

/**
 * 연합 주체 — 외부 발급자의 사람·클라이언트 토큰을 키트의 사용자·클라이언트로 잇는다(`spec/modules/auth.md` 「주체」).
 * 사람: `(iss, sub)` → 사용자(없으면 가입 정책 훅 → `unmapped_subject`, 비활성이면 `inactive_user`). 외부 식별자는 글자 그대로 비교한다.
 * 클라이언트: `(iss, client_id)` 가 등록돼 있고 켜져 있어야 한다(`unknown_client`), 스코프는 그 테넌트의 역할 배정이 정한다.
 * 거부는 [TokenRejected] — 호출하는 경계가 401 `invalid_token` 과 보안 기록 `auth.token.rejected` 로 바꾼다.
 */
class Federation(
    private val jdbc: JdbcTemplate,
    private val tx: TransactionTemplate,
    private val users: UserDirectory,
    /** `ON_FIRST_FEDERATED_LOGIN(access) -> userId?` — 멱등이어야 한다(같은 `access` 에 같은 사용자). */
    private val firstLogin: ((AccessToken) -> String?)? = null,
) {
    private fun mappedUser(iss: String, sub: String): String? =
        jdbc.query("SELECT user_id FROM kit_auth_federatedsubject WHERE iss = ? AND sub = ?", { rs, _ -> rs.getString(1) }, iss, sub).firstOrNull()

    /** 사람 토큰의 사용자. */
    fun userFor(access: AccessToken): AuthUser {
        val iss = access.issuer.iss
        var userId = mappedUser(iss, access.sub)
        if (userId == null) {
            val hooked = firstLogin?.invoke(access) ?: throw TokenRejected("unmapped_subject")
            userId = connect(iss, access.sub, hooked)
        }
        return users.byId(userId)?.takeIf { it.active } ?: throw TokenRejected("inactive_user")
    }

    /** 행을 만든다. 유일 제약 위반이면(경합) 다시 읽어 같은 사용자일 때만 쓴다. */
    private fun connect(iss: String, sub: String, hooked: String): String {
        try {
            tx.executeWithoutResult {
                jdbc.update("INSERT INTO kit_auth_federatedsubject (iss, sub, user_id, created_at) VALUES (?, ?, ?, ?)", iss, sub, hooked, at(KitClock.now()))
            }
            return hooked
        } catch (_: DuplicateKeyException) {
            val winner = tx.execute { jdbc.query("SELECT user_id FROM kit_auth_federatedsubject WHERE iss = ? AND sub = ? FOR UPDATE", { rs, _ -> rs.getString(1) }, iss, sub).firstOrNull() }
                ?: throw IllegalStateException("(iss, sub) 유일 제약이 아닌 이유로 연합 주체를 만들지 못했다")
            if (winner != hooked) throw TokenRejected("unmapped_subject") // 이긴 쪽 사용자로 처리하지 않는다
            return winner
        }
    }

    /** 클라이언트 토큰의 등록 클라이언트. */
    fun clientFor(access: AccessToken): FederatedClientRow =
        jdbc.query(
            "SELECT id, iss, client_id, name, active FROM kit_auth_federatedclient WHERE iss = ? AND client_id = ?",
            { rs, _ -> FederatedClientRow(rs.getLong(1), rs.getString(2), rs.getString(3), rs.getString(4), rs.getBoolean(5)) },
            access.issuer.iss, access.clientId,
        ).firstOrNull()?.takeIf { it.active } ?: throw TokenRejected("unknown_client")

    /** 그 테넌트에서 클라이언트에 배정된 역할 스코프(패턴)의 합 — 배정이 없으면 빈 집합. */
    fun clientRoleScopes(client: FederatedClientRow, tenantId: String): Set<String> =
        jdbc.query(
            "SELECT r.scopes FROM kit_auth_clientroleassignment a JOIN kit_perm_role r ON r.id = a.role_id WHERE a.client_id = ? AND a.tenant_id = ?",
            { rs, _ -> jsonList(rs.getString(1)) }, client.id, tenantId,
        ).flatten().toSet()

    // --- 관리(등록·배정) ---

    fun registerClient(iss: String, clientId: String, name: String = clientId, active: Boolean = true): FederatedClientRow {
        jdbc.update("INSERT INTO kit_auth_federatedclient (iss, client_id, name, active) VALUES (?, ?, ?, ?)", iss, clientId, name, active)
        return jdbc.query(
            "SELECT id, iss, client_id, name, active FROM kit_auth_federatedclient WHERE iss = ? AND client_id = ?",
            { rs, _ -> FederatedClientRow(rs.getLong(1), rs.getString(2), rs.getString(3), rs.getString(4), rs.getBoolean(5)) }, iss, clientId,
        ).first()
    }

    fun setActive(client: FederatedClientRow, active: Boolean) {
        jdbc.update("UPDATE kit_auth_federatedclient SET active = ? WHERE id = ?", active, client.id)
    }

    /** 클라이언트에 그 테넌트의 역할(`kit_perm_role.key`)을 배정한다. 이미 있으면 그대로. */
    fun assignRole(client: FederatedClientRow, tenantId: String, roleKey: String) {
        val role = jdbc.query(
            "SELECT id FROM kit_perm_role WHERE \"key\" = ? AND (tenant_id = ? OR tenant_id IS NULL) ORDER BY CASE WHEN tenant_id IS NULL THEN 1 ELSE 0 END",
            { rs, _ -> rs.getLong(1) }, roleKey, tenantId,
        ).firstOrNull() ?: throw IllegalArgumentException("역할이 없다: $roleKey")
        val exists = jdbc.queryForObject("SELECT COUNT(*) FROM kit_auth_clientroleassignment WHERE client_id = ? AND role_id = ? AND tenant_id = ?", Long::class.java, client.id, role, tenantId) != 0L
        if (!exists) {
            jdbc.update("INSERT INTO kit_auth_clientroleassignment (client_id, role_id, tenant_id, granted_at) VALUES (?, ?, ?, ?)", client.id, role, tenantId, at(KitClock.now()))
        }
    }
}
