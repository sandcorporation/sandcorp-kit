package kr.co.sandcorp.kit.core.testapp

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.EnumType
import jakarta.persistence.Enumerated
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.Table
import kr.co.sandcorp.kit.core.ext.KitRuntime
import kr.co.sandcorp.kit.core.ext.KitTesting
import kr.co.sandcorp.kit.core.transitions.ANY
import kr.co.sandcorp.kit.core.transitions.Condition
import kr.co.sandcorp.kit.core.transitions.Edge
import kr.co.sandcorp.kit.core.transitions.Kind
import kr.co.sandcorp.kit.core.transitions.StateMachine
import java.time.Instant

enum class TicketStatus { PENDING, RUNNING, DONE, FAILED, DEAD }

/** 시험 모델 — 임대 만료 회수 claim·ANY·manual 간선을 모두 쓴다(`kit_testapp.Ticket`). */
@Entity
@Table(name = "kit_testapp_ticket")
class Ticket(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Enumerated(EnumType.STRING) var status: TicketStatus = TicketStatus.PENDING,
    var attempts: Int = 0,
    @Column(name = "locked_until") var lockedUntil: Instant? = null,
    var note: String = "",
)

val TICKET: StateMachine<TicketStatus> by lazy {
    KitRuntime.testing = true
    KitTesting.unsealed {
        StateMachine(
            entity = Ticket::class.java,
            label = "kit_testapp.Ticket",
            states = TicketStatus::class.java,
            kinds = mapOf(
                TicketStatus.PENDING to Kind.OPEN,
                TicketStatus.RUNNING to Kind.LEASED,
                TicketStatus.DONE to Kind.DONE,
                TicketStatus.FAILED to Kind.FAILED,
                TicketStatus.DEAD to Kind.FAILED,
            ),
            initial = setOf(TicketStatus.PENDING),
            edges = mapOf(
                "claim" to Edge(
                    setOf(TicketStatus.PENDING, TicketStatus.RUNNING),
                    TicketStatus.RUNNING,
                    where = Condition(
                        "e.status <> :running OR e.lockedUntil IS NULL OR e.lockedUntil <= :now",
                        mapOf("running" to TicketStatus.RUNNING),
                    ),
                ),
                "finish" to Edge(setOf(TicketStatus.RUNNING), TicketStatus.DONE),
                "fail" to Edge(ANY, TicketStatus.FAILED),
                "requeue" to Edge(setOf(TicketStatus.DEAD, TicketStatus.FAILED), TicketStatus.PENDING, manual = true),
            ),
        )
    }
}
