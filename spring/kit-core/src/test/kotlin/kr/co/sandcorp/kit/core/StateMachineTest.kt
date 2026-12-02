package kr.co.sandcorp.kit.core

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.IllegalTransition
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.testapp.TICKET
import kr.co.sandcorp.kit.core.testapp.Ticket
import kr.co.sandcorp.kit.core.testapp.TicketStatus
import kr.co.sandcorp.kit.core.transitions.Condition
import kr.co.sandcorp.kit.core.transitions.Edge
import kr.co.sandcorp.kit.core.transitions.Kind
import kr.co.sandcorp.kit.core.transitions.StateMachine
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertSame
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import java.time.Instant

/** 전이표 바탕 — 시험 모델 `Ticket`(`core/transitions/kit-testapp-ticket.json`). */
@DataJpaTest
class StateMachineTest {
    @Autowired
    lateinit var em: EntityManager

    private val start = Instant.parse("2026-03-02T09:00:00Z")

    private fun ticket(status: TicketStatus = TicketStatus.PENDING, lockedUntil: Instant? = null, note: String = ""): Long {
        val row = Ticket(status = status, lockedUntil = lockedUntil, note = note)
        em.persist(row)
        em.flush()
        em.clear()
        return checkNotNull(row.id)
    }

    private fun status(id: Long): TicketStatus = em.createQuery("SELECT t.status FROM Ticket t WHERE t.id = :id", TicketStatus::class.java)
        .setParameter("id", id).singleResult.also { em.clear() }

    @Test
    fun `표 모양이 벡터와 같다`() {
        val vector = Vectors.plain(Vectors.load("core/transitions/kit-testapp-ticket.json").root["table"])
        assertEquals(vector, TICKET.asTable().let { Vectors.plain(Vectors.MAPPER.valueToTree(it)) })
        assertEquals(emptyList<String>(), TICKET.problems())
        assertSame(TICKET, StateMachine.MACHINES["kit_testapp.Ticket" to "status"])
    }

    @Test
    fun `can 과 check`() {
        listOf(
            Triple(TicketStatus.PENDING, "claim", true),
            Triple(TicketStatus.RUNNING, "claim", true),
            Triple(TicketStatus.DONE, "claim", false),
            Triple(TicketStatus.PENDING, "finish", false),
            Triple(TicketStatus.DONE, "fail", true), // ANY
            Triple(TicketStatus.DEAD, "requeue", true),
            Triple(TicketStatus.RUNNING, "requeue", false),
        ).forEach { (current, edge, ok) ->
            assertEquals(ok, TICKET.can(current, edge), "$current $edge")
            if (ok) {
                TICKET.check(current, edge)
            } else {
                val error = assertThrows<IllegalTransition> { TICKET.check(current, edge) }
                assertEquals("illegal_transition", error.code)
                assertEquals(mapOf("current" to current.name.lowercase(), "edge" to edge), error.extra)
            }
        }
        assertThrows<KitConfigError> { TICKET.can(TicketStatus.PENDING, "nope") }
    }

    @Test
    fun `생성 시작 상태`() {
        TICKET.checkInitial(TicketStatus.PENDING)
        val error = assertThrows<IllegalTransition> { TICKET.checkInitial(TicketStatus.DONE) }
        assertEquals(mapOf("current" to "done", "edge" to "create"), error.extra)
    }

    @Test
    fun `틀린 선언은 등록되지 않는다`() {
        val bad = assertThrows<KitConfigError> {
            StateMachine(
                entity = Ticket::class.java, label = "kit_testapp.Ticket", states = TicketStatus::class.java,
                kinds = mapOf(TicketStatus.PENDING to Kind.OPEN, TicketStatus.RUNNING to Kind.LEASED, TicketStatus.DONE to Kind.DONE, TicketStatus.FAILED to Kind.DONE),
                initial = setOf(TicketStatus.PENDING),
                edges = mapOf("reopen" to Edge(setOf(TicketStatus.DONE), TicketStatus.PENDING)),
            )
        }
        assertEquals(
            "전이표 kit_testapp.Ticket.status: kinds 가 열거형과 다르다(빠짐 [dead], 남음 []); 간선 reopen: 끝 상태 [done] 에서 나간다(manual 아님)",
            bad.message,
        )
        assertSame(TICKET, StateMachine.MACHINES["kit_testapp.Ticket" to "status"])
    }

    @Test
    fun `전이는 도착 상태와 칸을 쓴다`() {
        val id = ticket()
        assertEquals(1, TICKET.transition(em, id, "claim", fields = mapOf("attempts" to 1, "note" to "w1")))
        em.clear()
        val row = em.find(Ticket::class.java, id)
        assertEquals(Triple(TicketStatus.RUNNING, 1, "w1"), Triple(row.status, row.attempts, row.note))
    }

    @Test
    fun `상태 칸을 fields 로 주면 설정 오류`() {
        val id = ticket()
        assertThrows<KitConfigError> { TICKET.transition(em, id, "claim", fields = mapOf("status" to "done")) }
        assertEquals(TicketStatus.PENDING, status(id))
    }

    @Test
    fun `출발 상태가 틀리면 아무것도 바꾸지 않는다`() {
        val id = ticket(TicketStatus.DONE)
        assertEquals(0, TICKET.transition(em, id, "finish"))
        assertEquals(TicketStatus.DONE, status(id))
    }

    @Test
    fun `guard 가 어긋나면 0행`() {
        val id = ticket(TicketStatus.RUNNING, note = "w1")
        assertEquals(0, TICKET.transition(em, id, "finish", guard = Condition("e.note = :n", mapOf("n" to "w2"))))
        assertEquals(1, TICKET.transition(em, id, "finish", guard = Condition("e.note = :n", mapOf("n" to "w1"))))
        assertEquals(TicketStatus.DONE, status(id))
    }

    @Test
    fun `claim 은 만료된 임대만 다시 집는다`() {
        KitClock.fixed(start) {
            listOf(1L to 0, 0L to 1, -1L to 1, null to 1).forEach { (offset, changed) ->
                val id = ticket(TicketStatus.RUNNING, lockedUntil = offset?.let { start.plusSeconds(it) })
                assertEquals(changed, TICKET.transition(em, id, "claim"), "offset=$offset")
            }
        }
    }

    @Test
    fun `now 는 시계를 따른다`() {
        KitClock.fixed(start) { clock ->
            val id = ticket(TicketStatus.RUNNING, lockedUntil = start.plusSeconds(300))
            assertEquals(0, TICKET.transition(em, id, "claim"))
            clock.advance(300)
            assertEquals(1, TICKET.transition(em, id, "claim"))
        }
    }

    @Test
    fun `ANY 간선은 끝 상태에서도 나간다`() {
        val id = ticket(TicketStatus.DONE)
        assertEquals(1, TICKET.transition(em, id, "fail"))
        assertEquals(TicketStatus.FAILED, status(id))
    }

    @Test
    fun `transitionOrRaise`() {
        val id = ticket(TicketStatus.RUNNING)
        assertEquals(1, TICKET.transitionOrRaise(em, id, "finish"))
        val error = assertThrows<IllegalTransition> { TICKET.transitionOrRaise(em, id, "finish") }
        assertEquals(mapOf("current" to "done", "edge" to "finish"), error.extra)
        assertThrows<NotFound> { TICKET.transitionOrRaise(em, id + 100, "finish") }
        assertTrue(TICKET.can(TicketStatus.DEAD, "requeue"))
        assertFalse(TICKET.can(TicketStatus.DONE, "requeue"))
    }
}
