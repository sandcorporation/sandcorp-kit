package kr.co.sandcorp.kit.core.events

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.EntityManager
import jakarta.persistence.Id
import jakarta.persistence.Table
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.effects.delivering
import kr.co.sandcorp.kit.core.ids.Ulid
import org.hibernate.Session
import org.hibernate.exception.ConstraintViolationException
import org.hibernate.jdbc.Work
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.time.Instant

/** 구독 배달 처리 기록 — 영속 tombstone(지우지 않는다). [eventKey] 는 [eventKey] 함수의 값이고 다섯 칸은 조회·운영용이다. */
@Entity
@Table(name = "kit_core_processed_event", uniqueConstraints = [jakarta.persistence.UniqueConstraint(name = PROCESSED_UNIQUE_KEY, columnNames = ["event_key"])])
class ProcessedEvent(
    @Id @Column(length = 26) var id: String = "",
    @Column(name = "event_key", length = 64, nullable = false) var eventKey: String = "",
    @Column(name = "tenant_id", length = 26) var tenantId: String? = null,
    @Column(length = 200, nullable = false) var source: String = "",
    @Column(length = 100, nullable = false) var name: String = "",
    @Column(name = "subscriber_group", length = 100, nullable = false) var group: String = "",
    @Column(name = "event_id", length = 200, nullable = false) var eventId: String = "",
    @Column(name = "processed_at", nullable = false) var processedAt: Instant = Instant.EPOCH,
)

/**
 * 배달 한 건 — 구독 그룹마다 정확히 한 번. 트랜잭션 안에서 ① 세이브포인트로 처리 표 행을 넣고(유일 제약 [PROCESSED_UNIQUE_KEY] 위반만
 * 「이미 처리됨」) ② 구독자를 부른다(효과 입구 가드 표지 아래). 구독자 예외는 처리 표 행까지 되돌린다.
 */
class EventDelivery(private val em: EntityManager, transactions: PlatformTransactionManager, private val replayDays: Int = DEFAULT_REPLAY_DAYS) {
    private val outer = TransactionTemplate(transactions)

    enum class Result { DELIVERED, ALREADY_PROCESSED }

    fun deliver(envelope: EventEnvelope, group: String, handler: (EventEnvelope) -> Unit): Result {
        checkDeadline(envelope, KitClock.now(), replayDays)
        val key = envelope.key(group)
        return outer.execute {
            if (!insert(envelope, group, key)) return@execute Result.ALREADY_PROCESSED
            delivering(group, key) { handler(envelope) }
            Result.DELIVERED
        }
    }

    /** 처리 표에 이 사건이 이미 있는가(임대 만료 뒤 다시 집힌 행의 `lookup`). */
    fun processed(envelope: EventEnvelope, group: String): Boolean =
        em.createQuery("select count(p) from ProcessedEvent p where p.eventKey = :k", Long::class.javaObjectType)
            .setParameter("k", envelope.key(group)).singleResult > 0

    /**
     * 처리 표 행을 세이브포인트 안에서 넣는다. 유일 제약([PROCESSED_UNIQUE_KEY]) 위반만 「이미 처리됨」(false)이고, 다른 무결성 오류는 그대로 올린다.
     * 하이버네이트의 flush 실패는 트랜잭션을 롤백 전용으로 표시하므로 JDBC 로 직접 넣고, 스프링 중첩 트랜잭션 설정에 기대지 않도록
     * JDBC 세이브포인트를 직접 쓴다.
     */
    private fun insert(envelope: EventEnvelope, group: String, key: String): Boolean {
        em.flush() // 앞선 쓰기가 세이브포인트 밖에 남도록
        var inserted = false
        em.unwrap(Session::class.java).doWork(Work { connection: java.sql.Connection ->
            val savepoint = connection.setSavepoint()
            try {
                connection.prepareStatement(INSERT).use { statement ->
                    statement.setString(1, Ulid.next())
                    statement.setString(2, key)
                    statement.setString(3, envelope.tenantId)
                    statement.setString(4, envelope.source)
                    statement.setString(5, envelope.name)
                    statement.setString(6, group)
                    statement.setString(7, envelope.eventId)
                    statement.setObject(8, KitClock.now().atOffset(java.time.ZoneOffset.UTC))
                    statement.executeUpdate()
                }
                connection.releaseSavepoint(savepoint)
                inserted = true
            } catch (error: java.sql.SQLException) {
                if (!violatesProcessedKey(error)) throw error
                connection.rollback(savepoint)
            }
        })
        return inserted
    }

    private companion object {
        const val INSERT = "insert into kit_core_processed_event (id, event_key, tenant_id, source, name, subscriber_group, event_id, processed_at) values (?, ?, ?, ?, ?, ?, ?, ?)"
    }

    private fun violatesProcessedKey(error: Throwable): Boolean = generateSequence(error) { it.cause }.any { cause ->
        cause is ConstraintViolationException && cause.constraintName?.lowercase()?.contains(PROCESSED_UNIQUE_KEY) == true ||
            cause !is ConstraintViolationException && cause is java.sql.SQLException && cause.message?.lowercase()?.contains(PROCESSED_UNIQUE_KEY) == true
    }
}
