package kr.co.sandcorp.kit.ai

import jakarta.persistence.EntityManager
import jakarta.persistence.LockModeType
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NeedsHuman
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.errors.Transient
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.transitions.Condition
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.math.BigDecimal
import java.math.RoundingMode
import java.time.Duration
import java.time.ZoneId

/** 모델 단가(USD / 100만 토큰). */
data class Price(val input: BigDecimal, val output: BigDecimal, val cached: BigDecimal)

/** AI 설정(spec/modules/ai.md 「설정」) — 스타터가 `sandcorp.kit.ai.*` 에서 채운다. */
data class AiSettings(
    /** 용도 → `제공자:모델` 목록(앞이 기본, 뒤는 대체). */
    val routes: Map<String, List<String>> = emptyMap(),
    val prices: Map<String, Price> = emptyMap(),
    val krwPerUsd: BigDecimal = BigDecimal(1400),
    val monthlyLimitKrw: BigDecimal = BigDecimal(50000),
    val budgetTz: String = "Asia/Seoul",
    val maxTokens: Int = 1024,
    val storeInput: Boolean = false,
    val ruleMaxDepth: Int = 3,
    val proposalTtlHours: Long = 72,
    val executeLeaseSeconds: Long = 300,
    /** 화면 표시 이름 `{코드: 이름}`. */
    val labels: Map<String, String> = emptyMap(),
) {
    /** 용도 `a.b` 의 경로가 없으면 `a` 를 찾는다. 둘 다 없으면 `ai_not_configured`. */
    fun route(purpose: String): List<Target> {
        val names = routes[purpose]?.takeIf { it.isNotEmpty() } ?: routes[purpose.substringBefore('.')]?.takeIf { it.isNotEmpty() }
            ?: throw AiNotConfigured("AI 용도 경로가 없다: $purpose")
        return names.map { Target(it.substringBefore(':'), it.substringAfter(':', "")) }
    }

    fun price(target: Target): Price = prices[target.key] ?: throw AiNotConfigured("모델 단가가 없다: ${target.key}")

    /** 경로가 부르는 제공자 이름(점검·기동·health). */
    fun routeProviders(): List<String> = routes.values.flatten().map { it.substringBefore(':') }.toSortedSet().toList()

    fun monthOf(at: java.time.Instant): String =
        java.time.format.DateTimeFormatter.ofPattern("yyyy-MM").format(at.atZone(ZoneId.of(budgetTz)))
}

data class Target(val provider: String, val model: String) {
    val key: String get() = "$provider:$model"
}

class AiNotConfigured(message: String = "") : NeedsHuman(message) {
    override val defaultCode: String get() = "ai_not_configured"
    override val status: Int get() = 500
}

class AiBudgetExceeded(message: String = "", extra: Map<String, String> = emptyMap()) : Rejected(message, extra = extra) {
    override val defaultCode: String get() = "ai_budget_exceeded"
    override val status: Int get() = 429
}

class AiUnavailable(message: String = "", extra: Map<String, String> = emptyMap()) : Transient(message, extra = extra) {
    override val defaultCode: String get() = "ai_unavailable"
}

class AiRefused(message: String = "", extra: Map<String, String> = emptyMap()) : Rejected(message, extra = extra) {
    override val defaultCode: String get() = "ai_refused"
    override val status: Int get() = 422
}

class PromptMissing(message: String = "") : NeedsHuman(message) {
    override val defaultCode: String get() = "prompt_missing"
}

class PromptVariableMissing(message: String = "", fields: Map<String, List<String>> = emptyMap()) : Rejected(message, fields = fields) {
    override val defaultCode: String get() = "prompt_variable_missing"
}

private val PER = BigDecimal(1_000_000)
private val STEP = 4

/** usage 의 원화 비용 — 0.0001원 단위로 올린다. */
fun costKrw(price: Price, usage: Usage, krwPerUsd: BigDecimal): BigDecimal {
    val usd = (BigDecimal(usage.input) * price.input + BigDecimal(usage.output) * price.output + BigDecimal(usage.cached) * price.cached).divide(PER)
    return (usd * krwPerUsd).setScale(STEP, RoundingMode.CEILING)
}

/** 입력 토큰 상한 추정 — UTF-8 바이트 ÷ 2(올림). 한글 한 자 1.5, 영문 한 자 0.5 토큰으로 넉넉히 잡는다. */
fun estimateInputTokens(request: LlmRequest): Long {
    val text = StringBuilder(request.system)
    request.messages.forEach { text.append(it.content) }
    request.responseSchema?.let { text.append(AI_MAPPER.writeValueAsString(it)).append(" ".repeat(80)) }
    request.tools.forEach { text.append(it.name).append(it.description).append(AI_MAPPER.writeValueAsString(it.inputSchema)) }
    return (text.toString().toByteArray(Charsets.UTF_8).size + 1L) / 2
}

/** 예약액 = 입력 추정 × 입력 단가 + `max_tokens` × 출력 단가. */
fun maxCostKrw(price: Price, request: LlmRequest, krwPerUsd: BigDecimal): BigDecimal =
    costKrw(price, Usage(input = estimateInputTokens(request), output = request.maxTokens.toLong()), krwPerUsd)

/** 사건을 내보내는 입구(`ai.run.completed` 등) — 스타터가 Spring 이벤트로 잇는다. */
fun interface AiEvents {
    fun emit(name: String, id: String)
}

/** 15분 넘게 정산 안 된 예약은 워커가 최대 비용으로 확정한다. */
val STALE_AFTER: Duration = Duration.ofMinutes(15)

/** 월 예산 장부 — 예약(`reserve`)·정산(`settle`)·시한 지난 예약 확정(`settleStale`). */
class AiLedger(
    private val em: EntityManager,
    private val transactions: PlatformTransactionManager,
    private val settings: () -> AiSettings,
    private val events: AiEvents = AiEvents { _, _ -> },
) {
    private val tx = TransactionTemplate(transactions)

    /** 달 행을 만든다 — 잠그는 쓰기 앞에서. 동시에 다른 호출이 만들었으면(유일 제약) 그 문장만 되돌린다(savepoint). */
    private fun ensureBudget(month: String) {
        if (find(month, false) != null) return
        val tenant = TenantRuntime.current().id
        em.flush()
        em.unwrap(org.hibernate.Session::class.java).doWork(InsertBudget(month, tenant))
    }

    private class InsertBudget(private val month: String, private val tenant: String) : org.hibernate.jdbc.Work {
        override fun execute(connection: java.sql.Connection) {
            val savepoint = if (connection.autoCommit) null else connection.setSavepoint()
            try {
                connection.prepareStatement("INSERT INTO kit_ai_aibudget (\"month\", spent, reserved, tenant_id) VALUES (?, 0, 0, ?)").use {
                    it.setString(1, month)
                    it.setString(2, tenant)
                    it.executeUpdate()
                }
                savepoint?.let(connection::releaseSavepoint)
            } catch (e: java.sql.SQLException) {
                savepoint?.let(connection::rollback) // 동시에 다른 호출이 만들었다
            }
        }
    }

    private fun find(month: String, lock: Boolean): AiBudget? {
        val query = em.createQuery("select b from AiBudget b where b.month = :m", AiBudget::class.java).setParameter("m", month)
        if (lock) query.setLockMode(LockModeType.PESSIMISTIC_WRITE)
        return query.resultList.firstOrNull()
    }

    /** 예약하거나 `budget_exceeded` 로 남긴다. [run] 은 아직 저장 전이다. */
    fun reserve(run: AiRun, amount: BigDecimal): AiRun {
        return tx.execute {
            ensureBudget(run.month)
            val budget = find(run.month, true) ?: throw KitConfigError("AI 예산 행이 없다: ${run.month}")
            val now = KitClock.now()
            if (budget.spent + budget.reserved + amount > settings().monthlyLimitKrw) {
                AI_RUNS.checkInitial(AiStatus.BUDGET_EXCEEDED)
                run.status = AiStatus.BUDGET_EXCEEDED
                run.createdAt = now
                run.settledAt = now
                em.persist(run)
                em.flush()
                events.emit("ai.run.completed", run.id)
                return@execute run
            }
            budget.reserved = budget.reserved + amount
            run.reservedKrw = amount
            AI_RUNS.checkInitial(AiStatus.PENDING)
            run.status = AiStatus.PENDING
            run.createdAt = now
            em.persist(run)
            em.flush()
            run
        }
    }

    /** 예약을 풀고 실제 비용을 예약한 달에 더한다. 이미 정산됐으면 아무것도 안 하고 거짓. */
    fun settle(
        run: AiRun,
        amount: BigDecimal,
        status: AiStatus,
        usage: Usage? = null,
        output: Map<String, Any?>? = null,
        latencyMs: Int = 0,
        error: String = "",
        errorCode: String = "",
    ): Boolean {
        return tx.execute {
            ensureBudget(run.month)
            val budget = find(run.month, true) ?: throw KitConfigError("AI 예산 행이 없다: ${run.month}")
            val edge = "settle_${status.name.lowercase()}" // 없는 도착 상태면 KitConfigError(간선 없음)
            val values = linkedMapOf<String, Any?>(
                "costKrw" to amount,
                "settledAt" to KitClock.now(),
                "latencyMs" to latencyMs,
                "error" to error.take(2000),
                "errorCode" to errorCode,
            )
            if (usage != null) values["usage"] = usage.asJson()
            if (output != null) values["output"] = output
            if (AI_RUNS.transition(em, run.id, edge, Condition("e.settledAt IS NULL"), values) == 0) return@execute false
            budget.reserved = budget.reserved - run.reservedKrw
            budget.spent = budget.spent + amount
            em.flush()
            reload(run)
            events.emit("ai.run.completed", run.id)
            true
        }
    }

    /** 조건부 갱신이 바꾼 행을 다시 읽는다. */
    fun reload(run: AiRun): AiRun {
        if (em.contains(run)) em.refresh(run) else return em.find(AiRun::class.java, run.id)
        return run
    }

    /** 15분 넘게 정산 안 된 예약(호출 중 죽은 프로세스)을 최대 비용(예약액)으로 확정한다. */
    fun settleStale(): Int {
        val cutoff = KitClock.now().minus(STALE_AFTER)
        val stale = em.createQuery("select r from AiRun r where r.settledAt is null and r.status = :s and r.createdAt < :cut order by r.createdAt", AiRun::class.java)
            .setParameter("s", AiStatus.PENDING).setParameter("cut", cutoff).resultList.toList()
        var done = 0
        for (run in stale) {
            if (settle(run, run.reservedKrw, AiStatus.ERROR, error = "unsettled: 예약 시한 초과")) done++
        }
        return done
    }
}
