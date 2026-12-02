package kr.co.sandcorp.kit.core.ops

import kr.co.sandcorp.kit.core.errors.KitConfigError
import java.math.BigDecimal
import java.time.Duration

/** 값이 선언에 맞지 않는다 — `reason` 은 `out_of_range`·`invalid_type`. */
class OpsValueError(val reason: String) : RuntimeException(reason)

/** 운영 설정 값 형식 — 저장 모양(JSON 값)과 코드 값 사이의 변환·범위 검사. */
sealed class OpsKind<T : Any> {
    /** 저장 모양 → 코드 값. 틀리면 [OpsValueError]. */
    abstract fun load(stored: Any?): T

    /** 코드 값 → 저장 모양. */
    abstract fun dump(value: T): Any

    /** 선언 기본값 검사 — 틀리면 설정 오류. */
    fun checkDefault(name: String, default: T) {
        try {
            load(dump(default))
        } catch (error: OpsValueError) {
            throw KitConfigError("운영 설정 $name 의 기본값이 선언 범위 밖이다(${error.reason})")
        }
    }
}

/** 정수(bool 아님). */
class OpsInt(val min: Long = Long.MIN_VALUE, val max: Long = Long.MAX_VALUE) : OpsKind<Long>() {
    override fun load(stored: Any?): Long {
        if (stored !is Number || stored is Double || stored is Float || stored is BigDecimal) throw OpsValueError("invalid_type")
        val value = stored.toLong()
        if (value < min || value > max) throw OpsValueError("out_of_range")
        return value
    }

    override fun dump(value: Long): Any = value
}

/** 소수 — 저장은 글 `"1.50"`, 자릿수 넘침은 `out_of_range`. */
class OpsDecimal(val min: BigDecimal, val max: BigDecimal, val places: Int) : OpsKind<BigDecimal>() {
    override fun load(stored: Any?): BigDecimal {
        if (stored !is String) throw OpsValueError("invalid_type")
        val value = stored.toBigDecimalOrNull() ?: throw OpsValueError("invalid_type")
        if (value.scale() > places || value < min || value > max) throw OpsValueError("out_of_range")
        return value
    }

    override fun dump(value: BigDecimal): Any = value.setScale(places).toPlainString()
}

class OpsBool : OpsKind<Boolean>() {
    override fun load(stored: Any?): Boolean = stored as? Boolean ?: throw OpsValueError("invalid_type")

    override fun dump(value: Boolean): Any = value
}

class OpsChoice(val values: List<String>) : OpsKind<String>() {
    override fun load(stored: Any?): String {
        val text = stored as? String ?: throw OpsValueError("invalid_type")
        if (text !in values) throw OpsValueError("out_of_range")
        return text
    }

    override fun dump(value: String): Any = value
}

class OpsText(val maxLen: Int) : OpsKind<String>() {
    override fun load(stored: Any?): String {
        val text = stored as? String ?: throw OpsValueError("invalid_type")
        if (text.length > maxLen) throw OpsValueError("out_of_range")
        return text
    }

    override fun dump(value: String): Any = value
}

/** 기간 — 저장은 정수 초([Duration] 도 받음). */
class OpsDuration(val min: Duration = Duration.ZERO, val max: Duration = Duration.ofDays(3650)) : OpsKind<Duration>() {
    override fun load(stored: Any?): Duration {
        if (stored !is Number || stored is Double || stored is Float || stored is BigDecimal) throw OpsValueError("invalid_type")
        val value = Duration.ofSeconds(stored.toLong())
        if (value < min || value > max) throw OpsValueError("out_of_range")
        return value
    }

    override fun dump(value: Duration): Any = value.seconds
}
