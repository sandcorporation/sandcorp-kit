package kr.co.sandcorp.kit.core.outbound.testing

import kr.co.sandcorp.kit.core.outbound.Connector
import kr.co.sandcorp.kit.core.outbound.Credential
import kr.co.sandcorp.kit.core.outbound.Effect
import kr.co.sandcorp.kit.core.outbound.Ip
import kr.co.sandcorp.kit.core.outbound.Limits
import kr.co.sandcorp.kit.core.outbound.Network
import kr.co.sandcorp.kit.core.outbound.OutboundFailed
import kr.co.sandcorp.kit.core.outbound.RawReply
import kr.co.sandcorp.kit.core.outbound.Request
import kr.co.sandcorp.kit.core.outbound.ResolverPool
import kr.co.sandcorp.kit.core.outbound.Stage
import kr.co.sandcorp.kit.core.outbound.Target
import kr.co.sandcorp.kit.core.outbound.Transmitter
import kr.co.sandcorp.kit.core.outbound.configuredTransmitter
import kr.co.sandcorp.kit.core.outbound.effectOf
import kr.co.sandcorp.kit.core.outbound.parseOutboundUrl
import kr.co.sandcorp.kit.core.outbound.publicTransmitter
import java.io.IOException

// `FakeNetwork` — 해석기·연결기·단조 시계를 함께 바꾸는 시험 네트워크(실네트워크 없음).
//
//     val net = FakeNetwork(mapOf("api.example" to listOf("93.184.215.14")))
//     net.reply("https://api.example/v1/x", body = "{}".toByteArray())
//     val t = net.configured("svc", origins = listOf("https://api.example"), limits = Limits.API)
//
// 응답 고정본은 (IP, 이름, 경로)마다다. `route` 는 고정본 대신 요청을 받아 [FakeReply] 를 만드는 함수를 건다. `fail` 로 단계별 실패
// (`connect`·`tls`·`send`·`headers`·`body` — `body` 는 응답 머리 뒤 끊김), `seconds` 로 느린 흘림(가짜 시계를 그만큼 민다), 큰 `body`
// 로 크기 초과, `Content-Encoding: gzip` 머리로 압축을 흉내 낸다.

class FakeReply(
    val status: Int = 200,
    val headers: Map<String, String> = emptyMap(),
    val body: ByteArray = ByteArray(0),
    val seconds: Double = 0.0,
    val fail: Stage? = null,
    val reason: String = "reset",
)

typealias Handler = (Request) -> FakeReply

class FakeNetwork(dns: Map<String, List<String>?> = emptyMap(), val pool: ResolverPool = ResolverPool(4, 16)) {
    private val answers: MutableMap<String, MutableList<List<String>?>> = dns.mapValues { mutableListOf(it.value) }.toMutableMap()
    private val replies = mutableMapOf<Triple<String, String, String>, Any>()
    val calls = mutableListOf<Request>()
    val resolved = mutableListOf<String>()
    var clock = 0.0

    /** 해석할 때마다 차례로 낸다(마지막 답은 계속). */
    fun answers(host: String, vararg list: List<String>?) {
        answers[host] = list.toMutableList()
    }

    /** 이름이 아직 없을 때만 주소를 둔다(시험이 먼저 정한 `dns` 를 덮지 않는다). */
    fun addHost(host: String, addresses: List<String>) {
        answers.getOrPut(host) { mutableListOf(addresses) }
    }

    fun reply(
        url: String,
        ip: String? = null,
        status: Int = 200,
        headers: Map<String, String> = emptyMap(),
        body: ByteArray = ByteArray(0),
        seconds: Double = 0.0,
        fail: Stage? = null,
        reason: String = "reset",
    ) {
        replies[key(url, ip)] = FakeReply(status, headers, body, seconds, fail, reason)
    }

    /** 그 주소의 요청을 [handler] 가 받아 답한다(같은 열쇠의 `reply` 를 바꾼다). */
    fun route(url: String, ip: String? = null, handler: Handler) {
        replies[key(url, ip)] = handler
    }

    private fun key(url: String, ip: String?): Triple<String, String, String> {
        val parsed = parseOutboundUrl(url)
        val resolvedIp = ip ?: answers[parsed.host]?.firstOrNull()?.firstOrNull() ?: parsed.host
        return Triple(ipKey(resolvedIp), parsed.host, parsed.path)
    }

    private fun resolve(host: String, @Suppress("UNUSED_PARAMETER") port: Int): List<String> = synchronized(this) {
        resolved += host
        val queue = answers[host]
        if (queue.isNullOrEmpty()) throw IOException("해석 실패: $host")
        val answer = if (queue.size > 1) queue.removeAt(0) else queue[0]
        answer?.toList() ?: throw IOException("해석 실패: $host")
    }

    @Suppress("UNCHECKED_CAST")
    private fun connect(request: Request): RawReply {
        val path = request.target.substringBefore('?')
        val stored = replies[Triple(ipKey(request.ip), request.host, path)] ?: throw OutboundFailed(Stage.CONNECT, Effect.NONE, "refused")
        val found = stored as? FakeReply ?: (stored as Handler)(request)
        if (found.fail == Stage.CONNECT || found.fail == Stage.TLS) throw OutboundFailed(found.fail, Effect.NONE, found.reason)
        synchronized(this) { calls += request } // 요청 바이트가 나갔다
        if (found.fail == Stage.SEND || found.fail == Stage.HEADERS) throw OutboundFailed(found.fail, effectOf(found.fail), found.reason)
        clock += found.seconds
        if (clock > request.deadline) throw OutboundFailed(Stage.BODY, Effect.POSSIBLE, "timeout")
        if (found.fail == Stage.BODY) throw OutboundFailed(Stage.BODY, Effect.POSSIBLE, found.reason)
        if (found.body.size > request.maxBytes) throw OutboundFailed(Stage.BODY, Effect.POSSIBLE, "too_large")
        return RawReply(found.status, found.headers.mapKeys { it.key.lowercase() }, found.body)
    }

    /** 요청 바이트를 받은 IP 들(연결 0 확인용). */
    val connections: List<String> get() = calls.map { it.ip }

    fun headersOf(index: Int): Map<String, String> = calls[index].headers.associate { it.first.lowercase() to it.second }

    val network: Network get() = Network({ host, port -> resolve(host, port) }, Connector { connect(it) }, { clock }, pool)

    fun public(limits: Limits = Limits.METADATA): Transmitter = publicTransmitter(limits, network)

    fun configured(
        name: String,
        origins: Collection<String>,
        limits: Limits = Limits.API,
        credentials: List<Credential> = emptyList(),
        bearerTo: Collection<Target> = emptyList(),
        allow: Set<String> = emptySet(),
    ): Transmitter = configuredTransmitter(name, origins, limits, credentials, bearerTo, network) { allow }
}

/** IP 표기를 맞춘다 — 같은 주소의 다른 표기를 한 열쇠로. */
private fun ipKey(text: String): String = Ip.parse(text)?.unmapped()?.toString() ?: text
