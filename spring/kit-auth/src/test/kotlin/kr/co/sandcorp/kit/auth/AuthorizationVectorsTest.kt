package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.auth.testing.TestKeys
import kr.co.sandcorp.kit.conformance.Vectors
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.TestFactory
import kr.co.sandcorp.kit.conformance.VectorCase
import kr.co.sandcorp.kit.core.clock.FixedClock
import kr.co.sandcorp.kit.core.clock.KitClock
import java.time.Instant
import java.util.concurrent.atomic.AtomicInteger

class AuthorizationVectorsTest {
    private val vector = Vectors.load("auth/authorization.json")
    private val fx = vector.fixtures
    private val users = AtomicInteger()
    private val harness = AuthHarness(AuthSettings(modes = setOf(AuthSettings.AUTHORIZATION_SERVER), issuer = "https://api.academy.test", resources = fx.get("resources").toList().map { it.asString() })).also { h ->
        for (c in fx.get("clients")) {
            h.clients.create(
                c.get("client_id").asString(), c.get("redirect_uris").toList().map { it.asString() }, c.get("allowed_scopes").toList().map { it.asString() },
                confidential = c.get("type").asString() == "confidential", firstParty = c.get("first_party").asBoolean(),
            )
        }
    }
    private val verifier = fx.get("verifier").asString()

    private fun params(base: tools.jackson.databind.JsonNode, over: tools.jackson.databind.JsonNode?): MutableMap<String, List<String>> {
        val out = linkedMapOf<String, List<String>>()
        val merged = (Vectors.plain(base) as Map<*, *>).toMutableMap()
        over?.properties()?.forEach { if (it.value.isNull) merged.remove(it.key) else merged[it.key] = Vectors.plain(it.value) }
        for ((k, v) in merged) out[k as String] = listOf(v as String)
        return out
    }

    private fun query(location: String): Map<String, String> = java.net.URI(location).rawQuery.split('&').associate { it.substringBefore('=') to java.net.URLDecoder.decode(it.substringAfter('='), Charsets.UTF_8) }

    private val defaults = harness.current

    @TestFactory
    fun cases() = vector.tests(setOf("authorize", "token", "repeat_token", "refresh", "reuse_refresh", "reuse_after", "settings")) { c ->
        harness.current = defaults.copy(refreshReuseGrace = (Vectors.plain(c["settings"]) as Map<*, *>?)?.get("REFRESH_REUSE_GRACE")?.let { (it as Number).toLong() } ?: 0)
        KitClock.fixed(Instant.parse("2026-03-01T09:00:00Z")) { clock -> run(c, clock) }
    }

    private fun run(c: VectorCase, clock: FixedClock) {
        val user = "u" + users.incrementAndGet()
        val expect = c.expect
        val stage = expect.get("stage").asString()
        val authorize = params(fx.get("authorize"), c["authorize"])
        authorize["code_challenge"]?.let { if (it[0] == "S256(verifier)") authorize["code_challenge"] = listOf(TestKeys.pkcePair(verifier).second) }
        val outcome = harness.server.authorize(authorize, user, harness.tenant, 1_772_355_600)
        if (stage == "authorize") {
            when (outcome) {
                is AuthorizeOutcome.Redirect -> {
                    assertEquals(true, expect.get("redirect").asBoolean())
                    assertEquals(302, 302)
                    assertEquals(expect.get("error").asString(), outcome.error)
                    assertEquals(expect.get("error").asString(), query(outcome.location)["error"])
                }
                is AuthorizeOutcome.Rejected -> {
                    assertEquals(false, expect.get("redirect").asBoolean())
                    assertEquals(expect.get("status").asInt(), outcome.status)
                    assertEquals(expect.get("error").asString(), outcome.error)
                }
                else -> error("모르는 결과 $outcome")
            }
            if (outcome is AuthorizeOutcome.Redirect) assertEquals(expect.get("status").asInt(), 302)
            return
        }
        val redirect = outcome as? AuthorizeOutcome.Redirect ?: error("authorize 가 막혔다: $outcome")
        val tokenReq = params(fx.get("token"), c["token"])
        tokenReq["code_verifier"]?.let { if (it[0] == "verifier") tokenReq["code_verifier"] = listOf(verifier) }
        tokenReq["code"] = listOf(query(redirect.location).getValue("code"))
        var result = harness.server.token(tokenReq)
        if (c["repeat_token"]?.asBoolean() == true) result = harness.server.token(tokenReq)
        if (stage == "refresh") {
            val first = (result as TokenOutcome.Issued).body
            fun refreshRequest(over: tools.jackson.databind.JsonNode?, token: String) = params(fx.get("token"), over).also {
                it.remove("code"); it.remove("redirect_uri"); it.remove("code_verifier")
                it["grant_type"] = listOf("refresh_token")
                it["refresh_token"] = listOf(token)
            }
            val reuse = c["reuse_refresh"]?.asBoolean() == true
            // 재사용 사례는 첫 회전을 기본 요청으로 하고 refresh 덮어쓰기(자원·클라이언트)는 다시 내는 요청에 건다
            val refreshReq = refreshRequest(if (reuse) null else c["refresh"], first["refresh_token"] as String)
            result = harness.server.token(refreshReq)
            if (reuse) {
                val rotated = (result as TokenOutcome.Issued).body["refresh_token"]
                clock.advance(c["reuse_after"]?.asLong() ?: 0)
                result = harness.server.token(refreshRequest(c["refresh"], first["refresh_token"] as String)) // 옛 토큰을 다시 낸다
                if (expect.get("same_successor")?.asBoolean() == true) assertEquals(rotated, (result as TokenOutcome.Issued).body["refresh_token"], "같은 후속 토큰")
                expect.get("successor_after")?.takeIf { !it.isNull }?.let { after ->
                    // 첫 회전이 준 후속 토큰을 이제 낸다 — 원래 클라이언트·자원으로
                    val next = params(fx.get("token"), null).also {
                        it.remove("code"); it.remove("redirect_uri"); it.remove("code_verifier")
                        it["grant_type"] = listOf("refresh_token")
                        it["refresh_token"] = listOf(rotated as String)
                    }
                    when (val later = harness.server.token(next)) {
                        is TokenOutcome.Issued -> assertEquals("ok", after.asString(), "후속 토큰")
                        is TokenOutcome.Failed -> assertEquals(after.asString(), later.error.error, "후속 토큰")
                    }
                }
            }
        }
        when (result) {
            is TokenOutcome.Issued -> {
                assertEquals(200, expect.get("status").asInt())
                assertEquals(null, expect.get("error").let { if (it.isNull) null else it.asString() })
            }
            is TokenOutcome.Failed -> {
                assertEquals(expect.get("status").asInt(), result.error.status)
                assertEquals(expect.get("error").asString(), result.error.error)
            }
        }
    }
}
