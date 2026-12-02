package kr.co.sandcorp.kit.core.phone

import jakarta.persistence.AttributeConverter
import jakarta.persistence.Converter
import kr.co.sandcorp.kit.core.errors.Rejected

// 전화번호 값 객체(M0.2 ⑥) — 번호를 다루는 함수는 이 파일 하나다. 규칙은 Django 판 `core.phone` 과 같고
// 벡터 `spec/vectors/core/phone.json` 이 정본이다.
// 바깥 입력은 [parse](문법 → 국가 앞머리 → 국내 번호 계획), 저장 값은 [PhoneNumber.fromCanonical].

enum class PhoneKind(val wire: String) { MOBILE("mobile"), LANDLINE("landline"), VOIP("voip"), REPRESENTATIVE("representative"), SAFE("safe"), INTERNATIONAL("international") }

/** 거부 이유 — 벡터의 `reason`. */
enum class PhoneReason(val wire: String) { EMPTY("empty"), CHARS("chars"), LENGTH("length"), PREFIX("prefix"), MULTIPLE("multiple"), NOT_MOBILE("not_mobile") }

/** 전화번호로 읽을 수 없다. `code=invalid_phone`, `extra.reason` 에 이유. 생성자는 벡터가 쓰는 글(wire) 값을 받는다. */
class InvalidPhone(reason: String, message: String = "", kind: String = "") :
    Rejected(
        message.ifEmpty { "전화번호가 아니다($reason)" },
        extra = mapOf("reason" to reason) + (if (kind.isNotEmpty()) mapOf("kind" to kind) else emptyMap()),
    ) {
    constructor(reason: PhoneReason, message: String = "", kind: String = "") : this(reason.wire, message, kind)

    val reason: PhoneReason = PhoneReason.entries.firstOrNull { it.wire == reason } ?: throw IllegalArgumentException("모르는 이유: $reason")

    override val defaultCode: String get() = "invalid_phone"
}

/** 저장 칸에서 읽은 값 — 읽히는 번호 또는 옛 원문. */
sealed interface StoredPhone {
    fun masked(): String
}

private val MULTIPLE = Regex("[,;/|\n\r]")
private val ALLOWED = Regex("[0-9+\\-.() ]+")
private val SEPARATORS = setOf(' ', '-', '.')
private val TEL = Regex("tel:([0-9]{4,15});phone-context=\\+82")
private val STORED_E164 = Regex("\\+[0-9]{8,15}")
private val LEGACY = listOf("011", "016", "017", "018", "019")
private val REGION = Regex("0[3-6][1-5].*")
private val SAFE = Regex("050[2-8].*")
private val REPRESENTATIVE = listOf("15", "16", "18")

// ITU-T E.164 나라 번호 중 한·두 자리(나머지는 세 자리) — 국제 번호를 `formatted()` 로 띄어 쓸 때만.
private val CC1 = setOf("1", "7")
private val CC2 = setOf(
    "20", "27", "30", "31", "32", "33", "34", "36", "39", "40", "41", "43", "44", "45", "46", "47", "48", "49", "51", "52", "53", "54",
    "55", "56", "57", "58", "60", "61", "62", "63", "64", "65", "66", "81", "82", "84", "86", "90", "91", "92", "93", "94", "95", "98",
)

/** 읽은 번호. [digits] 는 국내면 앞 0 을 포함한 국내 번호, 국제면 나라 번호부터의 숫자. */
data class PhoneNumber(val digits: String, val kind: PhoneKind, val legacy: Boolean = false) : StoredPhone {
    val canonical: String
        get() = when (kind) {
            PhoneKind.INTERNATIONAL -> "+$digits"
            PhoneKind.REPRESENTATIVE -> "tel:$digits;phone-context=+82"
            else -> "+82${digits.substring(1)}"
        }

    /** 채널 정책이 쓰는 이름 — 옛 휴대는 `mobile_legacy`. */
    val acceptKind: String get() = if (legacy) "mobile_legacy" else kind.wire

    /** 대행사로 보내는 모양(`01012345678`). 나라 밖 번호는 [canonical]. */
    fun national(): String = if (kind == PhoneKind.INTERNATIONAL) canonical else digits

    fun formatted(): String = chunks().joinToString(if (kind == PhoneKind.INTERNATIONAL) " " else "-")

    /** 가운데 덩이를 `*` 로(`010-****-5678`). 두 덩이면 앞 덩이, 국제는 뒤 4자리만. */
    override fun masked(): String {
        val chunks = chunks()
        if (kind == PhoneKind.INTERNATIONAL) {
            val rest = chunks[1]
            return "${chunks[0]} ${"*".repeat(rest.length - 4)}${rest.takeLast(4)}"
        }
        if (chunks.size == 2) return "${"*".repeat(chunks[0].length)}-${chunks[1]}"
        return (listOf(chunks.first()) + chunks.subList(1, chunks.size - 1).map { "*".repeat(it.length) } + chunks.last()).joinToString("-")
    }

    private fun chunks(): List<String> {
        val d = digits
        if (kind == PhoneKind.INTERNATIONAL) {
            val size = if (d.take(1) in CC1) 1 else if (d.take(2) in CC2) 2 else 3
            return listOf("+${d.take(size)}", d.substring(size))
        }
        if (kind == PhoneKind.REPRESENTATIVE) return listOf(d.take(4), d.substring(4))
        val head = if (d.startsWith("02")) 2 else if (kind == PhoneKind.SAFE) 4 else 3
        return listOf(d.take(head), d.substring(head, d.length - 4), d.takeLast(4))
    }

    override fun toString(): String = canonical

    companion object {
        /** 저장 표현만 받는다 — `+` 로 시작하는 E.164 와 `tel:<숫자>;phone-context=+82`. */
        fun fromCanonical(value: String): PhoneNumber {
            TEL.matchEntire(value)?.let { return national(it.groupValues[1]) }
            if (!STORED_E164.matches(value)) throw InvalidPhone(PhoneReason.CHARS, "저장 표현(E.164·tel:)이 아니다")
            return international(value.substring(1))
        }
    }
}

/** 파싱되지 않는 옛 값(마이그레이션이 남긴 원문). 원문과 [masked] 만 쓴다. */
data class RawPhone(val raw: String) : StoredPhone {
    /** 뒤 4자리만 남기고 모두 `*`. */
    override fun masked(): String = "*".repeat(maxOf(raw.length - 4, 0)) + raw.takeLast(4)

    override fun toString(): String = raw
}

/** 바깥 입력 하나를 읽는다. 틀리면 [InvalidPhone]. */
fun parsePhone(value: String): PhoneNumber {
    val text = value.trim(' ')
    if (text.isEmpty()) throw InvalidPhone(PhoneReason.EMPTY, "전화번호가 비었다")
    if (MULTIPLE.containsMatchIn(text)) throw InvalidPhone(PhoneReason.MULTIPLE, "번호가 여럿이다")
    if (!ALLOWED.matches(text)) throw InvalidPhone(PhoneReason.CHARS, "전화번호에 쓸 수 없는 글자가 있다")
    val plus = text.startsWith("+")
    if ("+" in text.substring(1)) throw InvalidPhone(PhoneReason.CHARS, "+ 는 맨 앞에 하나만")
    val chunks = chunksOf(if (plus) text.substring(1) else text, plus)
    if (plus) {
        if (chunks.size > 5) throw InvalidPhone(PhoneReason.MULTIPLE, "번호가 여럿이다")
        return international(chunks.joinToString(""))
    }
    val first = if (chunks.size > 1 && chunks[0] in listOf("82", "0082")) chunks[0] else ""
    val limit = if (first.isNotEmpty()) 4 else 3
    if (chunks.size > limit || chunks.count { it.length >= 8 } > 1) throw InvalidPhone(PhoneReason.MULTIPLE, "번호가 여럿이다")
    val digits = chunks.joinToString("")
    if (digits.startsWith("0082")) return national(zero(digits.substring(4)))
    if (digits.startsWith("82")) {
        try {
            return national(zero(digits.substring(2)))
        } catch (_: InvalidPhone) {
            // 뒤가 국내 번호가 아니면 82 는 나라 번호가 아니다
        }
    }
    return national(digits)
}

/** 괄호(한 쌍, 첫 숫자 덩이만)를 풀고 구분자 하나씩으로 나뉜 숫자 덩이를 돌려준다. */
private fun chunksOf(input: String, plus: Boolean): List<String> {
    var text = input
    val opens = text.count { it == '(' }
    if (opens != text.count { it == ')' } || opens > 1) throw InvalidPhone(PhoneReason.CHARS, "괄호가 맞지 않다")
    if (opens == 1) {
        val start = text.indexOf('(')
        val end = text.indexOf(')')
        // 짝은 있으나 순서가 뒤집힌 `)(` 도 같은 거부(Python 슬라이스처럼 빈 값으로 흘려 보내지 않는다).
        if (end < start) throw InvalidPhone(PhoneReason.CHARS, "괄호가 맞지 않다")
        val inside = text.substring(start + 1, end)
        val before = Regex("[0-9]+").findAll(text.substring(0, start)).toList()
        if (inside.isEmpty() || !inside.all { it in '0'..'9' } || before.size != (if (plus) 1 else 0)) {
            throw InvalidPhone(PhoneReason.CHARS, "괄호는 첫 숫자 덩이만 감싼다")
        }
        if (before.isNotEmpty() && text[start - 1] != ' ') throw InvalidPhone(PhoneReason.CHARS, "괄호 앞에는 구분자가 있어야 한다")
        val after = text.substring(end + 1).take(1)
        val joint = if (after.isEmpty() || after[0] in SEPARATORS) "" else " "
        text = text.substring(0, start) + inside + joint + text.substring(end + 1)
    }
    // 구분자(공백·점·하이픈) 하나씩으로 나눈다. 빈 덩이(앞뒤 구분자·연속·`+` 뒤 구분자)는 거부.
    val chunks = Regex("[ .\\-]").split(text)
    if (chunks.any { it.isEmpty() }) throw InvalidPhone(PhoneReason.CHARS, "구분자는 숫자 사이에 하나씩만")
    return chunks
}

private fun zero(rest: String): String = if (rest.startsWith("0")) rest else "0$rest"

private fun international(digits: String): PhoneNumber {
    if (digits.startsWith("82")) return national(zero(digits.substring(2)))
    if (digits.length !in 8..15) throw InvalidPhone(PhoneReason.LENGTH, "국제 번호는 8–15자리다")
    if (digits.startsWith("0")) throw InvalidPhone(PhoneReason.PREFIX, "나라 번호는 0 으로 시작하지 않는다")
    return PhoneNumber(digits, PhoneKind.INTERNATIONAL)
}

private class Plan(val kind: PhoneKind, val lengths: Set<Int>, val legacy: Boolean = false)

/** 국내 번호 계획 — 앞자리로 종류를 정하고 길이를 본다. */
private fun national(d: String): PhoneNumber {
    val plan: Plan = when {
        d.startsWith("010") -> Plan(PhoneKind.MOBILE, setOf(11))
        LEGACY.any { d.startsWith(it) } -> Plan(PhoneKind.MOBILE, setOf(10, 11), legacy = true)
        d.startsWith("02") -> Plan(PhoneKind.LANDLINE, setOf(9, 10))
        REGION.matches(d) -> Plan(PhoneKind.LANDLINE, setOf(10, 11))
        d.startsWith("070") -> Plan(PhoneKind.VOIP, setOf(11))
        SAFE.matches(d) -> Plan(PhoneKind.SAFE, setOf(11, 12))
        d.startsWith("1") -> {
            if (d.length != 8) throw InvalidPhone(PhoneReason.LENGTH, "대표 번호는 8자리다")
            if (REPRESENTATIVE.none { d.startsWith(it) }) throw InvalidPhone(PhoneReason.PREFIX, "모르는 대표 번호 앞자리")
            Plan(PhoneKind.REPRESENTATIVE, setOf(8))
        }
        else -> throw InvalidPhone(PhoneReason.PREFIX, "모르는 번호 앞자리")
    }
    if (d.length !in plan.lengths) throw InvalidPhone(PhoneReason.LENGTH, "자릿수가 맞지 않다")
    return PhoneNumber(d, plan.kind, plan.legacy)
}

/** 바깥 문법 또는 저장 표현(`+82…`·`tel:`) 하나. 틀리면 바깥 문법의 [InvalidPhone]. */
fun readPhone(value: String): PhoneNumber = try {
    parsePhone(value)
} catch (outer: InvalidPhone) {
    try {
        PhoneNumber.fromCanonical(value)
    } catch (_: InvalidPhone) {
        throw outer
    }
}

/** 마스킹 규칙(K30 이 쓴다) — 읽히는 번호는 `masked()`, 옛 값은 뒤 4자리만. */
fun maskPhone(value: String): String = try {
    readPhone(value).masked()
} catch (_: InvalidPhone) {
    RawPhone(value).masked()
}

/** 저장 값을 읽는다 — 저장 표현이면 [PhoneNumber], 아니면 옛 값 [RawPhone]. */
fun storedPhone(value: String): StoredPhone = try {
    PhoneNumber.fromCanonical(value)
} catch (_: InvalidPhone) {
    RawPhone(value)
}

/**
 * JPA 칸 변환(`PhoneNumberField`) — `canonical` 을 저장하고 읽으면 [PhoneNumber](옛 값은 [RawPhone]).
 * 쓸 때 [PhoneNumber] 는 canonical, [RawPhone] 은 원문 그대로다.
 */
@Converter
class PhoneNumberConverter : AttributeConverter<StoredPhone, String> {
    override fun convertToDatabaseColumn(attribute: StoredPhone?): String? = when (attribute) {
        null -> null
        is PhoneNumber -> attribute.canonical
        is RawPhone -> attribute.raw
    }

    override fun convertToEntityAttribute(dbData: String?): StoredPhone? = if (dbData.isNullOrEmpty()) null else storedPhone(dbData)
}
