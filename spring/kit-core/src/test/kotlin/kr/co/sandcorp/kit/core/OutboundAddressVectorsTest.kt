package kr.co.sandcorp.kit.core

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.outbound.OutboundFailed
import kr.co.sandcorp.kit.core.outbound.OutboundRefused
import kr.co.sandcorp.kit.core.outbound.checkAnswer
import kr.co.sandcorp.kit.core.outbound.parseOutboundUrl
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.TestFactory
import org.junit.jupiter.api.assertThrows

/** `core/outbound-addresses.json` — 해석 결과 판정(`answer`)과 URL 정규화(`url`). */
class OutboundAddressVectorsTest {
    @TestFactory
    fun addresses() = Vectors.load("core/outbound-addresses.json").tests(setOf("answer", "url")) { case ->
        val expect = case.expect
        if (case.has("answer")) {
            val answer = case["answer"]!!.toList().map { it.asString() }
            if (expect["allowed"].asBoolean()) {
                checkAnswer(answer)
            } else if (expect["reason"].asString() == "dns") {
                val failed = assertThrows<OutboundFailed> { checkAnswer(answer) }
                assertEquals(Triple("resolve", "none", "dns"), Triple(failed.stage.wire, failed.effect.wire, failed.reason))
            } else {
                assertEquals(expect["reason"].asString(), assertThrows<OutboundRefused> { checkAnswer(answer) }.reason.wire)
            }
        } else if (expect["reason"].isNull) {
            assertEquals(expect["origin"].asString(), parseOutboundUrl(case["url"]!!.asString()).origin)
        } else {
            assertEquals(expect["reason"].asString(), assertThrows<OutboundRefused> { parseOutboundUrl(case["url"]!!.asString()) }.reason.wire)
        }
    }
}
