package kr.co.sandcorp.kit.ai

import kr.co.sandcorp.kit.conformance.Vectors
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestFactory
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import java.math.BigDecimal
import java.time.Instant

/** 비용·전이표·예약·정산 벡터(`ai/cost.json`·`ai/transitions.json`·`core/compat/transitions/airun.json`). */
@DataJpaTest
class AiVectorsTest : AiHarness() {
    private val price = Price(BigDecimal(3), BigDecimal(15), BigDecimal("0.3"))
    private val fx = BigDecimal(1400)

    @TestFactory
    fun `비용 벡터`(): List<DynamicTest> = Vectors.load("ai/cost.json").tests(setOf("usage", "reserve", "at")) { case ->
        val expect = case.expect
        case["usage"]?.let { u ->
            val usage = Usage(u["in"].asLong(), u["out"].asLong(), u["cached"].asLong())
            assertEquals(expect["cost_krw"].asString(), costKrw(price, usage, fx).toPlainString())
        }
        case["reserve"]?.let { r ->
            val request = LlmRequest("m", r["system"].asString(), listOf(Message("user", r["message"].asString())), r["max_tokens"].asInt())
            assertEquals(expect["input_tokens"].asLong(), estimateInputTokens(request))
            assertEquals(expect["cost_krw"].asString(), maxCostKrw(price, request, fx).toPlainString())
        }
        case["at"]?.let { at -> assertEquals(expect["month"].asString(), AiSettings().monthOf(Instant.parse(at.asString()))) }
    }

    @Test
    fun `전이표가 벡터와 같다`() {
        assertEquals(Vectors.plain(Vectors.load("ai/transitions.json").root), Vectors.plain(Vectors.MAPPER.valueToTree(AI_RUNS.asTable())))
        assertEquals(emptyList<String>(), AI_RUNS.problems())
    }

    // --- core/compat/transitions/airun.json ---
    private val vector = Vectors.load("core/compat/transitions/airun.json").root

    private fun World.run(status: String, settled: Boolean, ageMs: Long = 0): AiRun {
        val at = KitClockNow().minusMillis(ageMs)
        val run = AiRun(purpose = "p", provider = "fake", model = "small", month = settings.monthOf(at), status = AiStatus.valueOf(status.uppercase()), principal = "u1", principalKind = "user", createdAt = at, settledAt = if (settled) at else null)
        em.persist(run)
        em.flush()
        return run
    }

    @Suppress("FunctionName")
    private fun KitClockNow(): Instant = kr.co.sandcorp.kit.core.clock.KitClock.now()

    @TestFactory
    fun `예약 사례`(): List<DynamicTest> = vector["reserve"]!!.toList().map { case ->
        DynamicTest.dynamicTest(case["name"].asString()) {
            world {
                settings = settings.copy(monthlyLimitKrw = BigDecimal(vector["monthly_limit_krw"].asString()))
                val month = settings.monthOf(KitClockNow())
                em.persist(AiBudget(month = month, spent = BigDecimal(case["spent"].asString()), reserved = BigDecimal(case["reserved"].asString())))
                em.flush()
                val run = ledger.reserve(AiRun(purpose = "p", provider = "fake", model = "small", month = month, principal = "u1", principalKind = "user"), BigDecimal(case["amount"].asString()))
                val expect = case["expect"]
                assertEquals(expect["status"].asString(), run.status.name.lowercase())
                assertEquals(expect["settled"].asBoolean(), run.settledAt != null)
                assertEquals(BigDecimal(expect["reserved_krw"].asString()).stripTrailingZeros(), run.reservedKrw.stripTrailingZeros())
                em.flush()
                em.refresh(budget(month))
                assertEquals(BigDecimal(expect["budget_reserved"].asString()).stripTrailingZeros(), budget(month).reserved.stripTrailingZeros())
                assertEquals(expect["signals"].asInt(), events.size)
            }
        }
    }

    @TestFactory
    fun `정산 사례`(): List<DynamicTest> = vector["settle"]!!.toList().map { case ->
        DynamicTest.dynamicTest(case["name"].asString()) {
            world {
                val run = run(case["status"].asString(), case["settled"].asBoolean())
                em.persist(AiBudget(month = run.month))
                em.flush()
                val result = ledger.settle(run, BigDecimal.ZERO, AiStatus.valueOf(case["to"].asString().uppercase()))
                val expect = case["expect"]
                assertEquals(expect["result"].asBoolean(), result)
                assertEquals(expect["status"].asString(), ledger.reload(run).status.name.lowercase())
                assertEquals(expect["signals"].asInt(), events.size)
            }
        }
    }

    @TestFactory
    fun `오래된 예약 확정 사례`(): List<DynamicTest> = vector["stale"]!!.toList().map { case ->
        DynamicTest.dynamicTest(case["name"].asString()) {
            world {
                val run = run(case["status"].asString(), case["settled"].asBoolean(), case["age_ms"].asLong())
                em.persist(AiBudget(month = run.month))
                em.flush()
                ledger.settleStale()
                val after = ledger.reload(run)
                assertEquals(case["expect"]["status"].asString(), after.status.name.lowercase())
                assertEquals(case["expect"]["settled"].asBoolean(), after.settledAt != null)
            }
        }
    }
}
