package kr.co.sandcorp.kit.notify

import kr.co.sandcorp.kit.core.errors.Rejected
import java.nio.charset.Charset

/** SMS 가 담는 최대 바이트. */
const val SMS_MAX = 90

/** LMS 가 담는 최대 바이트. */
const val LMS_MAX = 2000

private val EUC_KR: Charset = Charset.forName("EUC-KR")

/** EUC-KR(KS X 1001)로 쓸 수 없는 글자(이모지·확장 한글 등). `position` 은 0부터 센 글자(코드 포인트) 위치. */
class Unencodable(position: Int, char: String) :
    Rejected(
        "EUC-KR 로 보낼 수 없는 문자: $char",
        code = "unencodable_char",
        fields = mapOf("body" to listOf("unencodable_char")),
        extra = mapOf("position" to position.toString(), "char" to char),
    )

class TooLong(bytes: Int) :
    Rejected("LMS 는 ${LMS_MAX}바이트까지: $bytes", code = "message_too_long", fields = mapOf("body" to listOf("message_too_long")), extra = mapOf("bytes" to bytes.toString()))

/** EUC-KR 바이트 수 — 한글·기호 2, 영문·숫자·공백·줄바꿈 1. 표현할 수 없는 글자가 있으면 [Unencodable]. */
fun euckrLength(text: String): Int {
    var total = 0
    var position = 0
    var i = 0
    val encoder = EUC_KR.newEncoder()
    while (i < text.length) {
        val point = text.codePointAt(i)
        val piece = String(Character.toChars(point))
        val size = if (encoder.canEncode(piece)) piece.toByteArray(EUC_KR).size else Int.MAX_VALUE
        if (size > 2) throw Unencodable(position, "U+%04X".format(point))
        total += size
        position++
        i += Character.charCount(point)
    }
    return total
}

/** SMS 인지 LMS 인지 — 키트가 정한다(대행사 자동 판별에 맡기지 않는다). 2,000바이트를 넘으면 [TooLong]. */
fun textKind(text: String): String {
    val size = euckrLength(text)
    if (size > LMS_MAX) throw TooLong(size)
    return if (size <= SMS_MAX) ChannelKind.SMS else ChannelKind.LMS
}
