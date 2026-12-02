package kr.co.sandcorp.kit.core

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.phone.InvalidPhone
import kr.co.sandcorp.kit.core.phone.PhoneNumber
import kr.co.sandcorp.kit.core.phone.PhoneNumberConverter
import kr.co.sandcorp.kit.core.phone.RawPhone
import kr.co.sandcorp.kit.core.phone.maskPhone
import kr.co.sandcorp.kit.core.phone.parsePhone
import kr.co.sandcorp.kit.core.phone.readPhone
import kr.co.sandcorp.kit.core.phone.storedPhone
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestFactory
import org.junit.jupiter.api.assertThrows

/** `core/phone.json` — parse·from_canonical·raw_masked. `excel` 은 sheets 읽기 모듈(S06)이 같은 벡터로 시험한다. */
class PhoneVectorsTest {
    private val vector = Vectors.load("core/phone.json")

    private fun section(name: String): List<tools.jackson.databind.JsonNode> =
        vector.root[name].toList()

    @TestFactory
    fun parse() = section("parse").map { case ->
        org.junit.jupiter.api.DynamicTest.dynamicTest(case["name"].asString()) {
            val expect = case["expect"]
            if (expect.has("error")) {
                val error = assertThrows<InvalidPhone> { parsePhone(case["input"].asString()) }
                assertEquals(expect["error"].asString(), error.code)
                assertEquals(expect["reason"].asString(), error.reason.wire)
                assertEquals(expect["reason"].asString(), error.extra["reason"])
            } else {
                val number = parsePhone(case["input"].asString())
                assertEquals(expect["canonical"].asString(), number.canonical)
                assertEquals(expect["kind"].asString(), number.kind.wire)
                assertEquals(expect["legacy"].asBoolean(), number.legacy)
                assertEquals(expect["accept_kind"].asString(), number.acceptKind)
                assertEquals(expect["national"].asString(), number.national())
                assertEquals(expect["formatted"].asString(), number.formatted())
                assertEquals(expect["masked"].asString(), number.masked())
                // 왕복
                assertEquals(number, PhoneNumber.fromCanonical(number.canonical))
                assertEquals(number.canonical, parsePhone(number.formatted()).canonical)
            }
        }
    }

    @TestFactory
    fun fromCanonical() = section("from_canonical").map { case ->
        org.junit.jupiter.api.DynamicTest.dynamicTest(case["name"].asString()) {
            val expect = case["expect"]
            if (expect.has("error")) {
                assertEquals(expect["error"].asString(), assertThrows<InvalidPhone> { PhoneNumber.fromCanonical(case["stored"].asString()) }.code)
            } else {
                assertEquals(expect["formatted"].asString(), PhoneNumber.fromCanonical(case["stored"].asString()).formatted())
            }
        }
    }

    @TestFactory
    fun rawMasked() = section("raw_masked").map { case ->
        org.junit.jupiter.api.DynamicTest.dynamicTest(case["name"].asString()) {
            val raw = RawPhone(case["raw"].asString())
            assertEquals(case["expect"].asString(), raw.masked())
            assertEquals(case["raw"].asString(), raw.toString())
        }
    }

    @Test
    fun `read 는 바깥 문법과 저장 표현을 다 받고 틀리면 바깥 문법의 오류다`() {
        assertEquals("+821012345678", readPhone("+821012345678").canonical)
        assertEquals("tel:15881234;phone-context=+82", readPhone("tel:15881234;phone-context=+82").canonical)
        assertEquals("chars", assertThrows<InvalidPhone> { readPhone("tel:+821012345678") }.reason.wire)
    }

    @Test
    fun `마스킹은 못 읽는 값도 뒤 4자리만 남긴다`() {
        assertEquals("010-****-5678", maskPhone("010-1234-5678"))
        assertEquals("*****4321", maskPhone("abcde4321"))
    }

    @Test
    fun `JPA 변환기는 canonical 을 저장하고 옛 값은 원문 그대로 둔다`() {
        val converter = PhoneNumberConverter()
        assertEquals("+821012345678", converter.convertToDatabaseColumn(parsePhone("010-1234-5678")))
        assertEquals("010-1111", converter.convertToDatabaseColumn(RawPhone("010-1111")))
        assertEquals(RawPhone("010-1111"), converter.convertToEntityAttribute("010-1111"))
        assertEquals(storedPhone("+821012345678"), converter.convertToEntityAttribute("+821012345678"))
        assertNull(converter.convertToEntityAttribute(""))
        assertNull(converter.convertToDatabaseColumn(null))
    }
}
