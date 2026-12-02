package kr.co.sandcorp.kit.core.outbound

import java.net.IDN

// 주소 판정(순수) — URL 정규화·허용 계열·허용 목록. 벡터 `spec/vectors/core/outbound-addresses.json`.
// JDK 의 `InetAddress` 는 `127.1`·`2130706433` 같은 비표준 리터럴을 받아 주므로 쓰지 않고 표준 문법만 직접 읽는다.

/** IP 주소 바이트(4 또는 16). */
class Ip private constructor(val bytes: ByteArray) {
    val isV4: Boolean get() = bytes.size == 4

    override fun equals(other: Any?): Boolean = other is Ip && bytes.contentEquals(other.bytes)

    override fun hashCode(): Int = bytes.contentHashCode()

    override fun toString(): String = if (isV4) bytes.joinToString(".") { (it.toInt() and 0xff).toString() } else v6String()

    // RFC 5952 — 가장 긴(둘 이상) 0 덩이를 `::` 로.
    private fun v6String(): String {
        val groups = IntArray(8) { ((bytes[it * 2].toInt() and 0xff) shl 8) or (bytes[it * 2 + 1].toInt() and 0xff) }
        var bestStart = -1
        var bestLen = 0
        var i = 0
        while (i < 8) {
            if (groups[i] != 0) { i++; continue }
            var j = i
            while (j < 8 && groups[j] == 0) j++
            if (j - i > bestLen) { bestStart = i; bestLen = j - i }
            i = j
        }
        if (bestLen < 2) return groups.joinToString(":") { it.toString(16) }
        val head = groups.take(bestStart).joinToString(":") { it.toString(16) }
        val tail = groups.drop(bestStart + bestLen).joinToString(":") { it.toString(16) }
        return "$head::$tail"
    }

    /** `::ffff:a.b.c.d` 면 풀어 쓴 IPv4, 아니면 자기 자신. */
    fun unmapped(): Ip = if (!isV4 && (0 until 10).all { bytes[it].toInt() == 0 } && bytes[10].toInt() == -1 && bytes[11].toInt() == -1) {
        Ip(bytes.copyOfRange(12, 16))
    } else {
        this
    }

    companion object {
        private const val OCTET = "(25[0-5]|2[0-4]\\d|1\\d\\d|[1-9]\\d|\\d)"
        private val DOTTED = Regex("$OCTET(\\.$OCTET){3}")

        fun v4(text: String): Ip? = if (DOTTED.matches(text)) Ip(text.split('.').map { it.toInt().toByte() }.toByteArray()) else null

        /** IPv6 문법(압축 `::`·끝 IPv4 허용, zone id 불가). */
        fun v6(text: String): Ip? {
            if (text.isEmpty() || '%' in text) return null
            var body = text
            var tail: ByteArray? = null
            val lastColon = body.lastIndexOf(':')
            if (lastColon >= 0 && '.' in body.substring(lastColon + 1)) {
                tail = v4(body.substring(lastColon + 1))?.bytes ?: return null
                body = body.substring(0, lastColon + 1) + "0:0"
            }
            val doubled = body.indexOf("::")
            if (doubled >= 0 && body.indexOf("::", doubled + 1) >= 0) return null
            val groups: List<Int> = if (doubled >= 0) {
                val left = body.substring(0, doubled).let { if (it.isEmpty()) emptyList() else it.split(':') }
                val right = body.substring(doubled + 2).let { if (it.isEmpty()) emptyList() else it.split(':') }
                if (left.size + right.size > 7) return null
                (left.map { hex(it) ?: return null } + List(8 - left.size - right.size) { 0 } + right.map { hex(it) ?: return null })
            } else {
                val all = body.split(':')
                if (all.size != 8) return null
                all.map { hex(it) ?: return null }
            }
            val out = ByteArray(16)
            groups.forEachIndexed { index, value ->
                out[index * 2] = (value shr 8).toByte()
                out[index * 2 + 1] = value.toByte()
            }
            if (tail != null) tail.copyInto(out, 12)
            return Ip(out)
        }

        private fun hex(group: String): Int? = if (group.length in 1..4 && group.all { it in '0'..'9' || it in 'a'..'f' || it in 'A'..'F' }) group.toInt(16) else null

        /** 표준 문법의 리터럴 하나. 아니면 null. */
        fun parse(text: String): Ip? = v4(text) ?: v6(text)

        fun ofBytes(bytes: ByteArray): Ip = Ip(bytes.copyOf())
    }
}

private fun Ip.inNet(net: String, prefix: Int): Boolean {
    val base = Ip.parse(net)!!
    if (base.isV4 != isV4) return false
    var left = prefix
    for (i in bytes.indices) {
        if (left <= 0) break
        val mask = if (left >= 8) 0xff else (0xff shl (8 - left)) and 0xff
        if ((bytes[i].toInt() and mask) != (base.bytes[i].toInt() and mask)) return false
        left -= 8
    }
    return true
}

// IPv4 비전역(Python `is_global` 거짓과 같은 대역) — 사설·루프백·링크 로컬·문서용·공유(CGNAT)·벤치마크·예약·방송.
private val V4_NOT_GLOBAL = listOf(
    "0.0.0.0" to 8, "10.0.0.0" to 8, "100.64.0.0" to 10, "127.0.0.0" to 8, "169.254.0.0" to 16, "172.16.0.0" to 12, "192.0.0.0" to 24,
    "192.0.2.0" to 24, "192.168.0.0" to 16, "198.18.0.0" to 15, "198.51.100.0" to 24, "203.0.113.0" to 24, "224.0.0.0" to 4, "240.0.0.0" to 4,
)
private val V4_GLOBAL_EXCEPTIONS = listOf("192.0.0.9" to 32, "192.0.0.10" to 32)

// IPv6 — 전역 유니캐스트 2000::/3 안에서도 거르는 대역과 전환 대역(풀어 다시 판정하지 않고 거부한다).
private val V6_NOT_GLOBAL = listOf(
    "2001::" to 23, "2001:db8::" to 32, "2001:10::" to 28, "2002::" to 16, "3fff::" to 20,
    "64:ff9b::" to 96, "64:ff9b:1::" to 48, "::" to 96,
)
private val V6_GLOBAL_EXCEPTIONS = listOf(
    "2001:1::1" to 128, "2001:1::2" to 128, "2001:3::" to 32, "2001:4:112::" to 48, "2001:20::" to 28, "2001:30::" to 28,
)

/** 허용 계열인가. IPv4 매핑(`::ffff:0:0/96`)은 IPv4 로 풀어 판정한다. */
fun allowedAddress(ip: Ip): Boolean {
    val addr = ip.unmapped()
    if (addr.isV4) {
        if (V4_GLOBAL_EXCEPTIONS.any { addr.inNet(it.first, it.second) }) return true
        return V4_NOT_GLOBAL.none { addr.inNet(it.first, it.second) } && !addr.inNet("255.255.255.255", 32)
    }
    if (!addr.inNet("2000::", 3)) return false
    if (V6_GLOBAL_EXCEPTIONS.any { addr.inNet(it.first, it.second) }) return true
    return V6_NOT_GLOBAL.none { addr.inNet(it.first, it.second) }
}

/**
 * 해석 결과 전부를 판정한다 — 하나라도 허용 계열 밖이면 전부 거부(혼합 DNS).
 *
 * 빈 답은 해석 실패(`OutboundFailed(resolve, none, dns)` — 재시도), 허용 계열 밖은 거부 `private_address`.
 * [trusted](허용 목록 출처)면 계열을 보지 않는다.
 */
fun checkAnswer(answer: List<String>, trusted: Boolean = false): List<Ip> {
    if (answer.isEmpty()) throw OutboundFailed(Stage.RESOLVE, Effect.NONE, "dns")
    return answer.map { text ->
        val ip = Ip.parse(text) ?: throw OutboundRefused(RefusalReason.PRIVATE_ADDRESS) // zone id·비표준 리터럴
        if (!trusted && !allowedAddress(ip)) throw OutboundRefused(RefusalReason.PRIVATE_ADDRESS)
        ip
    }
}

/** 정규화한 URL. */
data class OutboundUrl(
    val scheme: String,
    /** IDNA·소문자 이름 또는 IP 문자열(괄호 없음). */
    val host: String,
    val port: Int,
    val path: String,
    val query: String,
    val literal: Ip?,
) {
    val origin: String get() = "$scheme://${if (literal != null && !literal.isV4) "[$host]" else host}:$port"
    val target: String get() = path + if (query.isNotEmpty()) "?$query" else ""
}

private val DEFAULT_PORT = mapOf("https" to 443, "http" to 80)
private val NUMERIC_LABEL = Regex("(0x[0-9a-f]*|\\d+)", RegexOption.IGNORE_CASE)
private val LABEL = Regex("[a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?")
private val SCHEME = Regex("^([A-Za-z][A-Za-z0-9+.\\-]*):")

/** URL 을 정규화한다. 문법이 틀리면 [OutboundRefused]`(scheme|userinfo|host|port)`. */
fun parseOutboundUrl(url: String): OutboundUrl {
    val scheme = (SCHEME.find(url)?.groupValues?.get(1) ?: throw OutboundRefused(RefusalReason.SCHEME)).lowercase()
    if (scheme !in DEFAULT_PORT) throw OutboundRefused(RefusalReason.SCHEME)
    val rest = url.substring(scheme.length + 1)
    if (!rest.startsWith("//")) throw OutboundRefused(RefusalReason.HOST)
    val afterSlashes = rest.substring(2)
    val netEnd = afterSlashes.indexOfFirst { it == '/' || it == '?' || it == '#' }.let { if (it < 0) afterSlashes.length else it }
    val netloc = afterSlashes.substring(0, netEnd)
    var remainder = afterSlashes.substring(netEnd).substringBefore('#')
    val query = if ('?' in remainder) remainder.substringAfter('?') else ""
    remainder = remainder.substringBefore('?')
    if ('@' in netloc) throw OutboundRefused(RefusalReason.USERINFO)
    if ('%' in netloc) throw OutboundRefused(RefusalReason.HOST)
    val bracket = netloc.startsWith("[")
    val hostText: String
    val portText: String
    if (bracket) {
        val close = netloc.indexOf(']')
        if (close < 0) throw OutboundRefused(RefusalReason.HOST)
        hostText = netloc.substring(1, close)
        val after = netloc.substring(close + 1)
        if (after.isNotEmpty() && !after.startsWith(":")) throw OutboundRefused(RefusalReason.HOST)
        portText = after.removePrefix(":")
    } else {
        hostText = netloc.substringBefore(':')
        portText = if (':' in netloc) netloc.substringAfter(':') else ""
    }
    if (hostText.isEmpty()) throw OutboundRefused(RefusalReason.HOST)
    val port: Int? = when {
        portText.isEmpty() -> null
        portText.all { it in '0'..'9' } && portText.length <= 5 && portText.toInt() <= 65535 -> portText.toInt()
        else -> throw OutboundRefused(RefusalReason.PORT)
    }
    if (port == 0) throw OutboundRefused(RefusalReason.PORT)
    val (host, literal) = normalizeHost(hostText.lowercase(), bracket)
    return OutboundUrl(scheme, host, port ?: DEFAULT_PORT.getValue(scheme), remainder.ifEmpty { "/" }, query, literal)
}

private fun normalizeHost(hostname: String, bracket: Boolean): Pair<String, Ip?> {
    if (bracket) {
        val v6 = Ip.v6(hostname) ?: throw OutboundRefused(RefusalReason.HOST)
        return v6.toString() to v6
    }
    Ip.v4(hostname)?.let { return it.toString() to it }
    val name = hostname.removeSuffix(".")
    if (NUMERIC_LABEL.matches(name.split('.').last())) throw OutboundRefused(RefusalReason.HOST)
    val ascii = try {
        IDN.toASCII(name, IDN.ALLOW_UNASSIGNED).lowercase()
    } catch (_: IllegalArgumentException) {
        throw OutboundRefused(RefusalReason.HOST)
    }
    if (!ascii.split('.').all { LABEL.matches(it) }) throw OutboundRefused(RefusalReason.HOST)
    return ascii to null
}
