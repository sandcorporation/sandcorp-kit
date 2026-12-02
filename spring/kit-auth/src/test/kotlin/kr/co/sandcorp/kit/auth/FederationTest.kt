package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.auth.testing.MemoryUsers
import kr.co.sandcorp.kit.core.clock.KitClock
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.time.Instant

/** 연합 주체 — 사람 `(iss, sub)` 연결·경합·비활성, 클라이언트 등록·역할 스코프. */
class FederationTest {
    private val harness = AuthHarness(AuthSettings())
    private val users = MemoryUsers()
    private val idp = TrustedIssuer("https://idp.example.test", "https://idp.example.test/jwks", "https://api.example.test")

    private fun access(sub: String, clientId: String = "web", iss: TrustedIssuer = idp) =
        AccessToken(iss, sub, clientId, emptySet(), emptySet(), "j", 0, 0, "k", null, emptyMap())

    private fun at(block: () -> Unit) {
        KitClock.fixed(Instant.parse("2026-03-01T09:00:00Z")) { block() }
    }

    @Test
    fun `매핑이 없고 훅도 없으면 unmapped_subject`() = at {
        val federation = Federation(harness.jdbc, harness.tx, users)
        assertEquals("unmapped_subject", assertThrows(TokenRejected::class.java) { federation.userFor(access("alice")) }.reason)
    }

    @Test
    fun `훅이 만든 매핑은 다음부터 훅 없이 쓰이고 대소문자를 구분한다`() = at {
        val alice = users.add("alice")
        val other = users.add("ALICE")
        var calls = 0
        val federation = Federation(harness.jdbc, harness.tx, users) { access -> calls++; if (access.sub == "alice") alice.id else other.id }
        assertEquals(alice.id, federation.userFor(access("alice")).id)
        assertEquals(alice.id, federation.userFor(access("alice")).id)
        assertEquals(1, calls)
        assertEquals(other.id, federation.userFor(access("ALICE")).id) // 글자 그대로 — 다른 사람
        val another = TrustedIssuer("https://other.example.test", "https://other.example.test/jwks", "https://api.example.test")
        assertEquals(other.id, Federation(harness.jdbc, harness.tx, users) { other.id }.userFor(access("alice", iss = another)).id) // 다른 issuer 의 같은 sub
    }

    @Test
    fun `경합에서 진 요청은 이긴 사용자와 같으면 쓰고 다르면 unmapped_subject`() = at {
        val a = users.add("a")
        val b = users.add("b")
        // 훅이 도는 사이 다른 워커가 먼저 행을 만든 상황을 흉내 낸다.
        fun racing(hookUser: String) = Federation(harness.jdbc, harness.tx, users) {
            harness.jdbc.update("INSERT INTO kit_auth_federatedsubject (iss, sub, user_id, created_at) VALUES (?, ?, ?, CURRENT_TIMESTAMP)", idp.iss, "carol", a.id)
            hookUser
        }
        assertEquals(a.id, racing(a.id).userFor(access("carol")).id)
        assertEquals(1, harness.jdbc.queryForObject("SELECT COUNT(*) FROM kit_auth_federatedsubject WHERE sub = 'carol'", Long::class.java))
        harness.jdbc.update("DELETE FROM kit_auth_federatedsubject WHERE sub = 'carol'")
        assertEquals("unmapped_subject", assertThrows(TokenRejected::class.java) { racing(b.id).userFor(access("carol")) }.reason)
    }

    @Test
    fun `비활성 사용자는 inactive_user`() = at {
        val dormant = users.add("dormant", active = false)
        val federation = Federation(harness.jdbc, harness.tx, users) { dormant.id }
        assertEquals("inactive_user", assertThrows(TokenRejected::class.java) { federation.userFor(access("dormant")) }.reason)
    }

    @Test
    fun `클라이언트는 등록되고 켜져 있어야 하며 스코프는 테넌트 역할 배정이 정한다`() = at {
        val federation = Federation(harness.jdbc, harness.tx, users)
        assertEquals("unknown_client", assertThrows(TokenRejected::class.java) { federation.clientFor(access("bot", "bot")) }.reason)
        val client = federation.registerClient(idp.iss, "bot", "예약 봇")
        assertTrue(federation.clientRoleScopes(client, harness.tenant.id).isEmpty()) // 배정 없으면 빈 집합
        harness.jdbc.update("INSERT INTO kit_perm_role (tenant_id, \"key\", name, scopes, system) VALUES (?, 'reader', '읽기', '[\"booking.read\"]', FALSE)", harness.tenant.id)
        federation.assignRole(client, harness.tenant.id, "reader")
        federation.assignRole(client, harness.tenant.id, "reader") // 멱등
        assertEquals(setOf("booking.read"), federation.clientRoleScopes(federation.clientFor(access("bot", "bot")), harness.tenant.id))
        federation.setActive(client, false)
        assertEquals("unknown_client", assertThrows(TokenRejected::class.java) { federation.clientFor(access("bot", "bot")) }.reason)
    }
}
