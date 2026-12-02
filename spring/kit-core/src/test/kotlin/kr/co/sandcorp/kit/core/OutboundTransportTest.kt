package kr.co.sandcorp.kit.core

import com.sun.net.httpserver.HttpServer
import kr.co.sandcorp.kit.core.effects.SubscriberSideEffect
import kr.co.sandcorp.kit.core.effects.delivering
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.Transient
import kr.co.sandcorp.kit.core.outbound.FormField
import kr.co.sandcorp.kit.core.outbound.Header
import kr.co.sandcorp.kit.core.outbound.Limits
import kr.co.sandcorp.kit.core.outbound.Network
import kr.co.sandcorp.kit.core.outbound.OutboundFailed
import kr.co.sandcorp.kit.core.outbound.OutboundRefused
import kr.co.sandcorp.kit.core.outbound.Payload
import kr.co.sandcorp.kit.core.outbound.Resolver
import kr.co.sandcorp.kit.core.outbound.ResolverPool
import kr.co.sandcorp.kit.core.outbound.Signer
import kr.co.sandcorp.kit.core.outbound.Stage
import kr.co.sandcorp.kit.core.outbound.Target
import kr.co.sandcorp.kit.core.outbound.allowedOrigins
import kr.co.sandcorp.kit.core.outbound.configuredTransmitter
import kr.co.sandcorp.kit.core.outbound.publicTransmitter
import kr.co.sandcorp.kit.core.outbound.testing.FakeNetwork
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import java.net.InetAddress
import java.net.InetSocketAddress
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/** 안전한 외부 HTTP — 전송기(비밀 주입·리다이렉트·재결속·실패 단계)와 실소켓. 주소 판정은 `OutboundAddressVectorsTest`. */
class OutboundTransportTest {
    private val publicIp = "93.184.215.14"
    private val api = "https://api.example"
    private val json = "{\"ok\":true}".toByteArray()

    private fun net(vararg dns: Pair<String, List<String>?>) = FakeNetwork(mapOf("api.example" to listOf(publicIp)) + dns)

    private inline fun <reified T : Throwable> refused(block: () -> Unit): T = assertThrows<T> { block() }

    // --- 주소 ---

    @Test
    fun `사설 주소로 풀리면 연결하지 않는다`() {
        val net = net("evil.example" to listOf("10.0.0.1"))
        net.reply("https://evil.example/x", ip = "10.0.0.1")
        val refused = refused<OutboundRefused> { net.public().fetch("https://evil.example/x") }
        assertEquals("private_address", refused.reason.wire)
        assertEquals("outbound_refused", refused.code)
        assertEquals(emptyList<String>(), net.connections)
    }

    @Test
    fun `재결속 — 해석은 한 번이고 첫 주소로만 연결한다`() {
        val net = net()
        net.answers("rebind.example", listOf(publicIp), listOf("127.0.0.1"))
        net.reply("https://rebind.example/x", ip = publicIp)
        assertEquals(200, net.public().fetch("https://rebind.example/x").status)
        assertEquals(listOf("rebind.example"), net.resolved)
        assertEquals(listOf(publicIp), net.connections)
    }

    @Test
    fun `해석 실패는 거부가 아니라 바이트 0 의 일시 실패다`() {
        val failed = refused<OutboundFailed> { net("gone.example" to null).public().fetch("https://gone.example/") }
        assertEquals(Triple("resolve", "none", "dns"), Triple(failed.stage.wire, failed.effect.wire, failed.reason))
        assertTrue(Transient::class.java.isInstance(failed))
    }

    @Test
    fun `public 은 https 와 443 만`() {
        val net = net()
        for ((url, reason) in listOf("http://api.example/" to "scheme", "https://api.example:8443/" to "port")) {
            assertEquals(reason, refused<OutboundRefused> { net.public().fetch(url) }.reason.wire)
        }
        assertEquals(emptyList<String>(), net.connections)
    }

    @Test
    fun `허용 목록은 configured 의 정확한 출처에만 사설 http 를 연다`() {
        val net = FakeNetwork(mapOf("issuer.local" to listOf("10.0.0.5")))
        net.reply("http://issuer.local:8080/jwks", ip = "10.0.0.5", body = "{\"keys\":[]}".toByteArray())
        val closed = net.configured("issuer", listOf("http://issuer.local:8080"))
        assertEquals("scheme", refused<OutboundRefused> { closed.fetch("http://issuer.local:8080/jwks") }.reason.wire)
        val open = net.configured("issuer", listOf("http://issuer.local:8080"), allow = allowedOrigins(listOf("http://issuer.local:8080")))
        assertEquals("keys", open.fetch("http://issuer.local:8080/jwks").json().propertyNames().single())
        // 다른 포트(public)는 허용 목록 밖
        assertEquals("private_address", refused<OutboundRefused> { net.public().fetch("https://issuer.local/jwks") }.reason.wire)
    }

    @Test
    fun `허용 목록은 public 에 걸리지 않고 리다이렉트로 들어가도 거부된다`() {
        val net = net("issuer.local" to listOf("10.0.0.5"))
        net.reply("https://issuer.local/jwks", ip = "10.0.0.5")
        net.reply("$api/start", status = 302, headers = mapOf("Location" to "https://issuer.local/x"))
        net.reply("https://issuer.local/x", ip = "10.0.0.5")
        assertEquals("private_address", refused<OutboundRefused> { net.public().fetch("https://issuer.local/jwks") }.reason.wire)
        val failed = refused<OutboundFailed> { net.public().fetch("$api/start") }
        assertEquals(Pair("redirect", "private_address"), Pair(failed.stage.wire, failed.reason))
        assertEquals(1, net.calls.size)
    }

    @Test
    fun `configured 는 다른 출처를 거부한다`() {
        val net = net("other.example" to listOf(publicIp))
        assertEquals("origin", refused<OutboundRefused> { net.configured("svc", listOf(api)).fetch("https://other.example/x") }.reason.wire)
        assertEquals(emptyList<String>(), net.connections)
    }

    // --- 비밀 ---

    private fun secretNet(): FakeNetwork = net().also { n ->
        for (path in listOf("/token", "/userinfo", "/other", "/v1/messages")) n.reply("$api$path", body = json)
    }

    @Test
    fun `비밀은 자기 대상 요청에만 실린다`() {
        val net = secretNet()
        val signed = mutableListOf<Triple<String, String, String>>()
        val t = net.configured(
            "svc", listOf(api),
            credentials = listOf(
                Header("x-api-key", "K", Target.of(api, "POST", "/v1/messages")),
                FormField("client_secret", "S", Target.of(api, "POST", "/token")),
                Signer(Target.of(api, "POST", "/other")) { method, path, body ->
                    signed += Triple(method, path, String(body))
                    mapOf("Authorization" to "HMAC ${signed.size}")
                },
            ),
            bearerTo = listOf(Target.of(api, "GET", "/userinfo")),
        )
        t.fetch("$api/v1/messages", "POST", payload = Payload.Json(mapOf("q" to 1)))
        t.fetch("$api/token", "POST", payload = Payload.Form(mapOf("code" to "c")))
        t.fetch("$api/userinfo", bearer = "TOKEN")
        t.fetch("$api/other", "POST", payload = Payload.Bytes("x".toByteArray()))
        t.fetch("$api/v1/messages?page=2", "GET") // 같은 경로, 다른 메서드 → 비밀 0
        val head = (0 until 5).map { net.headersOf(it) }
        assertEquals("K", head[0]["x-api-key"])
        assertFalse("authorization" in head[0])
        assertFalse(String(net.calls[0].body).contains("client_secret"))
        assertEquals("code=c&client_secret=S", String(net.calls[1].body))
        assertFalse("x-api-key" in head[1] || "authorization" in head[1])
        assertEquals("Bearer TOKEN", head[2]["authorization"])
        assertEquals("HMAC 1", head[3]["authorization"])
        assertEquals(listOf(Triple("POST", "/other", "x")), signed)
        assertFalse("x-api-key" in head[4] || "authorization" in head[4])
        assertTrue(head.all { it["accept-encoding"] == "identity" })
    }

    @Test
    fun `부른 쪽은 비밀 이름을 직접 넣을 수 없다`() {
        val net = secretNet()
        val t = net.configured(
            "svc", listOf(api),
            credentials = listOf(
                Header("x-api-key", "K", Target.of(api, "POST", "/v1/messages")),
                FormField("client_secret", "S", Target.of(api, "POST", "/token")),
            ),
        )
        val attempts = listOf<Pair<Map<String, String>, Payload?>>(
            mapOf("X-Api-Key" to "mine") to null,
            mapOf("Authorization" to "Bearer x") to null,
            mapOf("Cookie" to "a=b") to null,
            emptyMap<String, String>() to Payload.Form(mapOf("client_secret" to "mine")),
            emptyMap<String, String>() to Payload.Json(mapOf("client_secret" to "mine")),
        )
        for ((headers, payload) in attempts) {
            assertEquals("credentials", refused<OutboundRefused> { t.fetch("$api/token", "POST", headers, payload) }.reason.wire)
        }
        assertEquals(emptyList<String>(), net.connections)
    }

    @Test
    fun `bearer 는 자기 대상 밖이면 바이트 0 으로 거부된다`() {
        val net = secretNet()
        net.reply("https://other.example/userinfo", ip = publicIp)
        val t = net.configured("social", listOf(api), bearerTo = listOf(Target.of(api, "GET", "/userinfo")))
        for (url in listOf("$api/other", "https://other.example/userinfo")) {
            assertEquals("credentials", refused<OutboundRefused> { t.fetch(url, bearer = "TOKEN") }.reason.wire)
        }
        assertEquals("credentials", refused<OutboundRefused> { net.public().fetch("$api/userinfo", bearer = "TOKEN") }.reason.wire)
        assertEquals(emptyList<String>(), net.connections)
    }

    @Test
    fun `비밀 대상이 origins 밖이면 설정 오류다`() {
        assertThrows<KitConfigError> {
            net().configured("svc", listOf(api), credentials = listOf(Header("k", "v", Target.of("https://x.example", "GET", "/"))))
        }
    }

    @Test
    fun `비밀 값은 toString 에 나오지 않는다`() {
        val header = Header("x-api-key", "TOP-SECRET", Target.of(api, "POST", "/v1"))
        assertFalse("TOP-SECRET" in header.toString())
        assertFalse("secret" in net().configured("svc", listOf(api)).toString())
    }

    // --- 리다이렉트 ---

    @Test
    fun `public GET 은 리다이렉트를 따르되 홉마다 다시 검사한다`() {
        val net = net("cdn.example" to listOf(publicIp), "internal.example" to listOf("192.168.0.10"))
        net.reply("$api/a", status = 302, headers = mapOf("Location" to "https://cdn.example/b"))
        net.reply("https://cdn.example/b", body = json)
        assertEquals("https://cdn.example/b", net.public().fetch("$api/a").url)
        net.reply("$api/c", status = 302, headers = mapOf("Location" to "https://internal.example/meta"))
        val failed = refused<OutboundFailed> { net.public().fetch("$api/c") }
        assertEquals(Triple("redirect", "possible", "private_address"), Triple(failed.stage.wire, failed.effect.wire, failed.reason))
        assertFalse("192.168.0.10" in net.connections)
    }

    @Test
    fun `한도를 넘은 리다이렉트·POST·configured 는 3xx 를 그대로 돌려준다`() {
        val net = net()
        net.reply("$api/loop", status = 302, headers = mapOf("Location" to "$api/loop"))
        assertEquals(302, net.public(Limits.METADATA).fetch("$api/loop").status)
        assertEquals(4, net.calls.size) // 처음 + 리다이렉트 3
        assertEquals(302, net.public().fetch("$api/loop", "POST", payload = Payload.Json(emptyMap<String, String>())).status)
        assertEquals(302, net.configured("svc", listOf(api)).fetch("$api/loop").status)
        assertEquals(6, net.calls.size)
    }

    // --- 실패 단계·효과 ---

    @Test
    fun `실패 단계가 효과를 정한다`() {
        for ((fail, effect) in listOf(Stage.CONNECT to "none", Stage.TLS to "none", Stage.SEND to "possible", Stage.HEADERS to "possible", Stage.BODY to "possible")) {
            val net = net()
            net.reply("$api/x", fail = fail)
            val failed = refused<OutboundFailed> { net.configured("svc", listOf(api)).fetch("$api/x", "POST", payload = Payload.Json(emptyMap<String, String>())) }
            assertEquals(Pair(fail.wire, effect), Pair(failed.stage.wire, failed.effect.wire))
            assertEquals(Pair("outbound_failed", 503), Pair(failed.code, failed.status))
        }
    }

    @Test
    fun `총 마감을 넘기는 흘림은 possible timeout 이다`() {
        val net = net()
        net.reply("$api/slow", seconds = 5.5)
        val failed = refused<OutboundFailed> { net.public().fetch("$api/slow") }
        assertEquals(Triple("body", "possible", "timeout"), Triple(failed.stage.wire, failed.effect.wire, failed.reason))
    }

    @Test
    fun `압축 응답은 바이트가 나간 뒤 거부된다`() {
        val net = net()
        net.reply("$api/gz", headers = mapOf("Content-Encoding" to "gzip"), body = byteArrayOf(0x1f, 0x8b.toByte()))
        val failed = refused<OutboundFailed> { net.public().fetch("$api/gz") }
        assertEquals(Triple("decode", "possible", "encoding"), Triple(failed.stage.wire, failed.effect.wire, failed.reason))
    }

    @Test
    fun `본문 한도 초과와 잘못된 JSON`() {
        val net = net()
        net.reply("$api/big", body = ByteArray(64 * 1024 + 1) { ' '.code.toByte() })
        net.reply("$api/bad", body = "{nope".toByteArray())
        val big = refused<OutboundFailed> { net.public().fetch("$api/big") }
        assertEquals(Pair("body", "too_large"), Pair(big.stage.wire, big.reason))
        val bad = refused<OutboundFailed> { net.public().fetch("$api/bad").json() }
        assertEquals(Pair("decode", "possible"), Pair(bad.stage.wire, bad.effect.wire))
    }

    // --- 해석 마감·풀 ---

    @Test
    fun `느린 해석은 마감에서 끊는다`() {
        val release = CountDownLatch(1)
        val network = Network(resolver = Resolver { _, _ -> release.await(5, TimeUnit.SECONDS); listOf(publicIp) }, pool = ResolverPool(2, 2))
        val started = System.nanoTime()
        try {
            val failed = refused<OutboundFailed> { publicTransmitter(Limits(0.1, 0.15, 1024), network).fetch("$api/") }
            assertEquals(Triple("resolve", "none", "timeout"), Triple(failed.stage.wire, failed.effect.wire, failed.reason))
        } finally {
            release.countDown()
        }
        assertTrue((System.nanoTime() - started) / 1e9 < 1.0)
    }

    @Test
    fun `해석 풀은 차면 기다리지 않고 포화를 알리고 풀리면 돌아온다`() {
        val release = CountDownLatch(1)
        val resolver = Resolver { _, _ -> release.await(5, TimeUnit.SECONDS); listOf("10.0.0.1") }
        val pool = ResolverPool(threads = 2, queue = 1)
        val t = publicTransmitter(Limits(0.1, 0.05, 1024), Network(resolver = resolver, pool = pool))
        val reasons = (1..6).map { refused<OutboundFailed> { t.fetch("$api/") }.reason }
        assertTrue(pool.workers <= 2)
        assertEquals(List(3) { "timeout" }, reasons.take(3))
        assertEquals(List(3) { "saturated" }, reasons.drop(3))
        release.countDown()
        val until = System.nanoTime() + 2_000_000_000L
        while (pool.running > 0 && System.nanoTime() < until) Thread.sleep(10)
        val again = refused<OutboundRefused> { publicTransmitter(Limits(1.0, 1.0, 1024), Network(resolver = resolver, pool = pool)).fetch("$api/") }
        assertEquals("private_address", again.reason.wire)
        assertTrue(pool.workers <= 2)
    }

    @Test
    fun `Request 의 toString 은 머리 값과 본문을 드러내지 않는다`() {
        val request = kr.co.sandcorp.kit.core.outbound.Request(
            "203.0.113.7", "https", "api.vendor.test", 443, "POST", "/token",
            listOf("x-api-key" to "k-secret-1", "Authorization" to "Bearer t-secret-2"), "client_secret=c-secret-3".toByteArray(), 1.0, 2.0, 10,
        )
        val text = request.toString()
        assertFalse("secret" in text)
        assertTrue("x-api-key" in text && "Authorization" in text && "24 bytes" in text)
    }

    // --- 구독자 배달 중에는 막힌다 ---

    @Test
    fun `구독자 배달 중의 fetch 는 설정 오류다`() {
        val net = net()
        net.reply("$api/x")
        assertThrows<SubscriberSideEffect> { delivering("g", "k") { net.public().fetch("$api/x") } }
        assertEquals(emptyList<String>(), net.connections)
    }

    // --- 실소켓 ---

    private var server: HttpServer? = null

    @AfterEach
    fun stop() {
        server?.stop(0)
    }

    private fun serve(): Pair<HttpServer, Int> {
        val s = HttpServer.create(InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0)
        s.createContext("/echo") { ex ->
            val body = "host=${ex.requestHeaders.getFirst("Host")};len=${ex.requestBody.readAllBytes().size}".toByteArray()
            ex.sendResponseHeaders(200, 0) // 길이 0 → chunked
            ex.responseBody.use { it.write(body) }
        }
        s.createContext("/big") { ex ->
            val body = ByteArray(2048) { 'x'.code.toByte() }
            ex.sendResponseHeaders(200, body.size.toLong())
            ex.responseBody.use { it.write(body) }
        }
        s.start()
        server = s
        return s to s.address.port
    }

    @Test
    fun `실소켓은 검사한 IP 로 연결하고 원래 이름을 Host 로 보낸다`() {
        val (_, port) = serve()
        val origin = "http://pinned.test:$port"
        val network = Network(resolver = Resolver { _, _ -> listOf("127.0.0.1") })
        val t = configuredTransmitter("local", listOf(origin), Limits.API, network = network) { allowedOrigins(listOf(origin)) }
        val reply = t.fetch("$origin/echo", "POST", payload = Payload.Bytes("abc".toByteArray()))
        assertEquals(200, reply.status)
        assertEquals("host=pinned.test:$port;len=3", reply.text())
        val small = configuredTransmitter("local", listOf(origin), Limits(1.0, 5.0, 1024), network = network) { allowedOrigins(listOf(origin)) }
        val tooLarge = refused<OutboundFailed> { small.fetch("$origin/big") }
        assertEquals(Pair("body", "too_large"), Pair(tooLarge.stage.wire, tooLarge.reason))
    }

    @Test
    fun `허용 목록이 없으면 실소켓 http 는 바이트 0 으로 거부된다`() {
        val (_, port) = serve()
        val origin = "http://pinned.test:$port"
        val t = configuredTransmitter("local", listOf(origin), Limits.API, network = Network(resolver = Resolver { _, _ -> listOf("127.0.0.1") }))
        assertEquals("scheme", refused<OutboundRefused> { t.fetch("$origin/echo") }.reason.wire)
    }

    @Test
    fun `닫힌 포트는 연결 단계 효과 없음이다`() {
        val closed = java.net.ServerSocket(0, 1, InetAddress.getLoopbackAddress()).use { it.localPort }
        val origin = "http://pinned.test:$closed"
        val t = configuredTransmitter("local", listOf(origin), Limits.API, network = Network(resolver = Resolver { _, _ -> listOf("127.0.0.1") })) { allowedOrigins(listOf(origin)) }
        val failed = refused<OutboundFailed> { t.fetch("$origin/echo") }
        assertEquals(Pair("connect", "none"), Pair(failed.stage.wire, failed.effect.wire))
        assertTrue(failed.reason.isNotEmpty())
    }
}
