package kr.co.sandcorp.kit.audit

import java.math.BigDecimal
import java.security.MessageDigest
import java.time.Instant
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.time.temporal.Temporal

/** 감사 행의 해시·저장에 쓰는 JSON 값(null·참거짓·정수·문자열·배열·객체)의 변환 — `spec/modules/audit.md` 「해시 사슬」·「문자열의 NUL」. */
object AuditJson {
    const val NUL_MARK = "\\u0000" // 저장하지 못하는 NUL 대신 남기는 눈에 보이는 표지(6글자)
    const val MASK = "***"
    const val GENESIS = "0000000000000000000000000000000000000000000000000000000000000000"

    /** 해시 입력에 넣는 열(`row_hash` 는 빼고 `prev_hash` 는 넣는다). */
    val HASHED_FIELDS = listOf(
        "id", "chain", "chain_seq", "kind", "tenant", "at", "actor_sub", "actor_kind", "actor_display", "via", "action",
        "target_type", "target_id", "changes", "meta", "request_id", "ip", "result", "prev_hash",
    )

    private val AT_FORMAT = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSSSSS'Z'").withZone(ZoneOffset.UTC)

    /** `at` 표기: UTC, 마이크로초 6자리 고정. */
    fun formatAt(at: Instant): String = AT_FORMAT.format(at)

    /** 값을 JSON 값으로 — 실수·Decimal·UUID 는 문자열, 날짜·시각은 ISO 8601 문자열(언어마다 실수 표기가 달라 해시가 갈리지 않게). */
    fun jsonable(value: Any?): Any? = when (value) {
        null, is Boolean, is String -> value
        is Byte, is Short, is Int, is Long -> (value as Number).toLong()
        is Float, is Double, is BigDecimal, is java.util.UUID -> value.toString()
        is Instant -> value.toString()
        is Temporal -> value.toString()
        is Map<*, *> -> value.entries.associate { (k, v) -> k.toString() to jsonable(v) }
        is Iterable<*> -> value.map(::jsonable)
        is Array<*> -> value.map(::jsonable)
        is Enum<*> -> value.name
        else -> value.toString()
    }

    private fun text(value: String) = value.replace("\u0000", NUL_MARK)

    /**
     * 문자열(키·값, 중첩 포함)의 NUL 을 [NUL_MARK] 로 바꾼 사본. 객체의 키는 바꾼 뒤 같은 키가 둘이 되면 앞에서부터 차례로
     * 뒤의 것에 `#2`·`#3`… 을 붙여 둘 다 남긴다.
     */
    fun withoutNul(value: Any?): Any? = when (value) {
        is String -> text(value)
        is List<*> -> value.map(::withoutNul)
        is Map<*, *> -> withoutNulPairs(value.entries.map { (k, v) -> (k as String) to v })
        else -> value
    }

    /** 객체를 앞에서부터 읽은 순서([pairs])대로 [withoutNul] 한 객체 — 키가 겹치면 뒤의 것에 `#2`·`#3`… */
    fun withoutNulPairs(pairs: List<Pair<String, Any?>>): Map<String, Any?> {
        val out = LinkedHashMap<String, Any?>()
        for ((key, item) in pairs) {
            var name = text(key)
            if (name in out) {
                var n = 2
                while ("$name#$n" in out) n++
                name = "$name#$n"
            }
            out[name] = withoutNul(item)
        }
        return out
    }

    /** 정규 JSON — 키 코드 포인트 순(안쪽 객체도), 공백 없음, 비 ASCII 그대로. */
    fun canonical(value: Any?): String = StringBuilder().also { write(it, value) }.toString()

    private val CODE_POINT_ORDER = Comparator<String> { a, b ->
        var i = 0
        var j = 0
        while (i < a.length && j < b.length) {
            val x = a.codePointAt(i)
            val y = b.codePointAt(j)
            if (x != y) return@Comparator x.compareTo(y)
            i += Character.charCount(x)
            j += Character.charCount(y)
        }
        (a.length - i).compareTo(b.length - j)
    }

    private fun write(out: StringBuilder, value: Any?) {
        when (value) {
            null -> out.append("null")
            is Boolean -> out.append(value.toString())
            is Number -> out.append(value.toLong().toString())
            is String -> quote(out, value)
            is Map<*, *> -> {
                out.append('{')
                value.keys.map { it as String }.sortedWith(CODE_POINT_ORDER).forEachIndexed { i, key ->
                    if (i > 0) out.append(',')
                    quote(out, key)
                    out.append(':')
                    write(out, value[key])
                }
                out.append('}')
            }
            is List<*> -> {
                out.append('[')
                value.forEachIndexed { i, item ->
                    if (i > 0) out.append(',')
                    write(out, item)
                }
                out.append(']')
            }
            else -> error("JSON 값이 아니다: ${value.javaClass}")
        }
    }

    private fun quote(out: StringBuilder, text: String) {
        out.append('"')
        for (ch in text) {
            when {
                ch == '"' -> out.append("\\\"")
                ch == '\\' -> out.append("\\\\")
                ch == '\b' -> out.append("\\b")
                ch == '\t' -> out.append("\\t")
                ch == '\n' -> out.append("\\n")
                ch == '\u000c' -> out.append("\\f")
                ch == '\r' -> out.append("\\r")
                ch.code < 0x20 -> out.append("\\u%04x".format(ch.code))
                else -> out.append(ch)
            }
        }
        out.append('"')
    }

    /** 해시 입력(19개 키)으로 `row_hash` — 정규 JSON 의 UTF-8 바이트의 SHA-256, 소문자 16진 64자. */
    fun rowHash(input: Map<String, Any?>): String =
        MessageDigest.getInstance("SHA-256").digest(canonical(input).toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }
}
