package kr.co.sandcorp.kit.mcp

import tools.jackson.databind.json.JsonMapper
import java.math.BigDecimal
import java.security.MessageDigest
import java.time.temporal.Temporal

internal object Json {
    val MAPPER: JsonMapper = JsonMapper.builder().build()

    /** 값을 JSON 으로 쓸 수 있는 꼴로 — 시각·UUID·Decimal 은 글, 열거는 이름. 수·불리언은 그대로. */
    fun plain(value: Any?): Any? = when (value) {
        null, is Boolean, is String, is Int, is Long, is Double, is Float -> value
        is Number -> if (value is BigDecimal) value.toPlainString() else value.toString()
        is Temporal, is java.util.UUID -> value.toString()
        is Enum<*> -> value.name
        is Map<*, *> -> value.entries.associate { (k, v) -> k.toString() to plain(v) }
        is Iterable<*> -> value.map(::plain)
        is Array<*> -> value.map(::plain)
        else -> value.toString()
    }

    fun write(value: Any?): String = MAPPER.writeValueAsString(plain(value))

    fun read(bytes: ByteArray): Any? = MAPPER.readValue(bytes, Any::class.java)

    /** 키 순서·공백과 무관한 정규 글 — 확인 토큰이 묶는 인자 해시의 입력. */
    fun canonical(value: Any?): String = when (val v = plain(value)) {
        is Map<*, *> -> v.entries.sortedBy { it.key as String }.joinToString(",", "{", "}") { (k, x) -> MAPPER.writeValueAsString(k) + ":" + canonical(x) }
        is List<*> -> v.joinToString(",", "[", "]") { canonical(it) }
        else -> MAPPER.writeValueAsString(v)
    }

    fun sha256(text: String): String = MessageDigest.getInstance("SHA-256").digest(text.toByteArray()).joinToString("") { "%02x".format(it) }
}
