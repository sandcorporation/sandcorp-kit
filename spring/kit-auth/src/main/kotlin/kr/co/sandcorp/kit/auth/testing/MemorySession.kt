package kr.co.sandcorp.kit.auth.testing

import kr.co.sandcorp.kit.auth.AuthSession
import kr.co.sandcorp.kit.auth.AuthUser
import kr.co.sandcorp.kit.auth.UserDirectory
import java.util.concurrent.atomic.AtomicInteger

/** 메모리 세션 — 시험과 예제가 브라우저 세션 한 칸으로 쓴다. */
class MemorySession : AuthSession {
    val values = mutableMapOf<String, Any?>()
    override var userId: String? = null
        private set

    /** 로그인 때 세션 ID 를 새로 발급한 횟수. */
    var rotations = 0
        private set

    override fun get(key: String): Any? = values[key]

    override fun set(key: String, value: Any?) {
        values[key] = value
    }

    override fun remove(key: String): Any? = values.remove(key)

    override fun signIn(userId: String) {
        this.userId = userId
        rotations++
    }

    override fun signOut() {
        userId = null
        values.clear()
    }
}

/** 메모리 사용자 표 — 비밀번호는 평문으로 비교한다(시험 전용). */
class MemoryUsers : UserDirectory {
    private class Row(var user: AuthUser, var password: String?)

    private val rows = linkedMapOf<String, Row>()
    private val ids = AtomicInteger()
    var passwordRule: (String) -> Boolean = { it.length >= 8 }
    val passwordChanges = mutableListOf<String>()

    fun add(username: String, email: String = "", password: String? = "pw-$username-1234", active: Boolean = true, id: String = "u${ids.incrementAndGet()}"): AuthUser =
        AuthUser(id, username, email, active).also { rows[id] = Row(it, password) }

    fun deactivate(id: String) {
        rows.getValue(id).let { it.user = AuthUser(it.user.id, it.user.username, it.user.email, false) }
    }

    override fun byId(id: String) = rows[id]?.user

    override fun byUsername(username: String) = rows.values.firstOrNull { it.user.username == username }?.user

    override fun byEmail(email: String) = rows.values.map { it.user }.filter { it.email.equals(email, ignoreCase = true) }

    override fun checkPassword(userId: String, password: String) = rows[userId]?.password == password

    override fun hasUsablePassword(userId: String) = rows[userId]?.password != null

    override fun passwordFingerprint(userId: String): String = rows[userId]?.password.orEmpty()

    override fun setPassword(userId: String, password: String) {
        if (!passwordRule(password)) throw kr.co.sandcorp.kit.core.errors.InvalidArgs("비밀번호가 규칙에 맞지 않다", fields = mapOf("password" to listOf("too_short")))
        rows.getValue(userId).password = password
        passwordChanges += userId
    }
}
