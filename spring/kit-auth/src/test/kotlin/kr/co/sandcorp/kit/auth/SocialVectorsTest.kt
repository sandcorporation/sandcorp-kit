package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.auth.testing.FakeProviders
import kr.co.sandcorp.kit.auth.testing.MemorySession
import kr.co.sandcorp.kit.auth.testing.MemoryUsers
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.clock.FixedClock
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.KitException
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.TestFactory
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneOffset

class SocialVectorsTest {
    private val vector = Vectors.load("auth/social.json")
    private val fixtures = vector.fixtures
    private val clients = mapOf("google" to ("g-id" to "g-secret"), "kakao" to ("k-id" to "k-secret"), "naver" to ("n-id" to "n-secret"))
    private val configs = clients.mapValues { ProviderConfig(it.value.first, it.value.second, "https://app.example.test/cb/${it.key}") }

    @TestFactory
    fun cases() = vector.tests(setOf("provider", "as", "tamper")) { c ->
        val provider = c["provider"]!!.asString()
        val tamper = Vectors.plain(c["tamper"]) as Map<*, *>
        val known = setOf("callback_state", "drop_attempt", "advance", "deny", "drop_code", "replay_code", "fake", "session_verifier")
        check((tamper.keys - known).isEmpty()) { "모르는 조작: $tamper" }
        KitClock.fixed(Instant.parse("2026-03-01T09:00:00Z")) { clock ->
            val h = AuthHarness(AuthSettings())
            val users = MemoryUsers()
            val ids = fixtures.get("users").propertyNames().asSequence().associateWith { name ->
                users.add(name, fixtures.get("users").get(name).get("email").asString()).id
            }
            for ((name, sub) in Vectors.plain(fixtures.get("identities").get(provider)) as Map<*, *>) {
                h.jdbc.update(
                    "INSERT INTO kit_auth_externalidentity (user_id, provider, provider_sub, email, email_verified, display_name, linked_at) VALUES (?, ?, ?, '', FALSE, '', ?)",
                    ids.getValue(name as String), provider, sub, OffsetDateTime.ofInstant(clock.instant(), ZoneOffset.UTC),
                )
            }
            val fakes = FakeProviders(Vectors.path("auth/recorded"), clients)
            val gate = NetworkGate(fakes.network)
            val login = SessionLogin(h.jdbc, h.tx, h.secrets, users, { h.current })
            val social = Social(h.jdbc, h.tx, gate, JwksCaches(gate), login, users, { configs })
            val sub = fixtures.get("subs").get(provider).get(c["as"]!!.asString()).asString()

            fun callback(session: MemorySession, query: Map<String, String>): Pair<Int, Pair<String?, String?>> = try {
                val result = social.finish(session, provider, query)
                social.signIn(session, result.profile)
                200 to (null to null)
            } catch (e: KitException) {
                e.status to (e.code to e.extra["reason"])
            }

            val session = MemorySession()
            val query = fakes.authorize(social.start(session, provider), sub, deny = tamper["deny"] == true)
            var attempt = query
            if (tamper["replay_code"] == true) {
                val first = MemorySession()
                val ok = callback(first, fakes.authorize(social.start(first, provider), sub))
                assertEquals(200, ok.first)
                val used = query.toMap()
                callback(MemorySession(), used) // 다른 브라우저 — state 불일치
                fakes.forgetCodes()
                attempt = mutableMapOf("code" to used.getValue("code"), "state" to query.getValue("state"))
            }
            (tamper["callback_state"] as String?)?.let { attempt["state"] = it }
            if (tamper["drop_code"] == true) attempt.remove("code")
            if (tamper["drop_attempt"] == true) session.remove("kit_auth.social")
            (tamper["session_verifier"] as String?)?.let { v ->
                @Suppress("UNCHECKED_CAST")
                session["kit_auth.social"] = (session["kit_auth.social"] as Map<String, Any?>) + ("verifier" to v)
            }
            clock.advance(((tamper["advance"] as Number?)?.toLong()) ?: 0L)
            @Suppress("UNCHECKED_CAST")
            fakes.tamper.putAll((tamper["fake"] as Map<String, Any?>?) ?: emptyMap())
            val (status, error) = callback(session, attempt)
            val expect = c.expect
            assertEquals(expect.get("status").asInt(), status, "상태")
            assertEquals(expect.get("error")?.takeIf { !it.isNull }?.asString(), error.first, "오류")
            assertEquals(expect.get("reason")?.takeIf { !it.isNull }?.asString(), error.second, "사유")
            assertEquals(expect.get("signed_in").asBoolean(), session.userId != null, "로그인")
        }
    }
}
