package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.audit.AuditRuntime
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.errors.Unauthenticated
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.transaction.support.TransactionTemplate
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneOffset

/** 고객 앱 사용자 한 명 — 사용자 표는 고객 것이라 키트는 이 창구로만 본다. */
class AuthUser(val id: String, val username: String, val email: String = "", val active: Boolean = true)

/** 세션 로그인·소셜·재설정이 사용자 표를 보는 포트(고객 앱이 구현한다). 비밀번호 해시 비교·저장도 고객 쪽이다. */
interface UserDirectory : AuthUsers {
    fun byId(id: String): AuthUser?

    fun byUsername(username: String): AuthUser?

    /** 대소문자 무시 이메일 일치(활성 여부는 부르는 쪽이 본다). */
    fun byEmail(email: String): List<AuthUser>

    fun checkPassword(userId: String, password: String): Boolean

    /** 쓸 수 있는 비밀번호가 있는가(소셜 전용 계정은 거짓). */
    fun hasUsablePassword(userId: String): Boolean

    /**
     * 비밀번호가 바뀌면 달라지는 값 — 저장된 비밀번호 해시(또는 그 버전) 그대로. 키트가 서버 비밀로 다시 해시해 세션에 두고(Django 의 세션 인증 해시와 같은 뜻),
     * 읽을 때 대조해 비밀번호를 바꾸거나 재설정한 뒤의 옛 세션을 끊는다. 비밀번호가 없는 계정은 빈 문자열.
     */
    fun passwordFingerprint(userId: String): String

    /** 새 비밀번호를 정한다. 규칙에 안 맞으면 [InvalidArgs]`(fields={password: […]})` 를 던진다. */
    fun setPassword(userId: String, password: String)

    override fun isActive(userId: String): Boolean = byId(userId)?.active == true
}

/** 브라우저 세션 한 칸 — 키트는 값 몇 개와 「누가 로그인했나」만 본다. 스타터가 `HttpSession` 으로 구현한다. */
interface AuthSession {
    operator fun get(key: String): Any?

    operator fun set(key: String, value: Any?)

    fun remove(key: String): Any?

    /** 지금 로그인한 사용자(없으면 null). */
    val userId: String?

    /** 로그인 — 세션 ID 를 새로 발급하고 [userId] 를 둔다. */
    fun signIn(userId: String)

    /** 로그아웃 — 세션을 지우고 새 빈 세션. */
    fun signOut()
}

enum class LoginStep(val wire: String) { OK("ok"), TOTP_REQUIRED("totp_required") }

/**
 * 세션 로그인 서비스(`spec/modules/auth.md` 「세션 로그인」).
 * 비밀번호 → (TOTP 가 켜졌으면) 코드 → 로그인. 같은 아이디 실패가 창(15분) 안에 5회면 맞는 비밀번호도 `login_locked`.
 * 최근 인증: 로그인·재인증 시각을 세션에 두고 민감 동작이 10분 안인지 본다.
 */
class SessionLogin(
    private val jdbc: JdbcTemplate,
    private val tx: TransactionTemplate,
    private val secrets: AuthSecrets,
    private val users: UserDirectory,
    private val settings: () -> AuthSettings,
    private val mailer: ResetMailer = ResetMailer { _, _, _ -> },
    private val onPasswordChanged: (String) -> Unit = {},
) {
    private fun now(): Instant = KitClock.now()

    private fun at(instant: Instant) = OffsetDateTime.ofInstant(instant, ZoneOffset.UTC)

    private fun ts(): Double = now().toEpochMilli() / 1000.0

    private fun lockKey(username: String) = secrets.hash("login:" + username.trim().lowercase())

    private fun auditMeta(username: String): Map<String, Any?> = when (settings().loginIdInAudit) {
        "raw" -> mapOf("username" to username.take(150))
        "hash" -> mapOf("username_hash" to secrets.hash("audit-login:" + username.trim().lowercase()))
        else -> emptyMap()
    }

    private fun <E : KitException> refuse(error: E, action: String, reason: String, meta: Map<String, Any?> = emptyMap()): E =
        AuditRuntime.recorder?.refuse(error, action, reason, meta = meta) ?: error

    private fun failed(username: String, reason: String): InvalidCredentials {
        jdbc.update("INSERT INTO kit_auth_loginfailure (\"key\", at) VALUES (?, ?)", lockKey(username), at(now()))
        return refuse(InvalidCredentials("아이디 또는 비밀번호가 맞지 않다"), "auth.login.failed", reason, auditMeta(username))
    }

    private fun checkLock(username: String) {
        val conf = settings()
        val since = at(now().minusSeconds(conf.lockWindow))
        val count = jdbc.queryForObject("SELECT COUNT(*) FROM kit_auth_loginfailure WHERE \"key\" = ? AND at > ?", Long::class.java, lockKey(username), since) ?: 0L
        if (count >= conf.lockFailures) throw refuse(LoginLocked("실패가 많아 잠시 로그인할 수 없다"), "auth.login.failed", "locked", auditMeta(username))
    }

    /** 로그인을 끝낸다 — 세션 ID 재발급·최근 인증·`auth.login.succeeded`. 소셜도 이 길. */
    fun completeLogin(session: AuthSession, user: AuthUser, username: String? = null, method: String = "password") {
        if (username != null) jdbc.update("DELETE FROM kit_auth_loginfailure WHERE \"key\" = ?", lockKey(username))
        session.remove(PENDING)
        session.signIn(user.id)
        session[PASSWORD_MARK] = passwordMark(user.id)
        markRecentAuth(session)
        AuditRuntime.recorder?.recordChange("auth.login.succeeded", "user", user.id, meta = mapOf("method" to method), tenantId = null)
    }

    /** 확인된 TOTP 기기가 있는가. */
    fun hasTotp(userId: String): Boolean = totpConfirmed(userId)

    private fun totpConfirmed(userId: String): Boolean =
        jdbc.queryForObject("SELECT COUNT(*) FROM kit_auth_totpdevice WHERE user_id = ? AND confirmed = TRUE", Long::class.java, userId) != 0L

    /** 비밀번호 단계. TOTP 가 켜진 사용자는 세션에 대기 표시만 남기고 [LoginStep.TOTP_REQUIRED]. */
    fun loginPassword(session: AuthSession, username: String, password: String): LoginStep {
        checkLock(username)
        val user = users.byUsername(username)?.takeIf { it.active && users.checkPassword(it.id, password) } ?: throw failed(username, "bad_password")
        return beginLogin(session, user, username)
    }

    /** 첫 요소(비밀번호·소셜)를 통과한 사용자. TOTP 가 켜졌으면 세션에 대기 표시만 남긴다. */
    fun beginLogin(session: AuthSession, user: AuthUser, username: String? = null, method: String = "password"): LoginStep {
        if (totpConfirmed(user.id)) {
            session[PENDING] = mapOf("user" to user.id, "username" to (username ?: user.username), "method" to method, "at" to ts())
            return LoginStep.TOTP_REQUIRED
        }
        completeLogin(session, user, username, method)
        return LoginStep.OK
    }

    fun loginTotp(session: AuthSession, code: String) {
        val pending = session[PENDING] as? Map<*, *> ?: throw InvalidCredentials("비밀번호 단계를 먼저 거친다")
        val username = pending["username"] as String
        if (ts() - (pending["at"] as Double) > settings().totpPendingTtl) {
            session.remove(PENDING)
            throw InvalidCredentials("비밀번호 단계를 먼저 거친다")
        }
        checkLock(username)
        val user = users.byId(pending["user"] as String)?.takeIf { it.active }
        if (user == null || !useTotp(user.id, code)) throw failed(username, "bad_totp")
        completeLogin(session, user, username, pending["method"] as? String ?: "password")
    }

    private class Device(val id: Long, val confirmed: Boolean, val lastStep: Long, val secret: String)

    private fun useTotp(userId: String, code: String): Boolean = tx.execute {
        val device = jdbc.query(
            "SELECT id, confirmed, last_step, secret_encrypted FROM kit_auth_totpdevice WHERE user_id = ? FOR UPDATE",
            { rs, _ -> Device(rs.getLong(1), rs.getBoolean(2), rs.getLong(3), rs.getString(4)) }, userId,
        ).firstOrNull()
        val step = if (device == null || !device.confirmed) null else Totp.match(Totp.fromBase32(String(secrets.decrypt(device.secret))), code, now().epochSecond, device.lastStep)
        if (device != null && step != null) jdbc.update("UPDATE kit_auth_totpdevice SET last_step = ? WHERE id = ?", step, device.id)
        step != null
    } == true

    /** 세션에 두는 비밀번호 기반 표지 — 비밀번호가 바뀌면 달라진다. */
    private fun passwordMark(userId: String): String = secrets.hash("session:$userId:" + users.passwordFingerprint(userId))

    /**
     * 세션이 가리키는 로그인 사용자 — 사용자가 없거나 비활성이거나 비밀번호 표지가 다르면(비밀번호 변경·재설정 뒤의 옛 세션) 세션을 끝내고 null.
     * 세션을 읽는 모든 입구(스타터의 `KitSessionUser`·인가 화면 포함)가 이 한 길을 지난다.
     */
    fun sessionUser(session: AuthSession): AuthUser? {
        val id = session.userId ?: return null
        val user = users.byId(id)
        val mark = session[PASSWORD_MARK] as? String
        if (user == null || !user.active || mark == null || !java.security.MessageDigest.isEqual(mark.toByteArray(), passwordMark(id).toByteArray())) {
            session.signOut()
            return null
        }
        return user
    }

    fun signedInUser(session: AuthSession): AuthUser = sessionUser(session) ?: throw Unauthenticated("로그인이 필요하다")

    fun logout(session: AuthSession) = session.signOut()

    // --- 최근 인증 ---

    fun markRecentAuth(session: AuthSession) {
        session[AUTH_AT] = ts()
    }

    fun hasRecentAuth(session: AuthSession): Boolean {
        if (sessionUser(session) == null) return false // 끝난 세션의 최근 인증 표지는 쓰지 못한다
        val at = session[AUTH_AT] as? Double ?: return false
        return ts() - at in 0.0..settings().recentAuth.toDouble()
    }

    /** 민감 동작(계정 연결·해제·비밀번호 변경·TOTP 끄기) 앞에. 최근 인증이 없으면 401 `reauth_required`. */
    fun requireRecentAuth(session: AuthSession) {
        if (!hasRecentAuth(session)) throw ReauthRequired("최근 인증이 필요하다 — 다시 인증한다")
    }

    fun reauthenticate(session: AuthSession, password: String, code: String?) {
        val user = signedInUser(session)
        checkLock(user.username)
        if (!users.checkPassword(user.id, password)) throw failed(user.username, "bad_password")
        if (totpConfirmed(user.id) && (code == null || !useTotp(user.id, code))) throw failed(user.username, "bad_totp")
        markRecentAuth(session)
    }

    // --- 비밀번호 ---

    private fun setPassword(userId: String, password: String) {
        users.setPassword(userId, password)
        revokeRefreshFamilies(userId)
        onPasswordChanged(userId)
    }

    /** 그 사용자의 살아 있는 리프레시 패밀리를 모두 폐기하고 감사에 한 건 남긴다. */
    fun revokeRefreshFamilies(userId: String): Int {
        val count = jdbc.update(
            "UPDATE kit_auth_refreshtokenfamily SET revoked_at = ?, revoke_reason = 'password_changed' WHERE user_id = ? AND revoked_at IS NULL",
            at(now()), userId,
        )
        if (count > 0) {
            AuditRuntime.recorder?.recordChange("auth.refresh.revoked", "user", userId, meta = mapOf("reason" to "password_changed", "families" to count), tenantId = null)
        }
        return count
    }

    /** 로그인한 사용자의 비밀번호 변경. 최근 인증 필요. */
    fun changePassword(session: AuthSession, password: String) {
        requireRecentAuth(session)
        val user = signedInUser(session)
        setPassword(user.id, password)
        session[PASSWORD_MARK] = passwordMark(user.id) // 현재 세션은 새 표지로 이어진다 — 다른 세션은 옛 표지라 거부된다
        AuditRuntime.recorder?.recordChange("auth.password.changed", "user", user.id, tenantId = null)
    }

    /** 재설정 메일. 계정이 있든 없든 호출자는 같은 응답을 낸다(여기서는 조용히 끝난다). */
    fun requestPasswordReset(email: String) {
        val conf = settings()
        for (user in users.byEmail(email.trim()).filter { it.active }) {
            val token = secrets.newSecret()
            jdbc.update(
                "INSERT INTO kit_auth_passwordresettoken (user_id, token_hash, expires_at) VALUES (?, ?, ?)",
                user.id, secrets.hash("reset:$token"), at(now().plusSeconds(conf.resetTtl)),
            )
            mailer.send(user, "${conf.resetUrl}?token=$token", (conf.resetTtl / 60).toInt())
        }
    }

    /** 링크 토큰(30분·1회)으로 새 비밀번호. 그 사용자의 리프레시 패밀리가 끊긴다. */
    fun confirmPasswordReset(token: String, password: String) {
        tx.executeWithoutResult {
            val row = jdbc.query(
                "SELECT id, user_id, expires_at FROM kit_auth_passwordresettoken WHERE token_hash = ? AND used_at IS NULL FOR UPDATE",
                { rs, _ -> Triple(rs.getLong(1), rs.getString(2), rs.getObject(3, OffsetDateTime::class.java).toInstant()) }, secrets.hash("reset:$token"),
            ).firstOrNull()
            val user = row?.let { users.byId(it.second) }
            if (row == null || !row.third.isAfter(now()) || user == null || !user.active) throw InvalidResetToken("링크가 틀렸거나 지났다")
            setPassword(row.second, password)
            jdbc.update("UPDATE kit_auth_passwordresettoken SET used_at = ? WHERE user_id = ? AND used_at IS NULL", at(now()), row.second)
            AuditRuntime.recorder?.recordChange("auth.password.reset", "user", row.second, tenantId = null)
        }
    }

    // --- TOTP 켜기·끄기 ---

    class TotpSetup(val secret: String, val uri: String)

    /**
     * 새 공유 비밀(확인 전). 최근 인증 필요. 확인해야 로그인에 쓰인다.
     * 확인된 기기를 덮으면 그 순간 TOTP 가 꺼지므로 `auth.totp.disabled`(reason=reset)로 남긴다.
     */
    fun totpSetup(session: AuthSession): TotpSetup {
        requireRecentAuth(session)
        val user = signedInUser(session)
        val secret = Totp.base32(Totp.newSecret())
        val encrypted = secrets.encrypt(secret.toByteArray())
        tx.executeWithoutResult {
            val old = jdbc.query("SELECT id, confirmed FROM kit_auth_totpdevice WHERE user_id = ? FOR UPDATE", { rs, _ -> rs.getLong(1) to rs.getBoolean(2) }, user.id).firstOrNull()
            if (old == null) {
                jdbc.update("INSERT INTO kit_auth_totpdevice (user_id, secret_encrypted, confirmed, last_step) VALUES (?, ?, FALSE, -1)", user.id, encrypted)
            } else {
                jdbc.update("UPDATE kit_auth_totpdevice SET secret_encrypted = ?, confirmed = FALSE, last_step = -1 WHERE id = ?", encrypted, old.first)
                if (old.second) AuditRuntime.recorder?.recordChange("auth.totp.disabled", "user", user.id, meta = mapOf("reason" to "reset"), tenantId = null)
            }
        }
        return TotpSetup(secret, Totp.otpauthUri(settings().totpIssuer, user.username, secret))
    }

    fun totpConfirm(session: AuthSession, code: String) {
        val user = signedInUser(session)
        tx.executeWithoutResult {
            val device = jdbc.query(
                "SELECT id, last_step, secret_encrypted FROM kit_auth_totpdevice WHERE user_id = ? FOR UPDATE",
                { rs, _ -> Triple(rs.getLong(1), rs.getLong(2), rs.getString(3)) }, user.id,
            ).firstOrNull()
            val step = device?.let { Totp.match(Totp.fromBase32(String(secrets.decrypt(it.third))), code, now().epochSecond, it.second) }
            if (device == null || step == null) throw InvalidArgs("코드가 맞지 않다", fields = mapOf("code" to listOf("invalid")))
            jdbc.update("UPDATE kit_auth_totpdevice SET confirmed = TRUE, last_step = ? WHERE id = ?", step, device.first)
        }
        AuditRuntime.recorder?.recordChange("auth.totp.enabled", "user", user.id, tenantId = null)
    }

    fun totpDisable(session: AuthSession) {
        requireRecentAuth(session)
        val user = signedInUser(session)
        jdbc.update("DELETE FROM kit_auth_totpdevice WHERE user_id = ?", user.id)
        AuditRuntime.recorder?.recordChange("auth.totp.disabled", "user", user.id, tenantId = null)
    }

    companion object {
        const val AUTH_AT = "kit_auth_at"
        const val PENDING = "kit_auth_pending"
        const val PASSWORD_MARK = "kit_auth_pwd"
    }
}

/** 재설정 링크 메일 — 고객 앱의 메일 길(알림 모듈 또는 SMTP)에 맞춘다. */
fun interface ResetMailer {
    fun send(user: AuthUser, link: String, minutes: Int)
}
