package kr.co.sandcorp.kit.core.outbox

import jakarta.persistence.EntityManager
import jakarta.persistence.LockModeType
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.errors.Phase
import kr.co.sandcorp.kit.core.errors.WorkerAction
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.transitions.Condition
import org.slf4j.LoggerFactory
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.TransactionDefinition
import org.springframework.transaction.support.TransactionTemplate
import java.net.InetAddress
import java.time.Duration
import java.time.Instant
import java.util.concurrent.CopyOnWriteArrayList

/** 한 바퀴에 집는 행 수. */
const val WORKER_BATCH = 20

/** 박동을 쓰는 간격. */
val HEARTBEAT_EVERY: Duration = Duration.ofSeconds(30)

/** 한 바퀴의 결과 — 처리한 행 수를 센다. */
data class Tally(var done: Int = 0, var retried: Int = 0, var dead: Int = 0, var unknown: Int = 0, var steps: Int = 0, val rows: MutableList<String> = mutableListOf())

/** 집은 행과 「다시 집힌 행인가」(앞 시도가 닿았을 수 있다). */
data class Claimed(val row: Outbox, val reclaimed: Boolean)

/**
 * Outbox 워커 본체(`spec/modules/core.md` 「워커」). 한 바퀴([runOnce]): 처리할 행을 `FOR UPDATE SKIP LOCKED` 로 집어 임대를 걸고
 * `sending` 으로 커밋한 뒤 행마다 처리기를 부르고 결과를 쓴다. 결과는 **지금 임대 주인일 때만** 쓴다(`attempts` 표지 + `locked_until >= now`).
 */
class OutboxWorker(
    private val em: EntityManager,
    private val transactions: PlatformTransactionManager,
    private val handlers: OutboxHandlers,
    private val tenants: TenantService,
    private val boundary: ErrorBoundary = ErrorBoundary(),
    private val batch: Int = WORKER_BATCH,
    /**
     * 워커의 모든 짧은 트랜잭션(집기·임대 연장·결과 저장·`failed` 콜백)의 전파. 기본은 호출자 트랜잭션에 합류하지 않는 새 트랜잭션 —
     * 바깥 업무 트랜잭션이 되돌려져도 이미 일어난 발송의 결과는 남는다. 시험이 되돌리는 시험 트랜잭션 안에서 도는 경우만 `REQUIRED`.
     */
    propagation: Int = TransactionDefinition.PROPAGATION_REQUIRES_NEW,
) {
    private val tx = TransactionTemplate(transactions).also { it.propagationBehavior = propagation }

    /** 바깥 호출(발송·재조회)은 호출자 트랜잭션 밖에서 — 처리기가 쓰는 결과가 바깥 업무 트랜잭션과 같이 되돌려지지 않는다. */
    private val outside = TransactionTemplate(transactions).also {
        it.propagationBehavior = if (propagation == TransactionDefinition.PROPAGATION_REQUIRED) TransactionDefinition.PROPAGATION_REQUIRED else TransactionDefinition.PROPAGATION_NOT_SUPPORTED
    }
    private val log = LoggerFactory.getLogger("sandcorp.kit.worker")
    private val ops = LoggerFactory.getLogger("sandcorp.kit.ops")
    private val steps = CopyOnWriteArrayList<(String) -> Int>()

    /** 다른 모듈의 일거리를 같은 바퀴에 붙인다(Outbox 뒤). 처리한 건수를 돌려준다. */
    fun addStep(step: (String) -> Int) {
        if (step !in steps) steps += step
    }

    /** 이 행의 이번 시도. [unsure] — 지금 `sending` 을 떠나면 앞(또는 이번) 시도의 결과를 모른다. */
    private class Attempt(var unsure: Boolean)

    fun defaultWorkerId(): String = "${runCatching { InetAddress.getLocalHost().hostName }.getOrDefault("localhost")}:${ProcessHandle.current().pid()}"

    fun beat(workerId: String) {
        tx.executeWithoutResult {
            val found = em.find(WorkerHeartbeat::class.java, workerId)
            if (found == null) em.persist(WorkerHeartbeat(workerId, KitClock.now())) else found.at = KitClock.now()
        }
    }

    /** 처리할 행을 집는다. */
    fun claim(limit: Int = batch): List<Claimed> = tx.execute {
        val at = KitClock.now()
        val rows = em.createQuery(
            "select o from Outbox o where (o.status = :p and o.dueAt <= :now) or (o.status = :s and o.lockedUntil < :now) order by o.dueAt, o.id",
            Outbox::class.java,
        ).setParameter("p", OutboxStatus.PENDING).setParameter("s", OutboxStatus.SENDING).setParameter("now", at)
            .setMaxResults(limit).setLockMode(LockModeType.PESSIMISTIC_WRITE)
            .setHint("jakarta.persistence.lock.timeout", -2) // SKIP LOCKED
            .resultList
        val claimed = mutableListOf<Claimed>()
        for (row in rows) {
            // 임대가 끝난 sending, 또는 앞 재조회가 실패해 재시도 대기 중인 행 — lookup 부터.
            val reclaimed = row.status == OutboxStatus.SENDING || row.lookupFirst
            val until = at.plus(LEASE)
            val guard = Condition("e.status = :kit_gs AND e.attempts = :kit_ga", mapOf("kit_gs" to row.status, "kit_ga" to row.attempts))
            val picked = OUTBOX.transition(em, row.id, "pick", guard, mapOf("lockedUntil" to until, "attempts" to row.attempts + 1))
            if (picked > 0) {
                em.detach(row)
                row.status = OutboxStatus.SENDING
                row.lockedUntil = until
                row.attempts += 1
                claimed += Claimed(row, reclaimed)
            }
        }
        claimed
    }

    /** 한 바퀴. */
    fun runOnce(workerId: String = defaultWorkerId()): Tally {
        val tally = Tally()
        val picked = claim()
        for ((i, claimed) in picked.withIndex()) {
            val row = claimed.row
            tally.rows += row.id
            // 아직 차례가 오지 않은 행의 임대를 이어 준다 — 앞 행이 오래 걸려도 남에게 넘어가지 않게.
            keep(picked.drop(i + 1).map { it.row })
            val attempt = Attempt(unsure = claimed.reclaimed)
            try {
                process(row, attempt, tally)
            } catch (error: Exception) { // 처리기 밖의 예상 밖 예외 — 그 행만 재시도, 묶음은 계속
                log.error("Outbox {}({}): 처리기 예외", row.id, row.topic, error)
                runCatching {
                    scope(row) { count(tally, retry(row, handlers.forTopic(row.topic), "${error.javaClass.simpleName}: ${error.message}", attempt.unsure)) }
                }.onFailure { log.error("Outbox {}: 재시도 쓰기 실패", row.id, it) }
            }
        }
        for (step in steps) tally.steps += step(workerId)
        return tally
    }

    private fun <T> scope(row: Outbox, block: () -> T): T {
        val tenantId = row.tenantId ?: return TenantRuntime.withNone(block)
        val ref = tenants.byId(tenantId)?.ref() ?: throw IllegalStateException("Outbox ${row.id}: 테넌트 $tenantId 이(가) 없다")
        return TenantRuntime.with(ref, block)
    }

    private fun mark(row: Outbox) = Condition("e.status = :kit_ms AND e.attempts = :kit_ma", mapOf("kit_ms" to OutboxStatus.SENDING, "kit_ma" to row.attempts))

    /** 주인 조건 — 표지 AND 마감(`locked_until >= now`, 쓰는 순간의 now). */
    private fun mine(row: Outbox) = Condition(
        "e.status = :kit_ms AND e.attempts = :kit_ma AND e.lockedUntil >= :kit_now",
        mapOf("kit_ms" to OutboxStatus.SENDING, "kit_ma" to row.attempts, "kit_now" to KitClock.now()),
    )

    /** 이 행의 임대를 다시 확인하고 늘린다. 이미 끝났으면 `null`. */
    private fun renew(row: Outbox): Instant? = tx.execute {
        val until = KitClock.now().plus(LEASE)
        val changed = em.createQuery(
            "update Outbox e set e.lockedUntil = :until where e.id = :id and e.status = :s and e.attempts = :a and e.lockedUntil >= :now",
        ).setParameter("until", until).setParameter("id", row.id).setParameter("s", OutboxStatus.SENDING)
            .setParameter("a", row.attempts).setParameter("now", KitClock.now()).executeUpdate()
        if (changed > 0) until else null
    }

    private fun keep(rest: List<Outbox>) {
        if (rest.isEmpty()) return
        tx.executeWithoutResult {
            val until = KitClock.now().plus(LEASE)
            for (r in rest) {
                em.createQuery("update Outbox e set e.lockedUntil = :until where e.id = :id and e.status = :s and e.attempts = :a")
                    .setParameter("until", until).setParameter("id", r.id).setParameter("s", OutboxStatus.SENDING).setParameter("a", r.attempts).executeUpdate()
            }
        }
    }

    private fun process(row: Outbox, attempt: Attempt, tally: Tally) {
        // 보내기(·재조회) 직전에 임대를 다시 확인하고 늘린다. 이미 끝났으면 손대지 않는다 — 만료 회수가 lookup 부터 한다.
        val until = renew(row)
        if (until == null) {
            log.warn("Outbox {}: 차례가 왔을 때 임대가 끝나 있었다 — 건너뜀", row.id)
            return
        }
        row.lockedUntil = until
        val handler = handlers.forTopic(row.topic)
        scope(row) {
            if (handler == null) {
                if (finish(row, null, OutboxStatus.DEAD, "처리기 없음: ${row.topic}", attempt.unsure)) tally.dead++
                return@scope
            }
            if (attempt.unsure) {
                val seen = try {
                    outside.execute { handler.lookup(row) }
                } catch (error: Exception) { // 일시 조회 실패 — 다음 시도도 lookup 부터
                    log.warn("Outbox {}: 재조회 실패 — 다음 시도도 lookup 부터", row.id, error)
                    count(tally, retry(row, handler, "${error.javaClass.simpleName}: ${error.message}", true))
                    return@scope
                }
                if (seen == Seen.DONE) {
                    if (finish(row, handler, OutboxStatus.DONE, "")) tally.done++
                    return@scope
                }
                if (seen == Seen.UNKNOWN) {
                    log.warn("Outbox {}: 앞 시도 결과를 알 수 없다 — unknown", row.id)
                    if (finish(row, handler, OutboxStatus.UNKNOWN, "재조회 불가: 사람 확인 필요")) {
                        tally.unknown++
                        ops.error("워커 outbox:{} 사람 확인 필요 — 재조회 불가", row.topic)
                    }
                    return@scope
                }
            }
            attempt.unsure = true // 여기서부터 끝 쓰기 전까지 터지면 보냈는지 모른다
            try {
                outside.execute { handler.send(row) }
            } catch (error: Exception) { // 갈래로 결과를 정한다(워커 결과 표)
                settle(row, handler, error, tally)
                return@scope
            }
            if (finish(row, handler, OutboxStatus.DONE, "")) tally.done++
        }
    }

    /** `send` 단계 예외 → [ErrorBoundary.workerOutcome]. 재시도·곧바로 dead·unknown(사람 확인). */
    private fun settle(row: Outbox, handler: OutboxHandler, error: Exception, tally: Tally) {
        val outcome = boundary.workerOutcome(error, Phase.SEND)
        log.warn("Outbox {}({}): {} → {}", row.id, row.topic, outcome.error, outcome.action, error)
        when (outcome.action) {
            WorkerAction.RETRY -> count(tally, retry(row, handler, outcome.error, false))
            WorkerAction.UNKNOWN -> if (finish(row, handler, OutboxStatus.UNKNOWN, outcome.error)) tally.unknown++
            WorkerAction.FAIL -> if (finish(row, handler, OutboxStatus.DEAD, outcome.error)) tally.dead++
        }
        boundary.workerReport(error, outcome, "outbox:${row.topic}") // 상태 확정 뒤
    }

    private fun count(tally: Tally, retried: Boolean?) {
        if (retried == true) tally.retried++ else if (retried == false) tally.dead++
    }

    /**
     * 다시 대기로(참) 또는 횟수를 다 써 dead(거짓). 임대를 잃었으면 아무것도 바꾸지 않는다(null).
     * [lookupFirst] — 앞 시도의 결과를 아직 모른다(다음 집기가 `lookup` 부터).
     */
    private fun retry(row: Outbox, handler: OutboxHandler?, error: String, lookupFirst: Boolean): Boolean? {
        var failures = row.attempts
        if (RETRY_MINUTES.size < failures && failures < row.maxAttempts) {
            // 간격표보다 몫이 큰 행(운영 재큐·enqueue(max_attempts>8)) — 표를 처음부터 다시 돈다.
            failures = (failures - 1) % RETRY_MINUTES.size + 1
        }
        val delay = retryDelay(failures)
        if (delay == null || row.attempts >= row.maxAttempts) {
            if (!finish(row, handler, OutboxStatus.DEAD, error, lookupFirst)) return null
            ops.error("워커 outbox:{} 재시도 소진: {}", row.topic, error)
            return false
        }
        val written = tx.execute {
            OUTBOX.transition(
                em, row.id, "retry", mine(row),
                mapOf("dueAt" to KitClock.now().plus(delay), "lockedUntil" to null, "lookupFirst" to lookupFirst, "lastError" to error.take(2000)),
            )
        }
        return if (written > 0) true else null
    }

    /**
     * 끝 상태를 쓴다 — 지금 임대 주인일 때만. 못 썼으면 거짓(처리기 `failed` 도 부르지 않는다).
     * [lookupFirst] 는 결과를 모른 채 `dead` 로 끝나는 행만 참.
     */
    internal fun finish(row: Outbox, handler: OutboxHandler?, status: OutboxStatus, error: String, lookupFirst: Boolean = false): Boolean {
        val edge = when (status) {
            OutboxStatus.DONE -> "finish"
            OutboxStatus.DEAD -> "give_up"
            OutboxStatus.UNKNOWN -> "uncertain"
            else -> error("끝 상태가 아니다: $status")
        }
        val written = tx.execute {
            OUTBOX.transition(
                em, row.id, edge, mine(row),
                mapOf("lockedUntil" to null, "lookupFirst" to lookupFirst, "finishedAt" to KitClock.now(), "lastError" to (if (error.isEmpty()) row.lastError else error.take(2000))),
            )
        }
        if (written == 0) {
            log.warn("Outbox {}: 임대를 잃어 끝 상태 {} 를 쓰지 않았다", row.id, status)
            return false
        }
        if (handler != null && (status == OutboxStatus.DEAD || status == OutboxStatus.UNKNOWN)) {
            val fresh = tx.execute { em.flush(); em.clear(); em.find(Outbox::class.java, row.id)?.also { em.detach(it) } }
            if (fresh != null) callFailed(fresh, handler)
        }
        return true
    }

    /** 처리기 `failed` 콜백 — 끝 상태를 쓴 트랜잭션이 커밋된 뒤 자기 트랜잭션에서 부른다. 예외를 내도 행 상태는 그대로 두고 운영 로그에 남긴다 — 재시도하지 않는다. */
    private fun callFailed(row: Outbox, handler: OutboxHandler) {
        try {
            tx.executeWithoutResult { handler.failed(row, row.lastError) }
        } catch (error: Exception) {
            ops.error("Outbox {}({}): failed 콜백 예외 — 행 상태 {} 는 그대로", row.id, row.topic, row.status.name.lowercase(), error)
        }
    }
}
