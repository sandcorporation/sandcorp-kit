package kr.co.sandcorp.kit.core.outbound

import kr.co.sandcorp.kit.core.effects.guardEffect
import kr.co.sandcorp.kit.core.errors.KitConfigError
import tools.jackson.databind.JsonNode
import tools.jackson.databind.json.JsonMapper
import java.net.URI
import java.net.URLEncoder

// 전송기 — `public`(바깥 입력 주소)·`configured`(배포 설정 출처). spec/modules/core.md 「안전한 외부 HTTP」.
//
// 호출 단위 효과: 첫 홉에서 거부되면 [OutboundRefused](바이트 0). 앞 홉이 요청 바이트를 이미 썼는데 뒤 홉이 거부·실패하면
// `OutboundFailed(stage=redirect, effect=possible)`.

private val REDIRECTS = setOf(301, 302, 303, 307, 308)
private val ALWAYS_SECRET = setOf("authorization", "cookie", "proxy-authorization")
private val MAPPER: JsonMapper = JsonMapper.builder().build()

/** 비밀이 실릴 정확한 요청 — 출처(`scheme://host:port`)·메서드·경로(접두어 아님, 쿼리 제외). */
data class Target(val origin: String, val method: String, val path: String) {
    companion object {
        fun of(origin: String, method: String, path: String = "/"): Target =
            Target(parseOutboundUrl(origin).origin, method.uppercase(), path.ifEmpty { "/" })
    }
}

private fun targets(to: Collection<Target>): Set<Target> {
    if (to.isEmpty()) throw KitConfigError("비밀에는 대상 Target 이 하나 이상 있어야 한다")
    return to.toSet()
}

/** 비밀 — 대상 요청에만 실린다. `toString` 에 값을 드러내지 않는다. */
sealed class Credential(to: Collection<Target>) {
    val to: Set<Target> = targets(to)

    override fun toString(): String = "${javaClass.simpleName}(to=${to.map { it.toString() }.sorted()})"
}

/** 비밀 머리(`x-api-key` 등) — 대상 요청에만. */
class Header(val name: String, val value: String, to: Collection<Target>) : Credential(to) {
    constructor(name: String, value: String, to: Target) : this(name, value, listOf(to))
}

/** 폼 본문 비밀 칸(`client_secret` 등) — 대상 요청의 폼에만. */
class FormField(val name: String, val value: String, to: Collection<Target>) : Credential(to) {
    constructor(name: String, value: String, to: Target) : this(name, value, listOf(to))
}

/** 요청마다 다른 서명 머리(HMAC 등). [sign] 은 보낼 때마다 한 번 (메서드, 경로, 본문) → 더할 머리. */
class Signer(val sign: (String, String, ByteArray) -> Map<String, String>, to: Collection<Target>) : Credential(to) {
    constructor(to: Target, sign: (String, String, ByteArray) -> Map<String, String>) : this(sign, listOf(to))
}

/** 요청 본문 — JSON·폼·원본 바이트 중 하나. */
sealed interface Payload {
    class Json(val value: Any?) : Payload

    class Form(val fields: Map<String, String>) : Payload

    class Bytes(val data: ByteArray) : Payload
}

/** [headers] 이름은 소문자, [url] 은 마지막 홉. */
class Reply(val status: Int, val headers: Map<String, String>, val body: ByteArray, val url: String) {
    /** 본문 JSON. 형식 오류는 `OutboundFailed(decode, possible)`(효과는 났을 수 있다). */
    fun json(): JsonNode = try {
        MAPPER.readTree(body)
    } catch (_: RuntimeException) {
        throw OutboundFailed(Stage.DECODE, Effect.POSSIBLE, "json")
    }

    fun text(): String = body.toString(Charsets.UTF_8)
}

private class Prepared(
    val url: OutboundUrl,
    val trusted: Boolean,
    val headers: List<Pair<String, String>>,
    val body: ByteArray,
    val signers: List<Signer>,
) {
    override fun toString(): String = "Prepared($url, trusted=$trusted, ${maskedRequest(headers, body)}, signers=$signers)"
}

/** 바깥 HTTP 의 유일한 길. [publicTransmitter]·[configuredTransmitter] 로 만든다. */
class Transmitter internal constructor(
    val name: String,
    private val origins: Set<String>?,
    val limits: Limits,
    private val credentials: List<Credential>,
    private val bearerTo: Set<Target>,
    val network: Network,
    private val allowList: () -> Set<String>,
) {
    val isPublic: Boolean get() = origins == null

    override fun toString(): String = if (origins == null) "<Transmitter public>" else "<Transmitter configured($name)>"

    /**
     * 요청 하나. 거부는 [OutboundRefused](바이트 0), 실패는 [OutboundFailed]`(stage, effect)`.
     *
     * HTTP 상태는 무엇이든 [Reply] 로 돌려준다. `public` 은 GET·HEAD 의 3xx 만 `limits.redirects` 만큼 따른다
     * (그 뒤의 3xx 는 그대로), `configured` 는 따르지 않는다.
     */
    fun fetch(
        url: String,
        method: String = "GET",
        headers: Map<String, String> = emptyMap(),
        payload: Payload? = null,
        bearer: String? = null,
    ): Reply {
        guardEffect("전송기 fetch")
        val verb = method.uppercase()
        val deadline = network.monotonic() + limits.total
        val allow = allowList()
        var current = url
        var hop = 0
        var wrote = false
        while (true) {
            val raw = try {
                val prepared = prepare(current, verb, headers, payload, bearer, allow)
                val ip = address(prepared, deadline)
                send(prepared, verb, ip, deadline)
            } catch (refused: OutboundRefused) {
                if (!wrote) throw refused
                throw OutboundFailed(Stage.REDIRECT, Effect.POSSIBLE, refused.reason.wire).also { it.initCause(refused) }
            } catch (failed: OutboundFailed) {
                if (wrote && failed.effect == Effect.NONE) {
                    throw OutboundFailed(Stage.REDIRECT, Effect.POSSIBLE, failed.reason).also { it.initCause(failed) }
                }
                throw failed
            }
            wrote = true
            if (network.monotonic() > deadline) throw OutboundFailed(Stage.BODY, Effect.POSSIBLE, "timeout")
            val encoding = (raw.headers["content-encoding"] ?: "identity").trim().lowercase()
            if (encoding != "" && encoding != "identity") throw OutboundFailed(Stage.DECODE, Effect.POSSIBLE, "encoding")
            val location = raw.headers["location"]
            if (isPublic && verb in listOf("GET", "HEAD") && raw.status in REDIRECTS && !location.isNullOrEmpty() && hop < limits.redirects) {
                current = URI.create(current).resolve(location).toString()
                hop++
                continue
            }
            return Reply(raw.status, raw.headers, raw.body, current)
        }
    }

    private fun prepare(
        url: String,
        method: String,
        headers: Map<String, String>,
        payload: Payload?,
        bearer: String?,
        allow: Set<String>,
    ): Prepared {
        val parsed = parseOutboundUrl(url)
        val origin = parsed.origin
        val trusted = origins != null && origin in allow // 허용 목록은 configured 에만
        val forbidden = ALWAYS_SECRET + credentials.filterIsInstance<Header>().map { it.name.lowercase() }
        if (headers.keys.any { it.lowercase() in forbidden }) throw OutboundRefused(RefusalReason.CREDENTIALS)
        val formSecrets = credentials.filterIsInstance<FormField>().map { it.name }.toSet()
        if (payload is Payload.Form && payload.fields.keys.any { it in formSecrets }) throw OutboundRefused(RefusalReason.CREDENTIALS)
        val json = (payload as? Payload.Json)?.value
        if (json is Map<*, *> && json.keys.any { it in formSecrets }) throw OutboundRefused(RefusalReason.CREDENTIALS)
        if (origins == null) {
            if (bearer != null) throw OutboundRefused(RefusalReason.CREDENTIALS)
            if (!trusted && parsed.scheme != "https") throw OutboundRefused(RefusalReason.SCHEME)
            if (!trusted && parsed.port != 443) throw OutboundRefused(RefusalReason.PORT)
        } else {
            if (origin !in origins) {
                // 교차 출처 판정을 먼저 — 비밀이 필요한 요청을 비밀 없이 보내지 않는다.
                throw OutboundRefused(if (bearer != null) RefusalReason.CREDENTIALS else RefusalReason.ORIGIN)
            }
            if (bearer != null && Target(origin, method, parsed.path) !in bearerTo) throw OutboundRefused(RefusalReason.CREDENTIALS)
            if (!trusted && parsed.scheme != "https") throw OutboundRefused(RefusalReason.SCHEME)
        }
        val target = Target(origin, method, parsed.path)
        val mine = credentials.filter { target in it.to }
        val out = mutableListOf("Accept-Encoding" to "identity")
        out += headers.entries.map { it.key to it.value }
        out += mine.filterIsInstance<Header>().map { it.name to it.value }
        if (bearer != null) out += "Authorization" to "Bearer $bearer"
        var body = ByteArray(0)
        when (payload) {
            is Payload.Form -> {
                val fields = payload.fields + mine.filterIsInstance<FormField>().associate { it.name to it.value }
                body = urlencode(fields).toByteArray()
                out += "Content-Type" to "application/x-www-form-urlencoded"
            }
            is Payload.Json -> {
                body = MAPPER.writeValueAsBytes(payload.value)
                out += "Content-Type" to "application/json"
            }
            is Payload.Bytes -> body = payload.data
            null -> Unit
        }
        return Prepared(parsed, trusted, out, body, mine.filterIsInstance<Signer>())
    }

    private fun address(prepared: Prepared, deadline: Double): Ip {
        val url = prepared.url
        val answer = if (url.literal != null) listOf(url.literal.toString()) else network.resolve(url.host, url.port, deadline)
        return checkAnswer(answer, trusted = prepared.trusted).first() // 재결속 막기 — 해석은 한 번, 첫 IP
    }

    private fun send(prepared: Prepared, method: String, ip: Ip, deadline: Double): RawReply {
        val remaining = deadline - network.monotonic()
        if (remaining <= 0) throw OutboundFailed(Stage.CONNECT, Effect.NONE, "timeout")
        val url = prepared.url
        val headers = prepared.headers.toMutableList()
        for (signer in prepared.signers) headers += signer.sign(method, url.path, prepared.body).entries.map { it.key to it.value }
        if (prepared.body.isNotEmpty() || method in listOf("POST", "PUT", "PATCH")) headers += "Content-Length" to prepared.body.size.toString()
        val request = Request(
            ip = ip.toString(), scheme = url.scheme, host = url.host, port = url.port, method = method, target = url.target,
            headers = headers, body = prepared.body, connectTimeout = minOf(limits.connect, remaining), deadline = deadline, maxBytes = limits.maxBytes,
        )
        return network.connector.send(request)
    }
}

/** `application/x-www-form-urlencoded` — 공백은 `+`, 안전한 글자는 `-._~` 와 영숫자. */
fun urlencode(fields: Map<String, String>): String = fields.entries.joinToString("&") { (k, v) -> "${formQuote(k)}=${formQuote(v)}" }

private fun formQuote(text: String): String = URLEncoder.encode(text, Charsets.UTF_8).replace("*", "%2A").replace("%7E", "~")

/**
 * 바깥 입력 주소용 — https·443·공인 주소만, 자격증명 없음. 허용 목록을 보지 않는다(302 로 따라간 홉 포함 — 허용 목록은 배포 설정 출처
 * `configured` 에만).
 */
fun publicTransmitter(limits: Limits = Limits.METADATA, network: Network = Network()): Transmitter =
    Transmitter("public", null, limits, emptyList(), emptySet(), network) { emptySet() }

/** 배포 설정에서 발급하는 전송기. 비밀마다 대상 [Target] 의 출처는 [origins] 안이어야 한다. [allow] 는 `OUTBOUND.ALLOW` 의 정확한 출처들. */
fun configuredTransmitter(
    name: String,
    origins: Collection<String>,
    limits: Limits,
    credentials: List<Credential> = emptyList(),
    bearerTo: Collection<Target> = emptyList(),
    network: Network = Network(),
    allow: () -> Set<String> = { emptySet() },
): Transmitter {
    val exact = origins.map { parseOutboundUrl(it).origin }.toSet()
    if (exact.isEmpty()) throw KitConfigError("전송기 $name: origins 가 비었다")
    for (target in credentials.flatMap { it.to } + bearerTo) {
        if (target.origin !in exact) throw KitConfigError("전송기 $name: 비밀 대상 ${target.origin} 이 origins 밖이다")
    }
    return Transmitter(name, exact, limits, credentials.toList(), bearerTo.toSet(), network, allow)
}

/** `OUTBOUND.ALLOW` 설정값을 정확한 출처 집합으로. */
fun allowedOrigins(origins: Collection<String>): Set<String> = origins.map { parseOutboundUrl(it).origin }.toSet()
