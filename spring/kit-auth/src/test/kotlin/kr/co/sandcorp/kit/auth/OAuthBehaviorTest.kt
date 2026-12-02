package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.auth.testing.FakeProviders
import kr.co.sandcorp.kit.auth.testing.TestKeys
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.outbound.testing.FakeNetwork
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.security.MessageDigest
import java.time.Instant
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors

/** 인가 서버의 행동 — ID 토큰·grant 회수·키 회전·동시 리프레시·CIMD 클라이언트·비밀 비노출. 스프링 문맥 없이 H2. */
class OAuthBehaviorTest {
    private val issuer = "https://api.academy.test"
    private val resource = "$issuer/api"
    private val redirect = "https://app.academy.test/cb"
    private val harness = AuthHarness(AuthSettings(modes = setOf(AuthSettings.AUTHORIZATION_SERVER), issuer = issuer, resources = listOf(resource), cimd = true, cimdScopes = listOf("booking.read"))).also {
        it.clients.create("web", listOf(redirect), listOf("booking.read"), firstParty = true)
    }
    private val validator = AccessTokenValidator({ listOfNotNull(harness.server.localIssuer()) }, NetworkGate(), listOf(harness.server.gvCheck))
    private fun at(block: () -> Unit) {
        KitClock.fixed(Instant.parse("2026-03-01T09:00:00Z")) { block() }
    }

    private fun query(location: String) = java.net.URI(location).rawQuery.split('&').associate { it.substringBefore('=') to java.net.URLDecoder.decode(it.substringAfter('='), Charsets.UTF_8) }

    private fun issue(scope: String = "booking.read", nonce: String? = null, clientId: String = "web", user: String = "kim", redirectUri: String = redirect): Map<String, Any?> {
        val (verifier, challenge) = TestKeys.pkcePair()
        val params = mutableMapOf(
            "response_type" to listOf("code"), "client_id" to listOf(clientId), "redirect_uri" to listOf(redirectUri), "state" to listOf("s"), "scope" to listOf(scope),
            "resource" to listOf(resource), "code_challenge" to listOf(challenge), "code_challenge_method" to listOf("S256"),
        )
        if (nonce != null) params["nonce"] = listOf(nonce)
        val outcome = harness.server.authorize(params, user, harness.tenant, KitClock.now().epochSecond, decision = true) as AuthorizeOutcome.Redirect
        val code = query(outcome.location).getValue("code")
        val token = harness.server.token(
            mapOf(
                "grant_type" to listOf("authorization_code"), "code" to listOf(code), "redirect_uri" to listOf(redirectUri), "client_id" to listOf(clientId),
                "code_verifier" to listOf(verifier), "resource" to listOf(resource),
            ),
        )
        return (token as TokenOutcome.Issued).body
    }

    @Test
    fun `openid 가 없으면 ID 토큰을 내지 않는다`() = at {
        assertNull(issue("booking.read")["id_token"])
    }

    @Test
    fun `ID 토큰은 RS256 이고 nonce·aud·at_hash 가 맞다`() = at {
        val body = issue("openid booking.read", nonce = "n-0S6_WzA2Mj")
        val parsed = Jwt.parse(body["id_token"] as String)
        assertEquals("RS256", parsed.header["alg"])
        assertEquals(TestKeys.RSA_KID, parsed.header["kid"])
        assertTrue(Jwt.verify(parsed, "RS256", harness.keys.publicKey(TestKeys.RSA_KID)!!.key))
        assertEquals(issuer, parsed.claims["iss"])
        assertEquals("web", parsed.claims["aud"])
        assertEquals("kim", parsed.claims["sub"])
        assertEquals("n-0S6_WzA2Mj", parsed.claims["nonce"])
        val digest = MessageDigest.getInstance("SHA-256").digest((body["access_token"] as String).toByteArray(Charsets.US_ASCII))
        assertEquals(Jwt.b64(digest.copyOf(16)), parsed.claims["at_hash"])
    }

    @Test
    fun `grant 를 회수하면 같은 시각에 발급한 토큰도 거부된다`() = at {
        val access = issue()["access_token"] as String
        assertEquals("kim", validator.validate(access, resource).sub)
        harness.grants.revoke("test", userId = "kim")
        assertEquals("revoked", assertThrows(TokenRejected::class.java) { validator.validate(access, resource) }.reason)
        assertEquals("kim", validator.validate(issue()["access_token"] as String, resource).sub) // 회수 뒤 새로 받은 토큰은 산다
    }

    @Test
    fun `키를 돌려도 옛 토큰은 retired 키로 검증되고 revoke 한 키의 토큰은 거부된다`() = at {
        val access = issue()["access_token"] as String
        val oldKid = Jwt.parse(access).header["kid"] as String
        harness.keys.rotate("EdDSA")
        assertEquals("kim", validator.validate(access, resource).sub)
        val fresh = issue()["access_token"] as String
        assertTrue(Jwt.parse(fresh).header["kid"] != oldKid)
        assertTrue(harness.keys.revoke(oldKid))
        assertEquals("unknown_kid", assertThrows(TokenRejected::class.java) { validator.validate(access, resource) }.reason)
        assertEquals("kim", validator.validate(fresh, resource).sub)
        val jwks = harness.keys.jwks()["keys"] as List<*>
        assertFalse(jwks.any { (it as Map<*, *>)["kid"] == oldKid })
    }

    private fun refresh(token: String): TokenOutcome = harness.server.token(
        mapOf("grant_type" to listOf("refresh_token"), "refresh_token" to listOf(token), "client_id" to listOf("web"), "resource" to listOf(resource)),
    )

    @Test
    fun `회전 유예 안의 재전송은 새 행 없이 같은 후속 토큰을 돌려주고 후속 토큰은 그대로 쓸 수 있다`() = at {
        harness.current = harness.current.copy(refreshReuseGrace = 30)
        val old = issue()["refresh_token"] as String
        val rotated = (refresh(old) as TokenOutcome.Issued).body["refresh_token"] as String
        val rows = harness.jdbc.queryForObject("SELECT COUNT(*) FROM kit_auth_refreshtoken", Long::class.java)
        assertEquals(rotated, (refresh(old) as TokenOutcome.Issued).body["refresh_token"]) // 같은 후속 토큰
        assertEquals(rows, harness.jdbc.queryForObject("SELECT COUNT(*) FROM kit_auth_refreshtoken", Long::class.java)) // 새 행 없음
        assertTrue(refresh(rotated) is TokenOutcome.Issued)
    }

    @Test
    fun `유예 0 이면 재전송은 곧바로 재사용이고 유예 설정은 0 에서 300 까지`() = at {
        val old = issue()["refresh_token"] as String
        assertTrue(refresh(old) is TokenOutcome.Issued)
        assertEquals("invalid_grant", (refresh(old) as TokenOutcome.Failed).error.error)
        assertThrows(kr.co.sandcorp.kit.core.errors.KitConfigError::class.java) { harness.current.copy(refreshReuseGrace = 301) }
        assertThrows(kr.co.sandcorp.kit.core.errors.KitConfigError::class.java) { harness.current.copy(refreshReuseGrace = -1) }
        assertEquals(300, harness.current.copy(refreshReuseGrace = 300).refreshReuseGrace)
    }

    @Test
    fun `같은 리프레시 토큰을 동시에 두 번 내면 하나만 새 토큰을 받고 패밀리가 끊긴다`() = at {
        val first = issue()
        val refresh = first["refresh_token"] as String
        val pool = Executors.newFixedThreadPool(2)
        val start = CountDownLatch(1)
        try {
            val results = (1..2).map {
                pool.submit<TokenOutcome> {
                    start.await()
                    KitClock.fixed(Instant.parse("2026-03-01T09:00:00Z")) {
                        harness.server.token(mapOf("grant_type" to listOf("refresh_token"), "refresh_token" to listOf(refresh), "client_id" to listOf("web"), "resource" to listOf(resource)))
                    }
                }
            }
            start.countDown()
            val outcomes = results.map { it.get() }
            assertEquals(1, outcomes.count { it is TokenOutcome.Issued })
            val failed = outcomes.single { it is TokenOutcome.Failed } as TokenOutcome.Failed
            assertEquals("invalid_grant", failed.error.error)
            val next = (outcomes.single { it is TokenOutcome.Issued } as TokenOutcome.Issued).body["refresh_token"] as String
            // 재사용 감지로 패밀리가 폐기돼 새 토큰도 못 쓴다.
            val after = harness.server.token(mapOf("grant_type" to listOf("refresh_token"), "refresh_token" to listOf(next), "client_id" to listOf("web"), "resource" to listOf(resource)))
            assertTrue(after is TokenOutcome.Failed)
        } finally {
            pool.shutdownNow()
        }
    }

    @Test
    fun `CIMD 고정본(claude-ai)이 클라이언트가 되어 코드를 받는다`() = at {
        val recorded = Vectors.MAPPER.readTree(Vectors.path("auth/cimd/claude-ai.json").toFile())
        val url = recorded.get("body").get("client_id").asString()
        val net = FakeNetwork(mapOf("claude.ai" to listOf("93.184.215.14")))
        net.reply(url, status = recorded.get("status").asInt(), headers = Vectors.plain(recorded.get("headers")).let { h -> (h as Map<*, *>).entries.associate { it.key as String to it.value as String } }, body = Vectors.MAPPER.writeValueAsBytes(recorded.get("body")))
        val fetcher = CimdFetcher(net.public())
        val cimdHarness = AuthHarness(AuthSettings(modes = setOf(AuthSettings.AUTHORIZATION_SERVER), issuer = issuer, resources = listOf(resource), cimd = true, cimdScopes = listOf("booking.read")), cimd = { fetcher })
        val client = cimdHarness.clients.find(url)
        assertNotNull(client)
        assertEquals(listOf("https://claude.ai/api/mcp/auth_callback"), client!!.redirectUris)
        assertEquals("Claude", client.name)
        val (_, challenge) = TestKeys.pkcePair()
        val params = mapOf(
            "response_type" to listOf("code"), "client_id" to listOf(url), "redirect_uri" to listOf("https://claude.ai/api/mcp/auth_callback"), "scope" to listOf("booking.read"),
            "resource" to listOf(resource), "code_challenge" to listOf(challenge), "code_challenge_method" to listOf("S256"),
        )
        // 제3자(CIMD) 클라이언트는 동의가 먼저다.
        assertTrue(cimdHarness.server.authorize(params, "kim", cimdHarness.tenant, 0) is AuthorizeOutcome.NeedsConsent)
        assertTrue(cimdHarness.server.authorize(params, "kim", cimdHarness.tenant, 0, decision = true) is AuthorizeOutcome.Redirect)
    }

    @Test
    fun `코드·리프레시 토큰·비밀은 평문으로 저장되지 않고 오류에도 실리지 않는다`() = at {
        val body = issue()
        val refresh = body["refresh_token"] as String
        val stored = harness.jdbc.queryForList("SELECT token_hash FROM kit_auth_refreshtoken", String::class.java).filterNotNull()
        assertTrue(stored.isNotEmpty() && stored.none { it == refresh || refresh in it })
        val failed = harness.server.token(mapOf("grant_type" to listOf("authorization_code"), "code" to listOf("spent-code-123"), "redirect_uri" to listOf(redirect), "client_id" to listOf("web"), "code_verifier" to listOf("v".repeat(50))))
        val text = (failed as TokenOutcome.Failed).error.let { it.message.orEmpty() + it.description + it.body() }
        assertFalse("spent-code-123" in text)
        assertFalse("v".repeat(50) in text)
        val codes = harness.jdbc.queryForList("SELECT code_hash FROM kit_auth_authorizationcode", String::class.java).filterNotNull()
        assertTrue(codes.all { it.length == 64 })
    }

    @Test
    fun `소셜 제공자 비밀은 토큰 요청 본문에만 실린다`() = at {
        val dir = Vectors.path("auth/recorded")
        val fakes = FakeProviders(dir, mapOf("kakao" to ("k-id" to "k-secret")))
        val gate = NetworkGate(fakes.network)
        val users = kr.co.sandcorp.kit.auth.testing.MemoryUsers().also { it.add("kim", "kim@example.test") }
        val login = SessionLogin(harness.jdbc, harness.tx, harness.secrets, users, { harness.current })
        val social = Social(harness.jdbc, harness.tx, gate, JwksCaches(gate), login, users, { mapOf("kakao" to ProviderConfig("k-id", "k-secret", "https://app.academy.test/cb/kakao")) })
        val session = kr.co.sandcorp.kit.auth.testing.MemorySession()
        val query = fakes.authorize(social.start(session, "kakao"), sub = "1001")
        social.finish(session, "kakao", query)
        val calls = fakes.calls
        assertEquals(2, calls.size) // 토큰 교환 → 사용자 정보
        val token = String(calls[0].body)
        assertTrue("client_secret=k-secret" in token)
        val info = calls[1]
        assertFalse(info.headers.joinToString { it.first + it.second } .contains("k-secret") || String(info.body).contains("k-secret"))
        assertTrue(info.headers.any { it.first.equals("authorization", true) && it.second.startsWith("Bearer ") })
        assertTrue(calls.none { it.target.contains("k-secret") })
    }
}
