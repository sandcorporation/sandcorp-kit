package kr.co.sandcorp.kit.sheets

import kr.co.sandcorp.kit.core.phone.InvalidPhone
import kr.co.sandcorp.kit.core.phone.PhoneNumber
import kr.co.sandcorp.kit.core.phone.RawPhone
import kr.co.sandcorp.kit.core.phone.StoredPhone
import kr.co.sandcorp.kit.core.phone.readPhone
import java.math.BigDecimal
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter

/**
 * 저장값 → 칸 값(spec/modules/sheets.md 「칸 규칙」·「수식 방지」).
 *
 * - 사용자 값 문자열은 xlsx 에서 언제나 문자열 칸이다 — 수식 칸을 만들지 않는다.
 * - CSV 는 `=`·`+`·`-`·`@`·탭·CR 로 시작하는 글자 값 앞에 `'` 를 붙인다. 수 열(int·decimal·money)의 음수는 수로 쓰므로 붙이지 않는다.
 */
object Cells {
    const val TRUE_TEXT = "예"
    const val FALSE_TEXT = "아니오"
    const val DATE_FORMAT = "yyyy-mm-dd"
    const val DATETIME_FORMAT = "yyyy-mm-dd hh:mm"
    const val MONEY_FORMAT = "#,##0"
    const val DECIMAL_FORMAT = "0.##########"

    private val FORMULA_START = setOf('=', '+', '-', '@', '\t', '\r')
    private val DATETIME_TEXT: DateTimeFormatter = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm")

    /** 열 타입별 xlsx 수 서식(없으면 기본). */
    val NUMBER_FORMATS: Map<String, String> = mapOf(
        ColumnType.DATE to DATE_FORMAT,
        ColumnType.DATETIME to DATETIME_FORMAT,
        ColumnType.MONEY to MONEY_FORMAT,
        ColumnType.DECIMAL to DECIMAL_FORMAT,
    )

    /** 제목·예시 칸. */
    val PLAIN = Column("", "", ColumnType.TEXT)

    /** 전화 칸 — 읽히는 번호는 `formatted()`, 옛 값(파싱 안 됨)은 원문 그대로. */
    private fun phone(stored: Any): String = when (stored) {
        is PhoneNumber -> stored.formatted()
        is RawPhone -> stored.raw
        else -> try {
            readPhone(stored.toString()).formatted()
        } catch (_: InvalidPhone) {
            stored.toString()
        }
    }

    private fun truthy(value: Any): Boolean = when (value) {
        is Boolean -> value
        is Number -> value.toDouble() != 0.0
        is CharSequence -> value.isNotEmpty()
        else -> true
    }

    private fun wallClock(stored: Any, zone: ZoneId): LocalDateTime? = when (stored) {
        is Instant -> LocalDateTime.ofInstant(stored, zone)
        is OffsetDateTime -> stored.atZoneSameInstant(zone).toLocalDateTime()
        is ZonedDateTime -> stored.withZoneSameInstant(zone).toLocalDateTime()
        is LocalDateTime -> stored
        else -> null
    }?.withNano(0)

    /** 칸에 쓸 값 — null·String·Long·BigDecimal·LocalDate·LocalDateTime. 날짜·시각은 [zone] 의 벽시계다. */
    fun value(column: Column, stored: Any?, zone: ZoneId = ZoneId.of("Asia/Seoul")): Any? {
        val shown = column.format?.let { it(stored) } ?: if (column.format == null) stored else null
        if (shown == null || shown == "") return null
        return when (column.type) {
            ColumnType.CHOICE -> column.choices[shown.toString()] ?: shown.toString()
            ColumnType.BOOL -> if (truthy(shown)) TRUE_TEXT else FALSE_TEXT
            ColumnType.PHONE -> phone(shown as? StoredPhone ?: shown)
            ColumnType.DATETIME -> wallClock(shown, zone) ?: shown.toString()
            ColumnType.DATE -> shown as? LocalDate ?: shown.toString()
            ColumnType.INT -> if (shown is Int || shown is Long || shown is Short || shown is Byte) (shown as Number).toLong() else shown.toString()
            ColumnType.DECIMAL, ColumnType.MONEY -> when (shown) {
                is BigDecimal -> shown
                is Int, is Long, is Short, is Byte -> BigDecimal.valueOf((shown as Number).toLong())
                else -> shown.toString()
            }
            else -> shown.toString()
        }
    }

    /** CSV 수식 방지 — 위험한 첫 글자 앞에 `'`. */
    fun guardCsv(text: String): String = if (text.isNotEmpty() && text[0] in FORMULA_START) "'$text" else text

    fun csvText(column: Column, stored: Any?, zone: ZoneId = ZoneId.of("Asia/Seoul")): String = when (val cell = value(column, stored, zone)) {
        null -> ""
        is LocalDateTime -> cell.format(DATETIME_TEXT)
        is LocalDate -> cell.toString()
        is Long -> cell.toString()
        is BigDecimal -> cell.toPlainString()
        else -> guardCsv(cell.toString())
    }

    /** xlsx 가 쓸 수 없는 제어 글자(탭·줄바꿈 빼고)를 지운다. */
    fun clean(text: String): String = text.filter { it == '\t' || it == '\n' || it == '\r' || it.code >= 0x20 && it.code != 0xFFFE && it.code != 0xFFFF }
}
