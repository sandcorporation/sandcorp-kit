package kr.co.sandcorp.kit.example

import kr.co.sandcorp.kit.auth.AuthUser
import kr.co.sandcorp.kit.auth.UserDirectory
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.security.crypto.password.PasswordEncoder
import org.springframework.stereotype.Component

/** 고객 앱의 사용자 표(`app_user`)를 키트 로그인에 보여 주는 창구. 비밀번호 해시·규칙은 앱의 몫이다. */
@Component
class ExampleUsers(private val jdbc: JdbcTemplate, private val encoder: PasswordEncoder) : UserDirectory {
    private fun row(sql: String, vararg args: Any) = jdbc.query(sql, { rs, _ -> AuthUser(rs.getString(1), rs.getString(2), rs.getString(3), rs.getBoolean(4)) }, *args)

    override fun byId(id: String) = row("SELECT id, username, email, active FROM app_user WHERE id = ?", id).firstOrNull()

    override fun byUsername(username: String) = row("SELECT id, username, email, active FROM app_user WHERE username = ?", username).firstOrNull()

    override fun byEmail(email: String) = row("SELECT id, username, email, active FROM app_user WHERE LOWER(email) = LOWER(?)", email)

    override fun checkPassword(userId: String, password: String): Boolean {
        val hash = jdbc.query("SELECT password_hash FROM app_user WHERE id = ?", { rs, _ -> rs.getString(1) }, userId).firstOrNull() ?: return false
        return encoder.matches(password, hash)
    }

    override fun hasUsablePassword(userId: String) = jdbc.query("SELECT password_hash FROM app_user WHERE id = ?", { rs, _ -> rs.getString(1) }, userId).firstOrNull() != null

    override fun passwordFingerprint(userId: String): String =
        jdbc.query("SELECT password_hash FROM app_user WHERE id = ?", { rs, _ -> rs.getString(1) }, userId).firstOrNull().orEmpty()

    override fun setPassword(userId: String, password: String) {
        if (password.length < 10) throw InvalidArgs("비밀번호가 규칙에 맞지 않다", fields = mapOf("password" to listOf("too_short")))
        jdbc.update("UPDATE app_user SET password_hash = ? WHERE id = ?", encoder.encode(password), userId)
    }
}

@org.springframework.context.annotation.Configuration
class ExamplePasswords {
    @org.springframework.context.annotation.Bean
    fun passwordEncoder(): PasswordEncoder = org.springframework.security.crypto.factory.PasswordEncoderFactories.createDelegatingPasswordEncoder()
}
