package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.core.clock.KitClock
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.transaction.support.TransactionTemplate
import java.security.KeyFactory
import java.security.KeyPair
import java.security.PrivateKey
import java.security.spec.PKCS8EncodedKeySpec
import java.time.OffsetDateTime
import java.time.ZoneOffset

class SigningKeyRow(val kid: String, val alg: String, val privateEncrypted: String, val publicJwk: Map<String, Any?>, val status: String)

/**
 * 서명 키(`kit_auth_signingkey`). 알고리즘마다 활성 키 하나(처음 발급할 때 없으면 만든다). `rotate` 는 옛 키를 `retired` 로 JWKS 에 남기고,
 * `revoke` 는 JWKS 에서 즉시 빼며 그 `kid` 로 서명한 토큰을 다음 요청부터 거부한다(키트 안 자원 서버는 [publicKey] 로 표를 바로 읽는다).
 * 개인키는 `KEY_ENCRYPTION_KEY` 로 암호화해 저장하고 밖으로 내보내는 API 가 없다.
 */
class SigningKeys(private val jdbc: JdbcTemplate, private val tx: TransactionTemplate, private val secrets: AuthSecrets) {
    private fun now() = OffsetDateTime.ofInstant(KitClock.now(), ZoneOffset.UTC)

    private fun row(rs: java.sql.ResultSet) = SigningKeyRow(
        rs.getString("kid"), rs.getString("alg"), rs.getString("private_key_encrypted"),
        @Suppress("UNCHECKED_CAST") (Jwt.MAPPER.readValue(rs.getString("public_jwk"), Map::class.java) as Map<String, Any?>), rs.getString("status"),
    )

    fun activeKey(alg: String): SigningKeyRow {
        jdbc.query("SELECT * FROM kit_auth_signingkey WHERE alg = ? AND status = 'active'", { rs, _ -> row(rs) }, alg).firstOrNull()?.let { return it }
        return tx.execute { generate(alg) }
    }

    /** 새 활성 키를 만들고 옛 활성 키는 `retired` 로. */
    fun rotate(alg: String): SigningKeyRow = tx.execute {
        jdbc.update("UPDATE kit_auth_signingkey SET status = 'retired' WHERE alg = ? AND status = 'active'", alg)
        generate(alg)
    }

    /** 시험·이관용 — 이미 있는 키 쌍을 활성으로 넣는다. */
    fun install(kid: String, alg: String, pair: KeyPair) {
        tx.executeWithoutResult {
            jdbc.update("UPDATE kit_auth_signingkey SET status = 'retired' WHERE alg = ? AND status = 'active'", alg)
            store(kid, alg, pair)
        }
    }

    private fun generate(alg: String): SigningKeyRow {
        val kid = "k-" + Jwt.b64(java.security.SecureRandom().generateSeed(9))
        return store(kid, alg, Jwt.newKeyPair(alg))
    }

    private fun store(kid: String, alg: String, pair: KeyPair): SigningKeyRow {
        val jwk = Jwt.jwk(kid, alg, pair.public)
        val encrypted = secrets.encrypt(pair.private.encoded)
        jdbc.update(
            "INSERT INTO kit_auth_signingkey (kid, alg, private_key_encrypted, public_jwk, status, created_at) VALUES (?, ?, ?, ?, 'active', ?)",
            kid, alg, encrypted, Jwt.MAPPER.writeValueAsString(jwk), now(),
        )
        return SigningKeyRow(kid, alg, encrypted, jwk, "active")
    }

    fun privateKey(row: SigningKeyRow): PrivateKey =
        KeyFactory.getInstance(if (row.alg == "RS256") "RSA" else "Ed25519").generatePrivate(PKCS8EncodedKeySpec(secrets.decrypt(row.privateEncrypted)))

    /** 회수하지 않은 키의 공개키(키트 안 자원 서버가 JWKS HTTP 없이 읽는다). */
    fun publicKey(kid: String): JwkKey? {
        val jwk = jdbc.query("SELECT public_jwk FROM kit_auth_signingkey WHERE kid = ? AND status <> 'revoked'", { rs, _ -> rs.getString(1) }, kid).firstOrNull() ?: return null
        return Jwt.usableKeys(mapOf("keys" to listOf(Jwt.MAPPER.readValue(jwk, Map::class.java)))).values.firstOrNull()
    }

    /** 공개키 집합(`revoked` 제외). */
    fun jwks(): Map<String, Any?> = mapOf(
        "keys" to jdbc.query("SELECT public_jwk FROM kit_auth_signingkey WHERE status <> 'revoked' ORDER BY id", { rs, _ -> Jwt.MAPPER.readValue(rs.getString(1), Map::class.java) }),
    )

    /** 유출 키 — JWKS 에서 즉시 빼고 그 `kid` 로 서명한 토큰을 거부한다. 있었으면 true. */
    fun revoke(kid: String): Boolean = tx.execute {
        val changed = jdbc.update("UPDATE kit_auth_signingkey SET status = 'revoked', revoked_at = ? WHERE kid = ? AND status <> 'revoked'", now(), kid)
        if (changed > 0) kr.co.sandcorp.kit.audit.AuditRuntime.recorder?.recordChange("auth.key.revoked", "kit_auth.signingkey", kid, meta = mapOf("kid" to kid))
        changed > 0
    }
}
