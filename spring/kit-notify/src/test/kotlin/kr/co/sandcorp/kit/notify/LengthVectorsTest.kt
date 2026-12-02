package kr.co.sandcorp.kit.notify

import kr.co.sandcorp.kit.conformance.Vectors
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.TestFactory

/** `notify/sms-length.json` — SMS·LMS 길이(EUC-KR 바이트)·인코딩 불가 글자 위치. */
class LengthVectorsTest {
    @TestFactory
    fun `SMS·LMS 길이`(): List<DynamicTest> = Vectors.load("notify/sms-length.json").tests(setOf("repeat")) { case ->
        val body = case["repeat"]!!.toList().joinToString("") { it[0].asString().repeat(it[1].asInt()) }
        val expect = case.expect
        val error = expect["error"]?.asString()
        if (error == null) {
            assertEquals(expect["kind"].asString(), textKind(body))
            assertEquals(expect["bytes"].asInt(), euckrLength(body))
            return@tests
        }
        val failure = runCatching { textKind(body) }.exceptionOrNull()
        when (error) {
            "unencodable_char" -> {
                val e = failure as Unencodable
                assertEquals("unencodable_char", e.code)
                assertEquals(expect["position"].asInt().toString(), e.extra["position"])
            }
            "message_too_long" -> {
                val e = failure as TooLong
                assertEquals("message_too_long", e.code)
                assertEquals(expect["bytes"].asInt().toString(), e.extra["bytes"])
            }
            else -> error("모르는 오류 $error")
        }
    }
}
