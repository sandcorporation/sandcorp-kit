package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.auth.testing.MemorySession
import kr.co.sandcorp.kit.auth.testing.MemoryUsers
import kr.co.sandcorp.kit.core.clock.FixedClock
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.NotFound
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.time.Instant

/** 세션 로그인·TOTP 기기·재설정·최근 인증·외부 신원 연결의 행동 시험(스프링 문맥 없이 H2). */
class SessionLoginTest {
    private val harness = AuthHarness(AuthSettings(totpIssuer = "한빛"))
    private val users = MemoryUsers()
    private val reset = mutableListOf<Pair<String, String>>()
    private val login = SessionLogin(harness.jdbc, harness.tx, harness.secrets, users, { harness.current }, { user, link, _ -> reset += user.id to link })
    private fun at(block: (FixedClock) -> Any?) {
        KitClock.fixed(Instant.parse("2026-03-01T09:00:00Z"), block)
    }

    @Test
    fun `비밀번호 로그인은 세션을 새로 발급하고 최근 인증을 남긴다`() = at {
        val kim = users.add("kim", "kim@example.test", "비밀번호-12345")
        val session = MemorySession()
        assertEquals(LoginStep.OK, login.loginPassword(session, "kim", "비밀번호-12345"))
        assertEquals(kim.id, session.userId)
        assertEquals(1, session.rotations)
        assertTrue(login.hasRecentAuth(session))
    }

    @Test
    fun `틀린 비밀번호 다섯 번이면 맞는 비밀번호도 잠긴다`() = at { clock ->
        users.add("kim", password = "맞는-비밀번호-1")
        repeat(5) { assertThrows(InvalidCredentials::class.java) { login.loginPassword(MemorySession(), "kim", "틀림") } }
        val locked = assertThrows(LoginLocked::class.java) { login.loginPassword(MemorySession(), "kim", "맞는-비밀번호-1") }
        assertEquals(429, locked.status)
        clock.advance(901) // 창(15분)이 지나면 풀린다
        assertEquals(LoginStep.OK, login.loginPassword(MemorySession(), "kim", "맞는-비밀번호-1"))
    }

    @Test
    fun `비활성 사용자와 모르는 아이디는 같은 오류다`() = at {
        users.add("old", password = "pw-old-12345", active = false)
        val a = assertThrows(InvalidCredentials::class.java) { login.loginPassword(MemorySession(), "old", "pw-old-12345") }
        val b = assertThrows(InvalidCredentials::class.java) { login.loginPassword(MemorySession(), "nobody", "x") }
        assertEquals(a.message, b.message)
    }

    private fun enableTotp(session: MemorySession): String {
        val setup = login.totpSetup(session)
        assertTrue(setup.uri.startsWith("otpauth://totp/"))
        val code = Totp.code(Totp.fromBase32(setup.secret), KitClock.now().epochSecond)
        login.totpConfirm(session, code)
        return setup.secret
    }

    @Test
    fun `TOTP 가 켜지면 비밀번호 뒤에 코드가 필요하고 같은 코드는 다시 못 쓴다`() = at { clock ->
        users.add("kim", password = "pw-kim-12345")
        val first = MemorySession()
        login.loginPassword(first, "kim", "pw-kim-12345")
        val secret = enableTotp(first)
        clock.advance(30) // 켤 때 쓴 단계는 지났다
        val session = MemorySession()
        assertEquals(LoginStep.TOTP_REQUIRED, login.loginPassword(session, "kim", "pw-kim-12345"))
        assertNull(session.userId)
        assertThrows(InvalidCredentials::class.java) { login.loginTotp(session, "000000") }
        val code = Totp.code(Totp.fromBase32(secret), KitClock.now().epochSecond)
        login.loginTotp(session, code)
        assertNotNull(session.userId)
        val again = MemorySession()
        login.loginPassword(again, "kim", "pw-kim-12345")
        assertThrows(InvalidCredentials::class.java) { login.loginTotp(again, code) } // 재사용 거부
    }

    @Test
    fun `TOTP 대기는 300초 뒤 만료된다`() = at { clock ->
        users.add("kim", password = "pw-kim-12345")
        val first = MemorySession()
        login.loginPassword(first, "kim", "pw-kim-12345")
        val secret = enableTotp(first)
        clock.advance(30)
        val session = MemorySession()
        login.loginPassword(session, "kim", "pw-kim-12345")
        clock.advance(301)
        assertThrows(InvalidCredentials::class.java) { login.loginTotp(session, Totp.code(Totp.fromBase32(secret), KitClock.now().epochSecond)) }
        assertNull(session[SessionLogin.PENDING])
    }

    @Test
    fun `최근 인증이 지나면 민감 동작이 reauth_required 다`() = at { clock ->
        users.add("kim", password = "pw-kim-12345")
        val session = MemorySession()
        login.loginPassword(session, "kim", "pw-kim-12345")
        clock.advance(601)
        assertEquals(401, assertThrows(ReauthRequired::class.java) { login.changePassword(session, "새-비밀번호-1234") }.status)
        login.reauthenticate(session, "pw-kim-12345", null)
        login.changePassword(session, "새-비밀번호-1234")
        assertEquals(LoginStep.OK, login.loginPassword(MemorySession(), "kim", "새-비밀번호-1234"))
    }

    @Test
    fun `비밀번호를 바꾸면 다른 세션과 그 최근 인증은 거부되고 현재 세션은 이어진다`() = at {
        val kim = users.add("kim", password = "pw-kim-12345")
        val current = MemorySession()
        val other = MemorySession()
        login.loginPassword(current, "kim", "pw-kim-12345")
        login.loginPassword(other, "kim", "pw-kim-12345")
        assertTrue(login.hasRecentAuth(other))
        login.changePassword(current, "새-비밀번호-1234")
        assertEquals(kim.id, login.signedInUser(current).id, "현재 세션은 표지를 새로 고쳐 이어진다")
        assertTrue(login.hasRecentAuth(current))
        assertThrows(kr.co.sandcorp.kit.core.errors.Unauthenticated::class.java) { login.signedInUser(other) }
        assertFalse(login.hasRecentAuth(other), "옛 세션의 최근 인증 표지도 무효")
        assertNull(other.userId, "거부한 세션은 끝낸다")
    }

    @Test
    fun `재설정을 마치면 모든 옛 세션이 거부된다`() = at {
        users.add("kim", "kim@example.test", "pw-kim-12345")
        val old = MemorySession()
        login.loginPassword(old, "kim", "pw-kim-12345")
        login.requestPasswordReset("kim@example.test")
        login.confirmPasswordReset(reset.single().second.substringAfter("?token="), "새-비밀번호-1234")
        assertThrows(kr.co.sandcorp.kit.core.errors.Unauthenticated::class.java) { login.signedInUser(old) }
        assertFalse(login.hasRecentAuth(old))
    }

    @Test
    fun `비활성화된 사용자의 세션은 거부된다`() = at {
        val kim = users.add("kim", password = "pw-kim-12345")
        val session = MemorySession()
        login.loginPassword(session, "kim", "pw-kim-12345")
        assertEquals(kim.id, login.signedInUser(session).id)
        users.deactivate(kim.id)
        assertNull(login.sessionUser(session))
        assertThrows(kr.co.sandcorp.kit.core.errors.Unauthenticated::class.java) { login.signedInUser(session) }
        assertFalse(login.hasRecentAuth(session))
        assertNull(session.userId)
    }

    @Test
    fun `재설정 링크는 한 번만 쓰이고 지나면 거부되며 리프레시 패밀리가 끊긴다`() = at { clock ->
        val kim = users.add("kim", "kim@example.test", "pw-kim-12345")
        login.requestPasswordReset("nobody@example.test") // 계정이 없어도 조용히 끝난다
        assertTrue(reset.isEmpty())
        login.requestPasswordReset("KIM@example.test")
        val token = reset.single().second.substringAfter("?token=")
        val client = harness.clients.create("app", listOf("https://app.example.test/cb"))
        harness.jdbc.update(
            "INSERT INTO kit_auth_refreshtokenfamily (auth_time, client_id, created_at, resource, scope, tenant_id, user_id, revoke_reason) " +
                "VALUES (0, ?, CURRENT_TIMESTAMP, '', '', ?, ?, '')",
            client.id, harness.tenant.id, kim.id,
        )
        login.confirmPasswordReset(token, "새-비밀번호-1234")
        assertEquals(LoginStep.OK, login.loginPassword(MemorySession(), "kim", "새-비밀번호-1234"))
        assertEquals(1, harness.jdbc.queryForObject("SELECT COUNT(*) FROM kit_auth_refreshtokenfamily WHERE revoke_reason = 'password_changed' AND revoked_at IS NOT NULL", Long::class.java))
        assertThrows(InvalidResetToken::class.java) { login.confirmPasswordReset(token, "다른-비밀번호-1234") }
        login.requestPasswordReset("kim@example.test")
        val late = reset.last().second.substringAfter("?token=")
        clock.advance(1801)
        assertThrows(InvalidResetToken::class.java) { login.confirmPasswordReset(late, "다른-비밀번호-1234") }
    }

    @Test
    fun `비밀번호 규칙에 안 맞으면 invalid_args 이고 토큰은 쓰이지 않는다`() = at {
        users.add("kim", "kim@example.test", "pw-kim-12345")
        login.requestPasswordReset("kim@example.test")
        val token = reset.single().second.substringAfter("?token=")
        val error = assertThrows(InvalidArgs::class.java) { login.confirmPasswordReset(token, "짧다") }
        assertEquals(listOf("too_short"), error.fields["password"])
        login.confirmPasswordReset(token, "충분히-긴-비밀번호")
    }

    @Test
    fun `TOTP 를 다시 설정하면 확인 전까지 로그인에 쓰이지 않는다`() = at { clock ->
        users.add("kim", password = "pw-kim-12345")
        val session = MemorySession()
        login.loginPassword(session, "kim", "pw-kim-12345")
        enableTotp(session)
        login.totpSetup(session) // 확인된 기기를 덮는다 → 꺼진다
        clock.advance(30)
        assertEquals(LoginStep.OK, login.loginPassword(MemorySession(), "kim", "pw-kim-12345"))
        login.totpDisable(session)
    }

    @Test
    fun `외부 신원 연결·해제 규칙`() = at {
        val kim = users.add("kim", password = "pw-kim-12345")
        val lee = users.add("lee", password = null) // 소셜 전용
        val gate = NetworkGate()
        val social = Social(harness.jdbc, harness.tx, gate, JwksCaches(gate), login, users, { emptyMap() })
        val kimSession = MemorySession().also { login.loginPassword(it, "kim", "pw-kim-12345") }
        val leeSession = MemorySession().also { login.completeLogin(it, lee) }
        val profile = SocialProfile("naver", "n-1")
        val linked = social.link(kimSession, profile)
        assertEquals(linked.id, social.link(kimSession, profile).id) // 같은 사용자면 그대로
        assertEquals("identity_in_use", assertThrows(IdentityInUse::class.java) { social.link(leeSession, profile) }.code)
        val mine = social.link(leeSession, SocialProfile("kakao", "1001"))
        assertEquals("last_identity", assertThrows(LastIdentity::class.java) { social.unlink(leeSession, mine.id) }.code)
        assertThrows(NotFound::class.java) { social.unlink(leeSession, linked.id) } // 남의 신원
        social.unlink(kimSession, linked.id) // 비밀번호가 있으면 마지막이어도 끊긴다
        assertTrue(social.identitiesOf(kim.id).isEmpty())
        assertFalse(login.hasRecentAuth(MemorySession()))
    }
}
