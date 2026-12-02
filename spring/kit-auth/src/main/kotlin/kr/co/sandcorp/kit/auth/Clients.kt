package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.audit.AuditRuntime
import kr.co.sandcorp.kit.core.clock.KitClock
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.security.crypto.password.PasswordEncoder
import org.springframework.transaction.support.TransactionTemplate
import java.sql.ResultSet
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneOffset

class OAuthClientRow(
    val id: Long,
    val clientId: String,
    val name: String,
    val secretHash: String,
    val type: String,
    val redirectUris: List<String>,
    val allowedScopes: List<String>,
    val metadataUrl: String,
    val metadataExpiresAt: Instant?,
    val firstParty: Boolean,
    val idTokenAlg: String,
    val active: Boolean,
) {
    val isPublic: Boolean get() = type == PUBLIC

    companion object {
        const val PUBLIC = "public"
        const val CONFIDENTIAL = "confidential"
    }
}

internal fun OffsetDateTime.toInstantOrNull(): Instant? = toInstant()

internal fun at(instant: Instant): OffsetDateTime = OffsetDateTime.ofInstant(instant, ZoneOffset.UTC)

internal fun jsonList(text: String): List<String> = Jwt.MAPPER.readValue(text, List::class.java).map { it.toString() }

/** OAuth 클라이언트(`kit_auth_oauthclient`) — 등록 클라이언트와 CIMD 클라이언트(`client_id` 가 https 주소). */
class Clients(
    private val jdbc: JdbcTemplate,
    private val tx: TransactionTemplate,
    private val settings: () -> AuthSettings,
    private val encoder: PasswordEncoder,
    private val cimd: () -> CimdFetcher?,
    private val grants: Grants,
) {
    private fun map(rs: ResultSet) = OAuthClientRow(
        rs.getLong("id"), rs.getString("client_id"), rs.getString("name"), rs.getString("secret_hash"), rs.getString("type"),
        jsonList(rs.getString("redirect_uris")), jsonList(rs.getString("allowed_scopes")), rs.getString("metadata_url"),
        rs.getObject("metadata_expires_at", OffsetDateTime::class.java)?.toInstant(), rs.getBoolean("first_party"),
        rs.getString("id_token_signed_response_alg"), rs.getBoolean("active"),
    )

    fun byId(id: Long): OAuthClientRow? = jdbc.query("SELECT * FROM kit_auth_oauthclient WHERE id = ?", { rs, _ -> map(rs) }, id).firstOrNull()

    private fun byClientId(clientId: String): OAuthClientRow? =
        jdbc.query("SELECT * FROM kit_auth_oauthclient WHERE client_id = ?", { rs, _ -> map(rs) }, clientId).firstOrNull()

    /** 켜진 클라이언트. `client_id` 가 https 주소이고 (행이 없거나 CIMD 행이면) 메타데이터 문서로 정한다. */
    fun find(clientId: String): OAuthClientRow? {
        val row = byClientId(clientId)?.takeIf { it.active }
        if (clientId.startsWith("https://") && (row == null || row.metadataUrl.isNotEmpty())) return fromMetadata(clientId)
        return row
    }

    fun checkSecret(row: OAuthClientRow, secret: String): Boolean = row.secretHash.isNotEmpty() && encoder.matches(secret, row.secretHash)

    fun create(
        clientId: String,
        redirectUris: List<String>,
        scopes: List<String> = emptyList(),
        confidential: Boolean = false,
        firstParty: Boolean = false,
        name: String = clientId,
        idTokenAlg: String = "RS256",
        secret: String? = null,
    ): OAuthClientRow = tx.execute {
        jdbc.update(
            "INSERT INTO kit_auth_oauthclient (client_id, name, secret_hash, type, redirect_uris, allowed_scopes, metadata_url, first_party, id_token_signed_response_alg, active, created_at) VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, TRUE, ?)",
            clientId, name, if (secret != null) encoder.encode(secret) else "", if (confidential) OAuthClientRow.CONFIDENTIAL else OAuthClientRow.PUBLIC,
            Jwt.MAPPER.writeValueAsString(redirectUris), Jwt.MAPPER.writeValueAsString(scopes), firstParty, idTokenAlg, at(KitClock.now()),
        )
        byClientId(clientId)!!
    }

    fun allowScopes(clientId: String, vararg scopes: String) {
        val row = byClientId(clientId) ?: return
        jdbc.update("UPDATE kit_auth_oauthclient SET allowed_scopes = ? WHERE id = ?", Jwt.MAPPER.writeValueAsString((row.allowedScopes + scopes).distinct()), row.id)
    }

    /** 클라이언트 끄기 — 그 클라이언트의 grant 를 모두 회수한다. */
    fun disable(clientId: String) {
        val row = byClientId(clientId) ?: return
        tx.executeWithoutResult {
            jdbc.update("UPDATE kit_auth_oauthclient SET active = FALSE WHERE id = ?", row.id)
            grants.revoke("client_disabled", clientPk = row.id)
        }
    }

    // --- CIMD ---

    private fun reject(url: String, reason: String): OAuthClientRow? {
        AuditRuntime.recorder?.recordSecurity("auth.cimd.rejected", reason, meta = mapOf("client_id" to url))
        return null
    }

    private fun fromMetadata(url: String): OAuthClientRow? {
        val cfg = settings()
        if (!cfg.cimd || url.length > 512) return null
        if (cfg.cimdAllow != null && url !in cfg.cimdAllow) return reject(url, "not_allowed")
        val row = byClientId(url)
        if (row != null && !row.active) return null
        val now = KitClock.now()
        if (row != null && row.metadataExpiresAt != null && row.metadataExpiresAt.isAfter(now)) return row
        val fetcher = cimd() ?: return null
        val metadata = try {
            fetcher.metadata(url)
        } catch (error: CimdRejected) {
            return reject(url, error.reason)
        }
        val expires = at(now.plusSeconds(metadata.maxAge.toLong()))
        val uris = Jwt.MAPPER.writeValueAsString(metadata.redirectUris)
        val scopes = Jwt.MAPPER.writeValueAsString(cfg.cimdScopes)
        if (row == null) {
            if (!roomForNewClient(now)) return reject(url, "capacity")
            jdbc.update(
                "INSERT INTO kit_auth_oauthclient (client_id, name, secret_hash, type, redirect_uris, allowed_scopes, metadata_url, metadata_expires_at, first_party, id_token_signed_response_alg, active, created_at) VALUES (?, ?, '', 'public', ?, ?, ?, ?, FALSE, 'RS256', TRUE, ?)",
                url, metadata.name, uris, scopes, url, expires, at(now),
            )
        } else {
            jdbc.update(
                "UPDATE kit_auth_oauthclient SET name = ?, type = 'public', secret_hash = '', redirect_uris = ?, metadata_url = ?, metadata_expires_at = ?, allowed_scopes = ? WHERE id = ?",
                metadata.name, uris, url, expires, scopes, row.id,
            )
        }
        return byClientId(url)
    }

    /** CIMD 행이 상한에 닿았으면 문서 캐시가 지났고 쓰이지 않은 행을 지운 뒤 다시 센다. */
    private fun roomForNewClient(now: Instant): Boolean {
        val limit = settings().cimdMaxClients
        fun count() = jdbc.queryForObject("SELECT COUNT(*) FROM kit_auth_oauthclient WHERE metadata_url <> ''", Int::class.java)!!
        if (count() < limit) return true
        jdbc.update(
            "DELETE FROM kit_auth_oauthclient WHERE metadata_url <> '' AND metadata_expires_at <= ? AND id NOT IN (SELECT client_id FROM kit_auth_consent) AND id NOT IN (SELECT client_id FROM kit_auth_refreshtokenfamily) AND id NOT IN (SELECT client_id FROM kit_auth_authorizationcode)",
            at(now),
        )
        return count() < limit
    }
}
