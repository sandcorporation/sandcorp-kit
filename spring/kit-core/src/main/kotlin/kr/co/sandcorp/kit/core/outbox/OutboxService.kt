package kr.co.sandcorp.kit.core.outbox

import jakarta.persistence.EntityManager
import jakarta.persistence.LockModeType
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import org.slf4j.LoggerFactory
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.time.Instant

/**
 * Outbox 쓰기 입구. [enqueue] 는 **호출한 쪽 트랜잭션 안에서** 행을 쓴다 — 업무 변경이 롤백되면 행도 없다.
 * 보내는 일은 커밋 뒤 워커([OutboxWorker])만 한다.
 */
class OutboxService(
    private val em: EntityManager,
    private val handlers: OutboxHandlers,
    private val transactions: PlatformTransactionManager,
) {
    private val ops = LoggerFactory.getLogger("sandcorp.kit.ops")

    /**
     * 행을 쓴다. 등록되지 않은 [topic] 은 [KitConfigError]. 같은 (topic, [idempotencyKey]) 행이 이미 있으면 그 행을 돌려준다.
     * [tenantId] 기본은 지금 문맥의 테넌트(없으면 전역 행).
     */
    fun enqueue(
        topic: String,
        payload: Map<String, Any?>,
        idempotencyKey: String,
        dueAt: Instant? = null,
        maxAttempts: Int = DEFAULT_MAX_ATTEMPTS,
        tenantId: String? = TenantRuntime.currentOrNull()?.id,
    ): Outbox {
        if (handlers.forTopic(topic) == null) throw KitConfigError("outbox topic '$topic' 의 처리기가 등록되지 않았다")
        existing(topic, idempotencyKey)?.let { return it }
        OUTBOX.checkInitial(OutboxStatus.PENDING)
        val now = KitClock.now()
        val row = Outbox(
            id = Ulid.next(), tenantId = tenantId, topic = topic, payload = payload, idempotencyKey = idempotencyKey,
            dueAt = dueAt ?: now, maxAttempts = maxAttempts, createdAt = now,
        )
        em.persist(row)
        return row
    }

    fun existing(topic: String, idempotencyKey: String): Outbox? =
        em.createQuery("select o from Outbox o where o.topic = :t and o.idempotencyKey = :k", Outbox::class.java)
            .setParameter("t", topic).setParameter("k", idempotencyKey).resultList.firstOrNull()

    /** 행을 잠그고 읽는다(워커와 겹치지 않게). 호출한 쪽 트랜잭션 안에서. */
    fun lock(topic: String, idempotencyKey: String): Outbox? =
        em.createQuery("select o from Outbox o where o.topic = :t and o.idempotencyKey = :k", Outbox::class.java)
            .setParameter("t", topic).setParameter("k", idempotencyKey).setLockMode(LockModeType.PESSIMISTIC_WRITE).resultList.firstOrNull()

    /** `pending` 행을 `done` 으로(취소). 다른 상태면 [kr.co.sandcorp.kit.core.errors.IllegalTransition]. 호출한 쪽 트랜잭션 안에서. */
    fun cancel(row: Outbox, reason: String = "cancelled") {
        OUTBOX.transitionOrRaise(em, row.id, "cancel", fields = mapOf("finishedAt" to KitClock.now(), "lastError" to reason))
        if (em.contains(row)) em.refresh(row)
    }

    /**
     * `dead`·`unknown` 행을 `pending` 으로 되돌린다(`outbox.requeue`). `attempts` 는 되돌리지 않고 `max_attempts = attempts + 8` 로
     * 재시도 몫을 늘린다. `lookup_first` 는 그대로 둔다. topic 의 적격 훅이 `Rejected` 를 올리면 행은 그대로다.
     */
    fun requeue(rowId: String, actor: String): Outbox {
        val done = TransactionTemplate(transactions).execute {
            val row = em.find(Outbox::class.java, rowId, LockModeType.PESSIMISTIC_WRITE) ?: throw NotFound("Outbox $rowId 이(가) 없다")
            handlers.requeueCheckFor(row.topic)?.invoke(row)
            val now = KitClock.now()
            OUTBOX.transitionOrRaise(
                em, rowId, "requeue",
                fields = mapOf("dueAt" to now, "lockedUntil" to null, "finishedAt" to null, "maxAttempts" to row.attempts + DEFAULT_MAX_ATTEMPTS),
            )
            em.refresh(row)
            row
        }
        ops.info("outbox requeue {} ({}) actor={}", rowId, done.topic, actor)
        return done
    }
}
