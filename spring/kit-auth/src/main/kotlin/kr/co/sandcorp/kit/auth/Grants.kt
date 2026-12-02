package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.core.clock.KitClock
import org.springframework.dao.DuplicateKeyException
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.transaction.TransactionDefinition
import org.springframework.transaction.support.TransactionTemplate
import java.time.OffsetDateTime
import java.time.ZoneOffset

/**
 * grant 판(`GrantVersion(user, client, tenant, version)`). 발급([lock])과 회수([revoke])는 같은 행을 `SELECT … FOR UPDATE` 로 잠가 직렬화한다 —
 * 발급이 판을 읽은 뒤 회수가 올리면 그 토큰은 낮은 판이 된다. 시각 비교가 없어 같은 초의 발급·회수에도 빈틈이 없다.
 */
class Grants(private val jdbc: JdbcTemplate, private val tx: TransactionTemplate) {
    private val separate = TransactionTemplate(tx.transactionManager!!).apply { propagationBehavior = TransactionDefinition.PROPAGATION_REQUIRES_NEW }
    private val select = "SELECT version FROM kit_auth_grantversion WHERE user_id = ? AND client_id = ? AND tenant_id = ?"

    /** 발급 쪽: 판을 읽고 행을 잠근다(바깥 트랜잭션이 끝날 때까지). 행이 없으면 1 로 만든다. */
    fun lock(userId: String, clientPk: Long, tenantId: String): Long {
        jdbc.query("$select FOR UPDATE", { rs, _ -> rs.getLong(1) }, userId, clientPk, tenantId).firstOrNull()?.let { return it }
        try { // 만들기는 따로 커밋한다 — 동시에 만든 쪽의 유일 제약 위반이 바깥 트랜잭션을 망치지 않게
            separate.executeWithoutResult { jdbc.update("INSERT INTO kit_auth_grantversion (user_id, client_id, tenant_id, version) VALUES (?, ?, ?, 1)", userId, clientPk, tenantId) }
        } catch (_: DuplicateKeyException) {
        }
        return jdbc.queryForObject("$select FOR UPDATE", Long::class.java, userId, clientPk, tenantId)!!
    }

    /** 발급 코드에 새길 현재 판(행이 없으면 1). */
    fun current(userId: String, clientPk: Long, tenantId: String): Long =
        jdbc.query(select, { rs, _ -> rs.getLong(1) }, userId, clientPk, tenantId).firstOrNull() ?: 1L

    /** 조건에 맞는 grant 를 모두 회수한다 — 판 +1, 리프레시 패밀리 폐기. 회수한 판 행 수. */
    fun revoke(reason: String, userId: String? = null, clientPk: Long? = null, tenantId: String? = null): Int = tx.execute {
        val where = mutableListOf<String>()
        val args = mutableListOf<Any>()
        if (userId != null) { where += "user_id = ?"; args += userId }
        if (clientPk != null) { where += "client_id = ?"; args += clientPk }
        if (tenantId != null) { where += "tenant_id = ?"; args += tenantId }
        val clause = if (where.isEmpty()) "" else " WHERE " + where.joinToString(" AND ")
        val ids = jdbc.query("SELECT id FROM kit_auth_grantversion$clause ORDER BY id FOR UPDATE", { rs, _ -> rs.getLong(1) }, *args.toTypedArray())
        if (ids.isNotEmpty()) jdbc.update("UPDATE kit_auth_grantversion SET version = version + 1 WHERE id IN (${ids.joinToString(",")})")
        val familyClause = if (where.isEmpty()) "" else " AND " + where.joinToString(" AND ")
        jdbc.update(
            "UPDATE kit_auth_refreshtokenfamily SET revoked_at = ?, revoke_reason = ? WHERE revoked_at IS NULL$familyClause",
            OffsetDateTime.ofInstant(KitClock.now(), ZoneOffset.UTC), reason, *args.toTypedArray(),
        )
        ids.size
    }
}
