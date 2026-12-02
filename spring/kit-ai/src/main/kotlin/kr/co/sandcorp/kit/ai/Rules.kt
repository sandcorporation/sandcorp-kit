package kr.co.sandcorp.kit.ai

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.audit.AuditContexts
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.errors.NotPermitted
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.scopes.Scopes
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.SESSION_ISSUER
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.Via
import kr.co.sandcorp.kit.perm.Perm
import org.slf4j.LoggerFactory
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.math.BigDecimal
import java.time.Duration

const val MANAGE_SCOPE = "ai.manage"
val RULE_LEASE: Duration = Duration.ofMinutes(5)
const val MAX_ATTEMPTS = 3
val WINDOW: Duration = Duration.ofDays(7)

class RuleScopeExceedsOwner(message: String = "") : NotPermitted(message) {
    override val defaultCode: String get() = "rule_scope_exceeds_owner"
    override val security: Boolean get() = true
}

/** 조건 연산자 — `(걸림 필드 값, 조건 값) -> 참/거짓`. */
fun interface RuleOperator {
    fun test(left: Any?, right: Any?): Boolean
}

private fun numeric(value: Any?): BigDecimal? = if (value is Number) BigDecimal(value.toString()) else null

private fun looseEquals(left: Any?, right: Any?): Boolean {
    val a = numeric(left)
    val b = numeric(right)
    return if (a != null && b != null) a.compareTo(b) == 0 else left == right
}

private fun truthy(value: Any?): Boolean = when (value) {
    null -> false
    is Boolean -> value
    is Number -> BigDecimal(value.toString()).signum() != 0
    is String -> value.isNotEmpty()
    is Collection<*> -> value.isNotEmpty()
    is Map<*, *> -> value.isNotEmpty()
    else -> true
}

/** 수끼리·글자끼리만 비교한다(섞이면 거짓). */
private fun ordered(test: (Int) -> Boolean) = RuleOperator { left, right ->
    val a = numeric(left)
    val b = numeric(right)
    when {
        a != null && b != null -> test(a.compareTo(b))
        left is String && right is String -> test(left.compareTo(right))
        else -> false
    }
}

/** 걸림 한 건 처리 중 임대를 잃은 표시(이 쪽 제안을 되돌린다). */
private class Lost : RuntimeException()

/**
 * 자동화 규칙(spec/modules/ai.md 「자동화 규칙」) — 이벤트가 걸리면 AI 가 초안을 쓰고 제안(승인 큐)을 만든다.
 * 규칙 스코프는 owner 스코프 안이어야 하고, auto 는 키트 웹 세션만 만든다.
 */
class Rules(
    private val em: EntityManager,
    transactions: PlatformTransactionManager,
    private val perm: Perm,
    private val recorder: AuditRecorder,
    private val proposals: Proposals,
    private val service: AiService,
    private val actions: ActionRegistry,
    private val settings: () -> AiSettings,
    private val events: AiEvents = AiEvents { _, _ -> },
) {
    private val tx = TransactionTemplate(transactions)
    private val log = LoggerFactory.getLogger(Rules::class.java)
    private val operators = LinkedHashMap<String, RuleOperator>().apply {
        put("eq", RuleOperator { l, r -> looseEquals(l, r) })
        put("ne", RuleOperator { l, r -> !looseEquals(l, r) })
        put("gt", ordered { it > 0 })
        put("gte", ordered { it >= 0 })
        put("lt", ordered { it < 0 })
        put("lte", ordered { it <= 0 })
        put("in", RuleOperator { l, r -> r is Collection<*> && r.any { looseEquals(l, it) } })
        put("contains", RuleOperator { l, r -> if (l is String && r is String) r in l else l is Collection<*> && l.any { looseEquals(it, r) } })
        put("exists", RuleOperator { l, r -> (l != null) == truthy(r) })
    }

    private fun tenantId(): String = TenantRuntime.current().id

    /** 조건 연산자를 더한다(확장 지점). 같은 이름을 다른 구현으로 다시 걸면 등록 오류. */
    fun operator(name: String, operator: RuleOperator) {
        if (name.isEmpty()) throw KitConfigError("조건 연산자 이름이 비었다")
        val before = operators.putIfAbsent(name, operator)
        if (before != null && before !== operator) throw KitConfigError("조건 연산자가 겹친다: $name")
    }

    private fun <T> audited(principal: Principal, block: () -> T): T = if (AuditContexts.current() != null) block() else AuditContexts.with(principal, block = block)

    private fun webSession(principal: Principal): Boolean = principal.iss == SESSION_ISSUER && principal.via == Via.WEB && principal.userId != null

    /** 조건 모양 검사 — 틀리면 [InvalidArgs]. */
    private fun clauses(condition: Any?): List<Map<String, Any?>> {
        if (condition !is List<*>) throw InvalidArgs("조건은 목록이다", fields = mapOf("condition" to listOf("invalid")))
        return condition.mapIndexed { index, clause ->
            val where = "condition[$index]"
            if (clause !is Map<*, *> || (clause.keys - setOf("field", "op", "value")).isNotEmpty()) throw InvalidArgs("조건 항목은 {field, op, value}", fields = mapOf(where to listOf("invalid")))
            val field = clause["field"]
            val op = clause["op"]
            if (field !is String || field.isEmpty()) throw InvalidArgs("조건 field 가 필요하다", fields = mapOf(where to listOf("field")))
            if (op !is String || op !in operators) throw InvalidArgs("모르는 조건 연산자", fields = mapOf(where to listOf("op")))
            linkedMapOf("field" to field, "op" to op, "value" to clause["value"])
        }
    }

    /** 모든 항목이 참인가(빈 조건은 참). 모르는 연산자는 거짓(저장 뒤 연산자가 사라진 경우). */
    fun matches(condition: List<Any?>, fields: Map<String, Any?>): Boolean = condition.all { clause ->
        val map = clause as? Map<*, *> ?: return false
        val op = operators[map["op"] as? String] ?: return false
        val field = map["field"] as? String ?: return false
        op.test(fields[field], map["value"])
    }

    private fun within(held: Iterable<String>, wanted: Iterable<String>, target: Rule? = null) {
        if (!Scopes.coversAll(held, Scopes.normalize(wanted))) {
            throw recorder.refuse(RuleScopeExceedsOwner("규칙 스코프가 owner·바꾸는 사람 스코프보다 넓다"), MANAGE_SCOPE, "rule_scope_exceeds_owner", "rule", target?.id ?: "")
        }
    }

    /** 규칙을 만든다. owner = 부른 사람(`ai.manage`). 규칙 스코프는 owner 스코프 안이어야 한다. */
    fun saveRule(owner: Principal, name: String, trigger: String, purpose: String, actionKey: String, scopes: Collection<String>, condition: Any? = emptyList<Any?>(), mode: String = RuleMode.APPROVE, promptKey: String = "", enabled: Boolean = true): Rule {
        val userId = owner.userId ?: throw recorder.refuse(SessionRequired("사람 사용자만 규칙 owner 가 될 수 있다"), MANAGE_SCOPE, "requester")
        return audited(owner) {
            perm.require(owner, MANAGE_SCOPE)
            val parsed = clauses(condition)
            if (mode !in RuleMode.ALL) throw InvalidArgs("mode 는 auto·approve", fields = mapOf("mode" to listOf("invalid")))
            if (mode == RuleMode.AUTO && !webSession(owner)) throw recorder.refuse(SessionRequired("auto 규칙은 키트 웹 세션에서만 만든다"), MANAGE_SCOPE, "session_required")
            if (trigger.isEmpty() || purpose.isEmpty() || name.isEmpty()) throw InvalidArgs("이름·트리거·용도가 필요하다", fields = mapOf("trigger" to listOf("required")))
            val act = try {
                actions.find(actionKey)
            } catch (e: UnknownAction) {
                throw InvalidArgs("모르는 동작", fields = mapOf("action_key" to listOf("unknown")))
            }
            Scopes.invalidPatterns(scopes).takeIf { it.isNotEmpty() }?.let { throw InvalidArgs("틀린 스코프", fields = mapOf("scopes" to it)) }
            val wanted = Scopes.normalize(scopes)
            if (!Scopes.has(wanted, act.scope)) throw InvalidArgs("규칙 스코프가 동작 스코프 ${act.scope} 를 덮지 않는다", fields = mapOf("scopes" to listOf("action")))
            within(owner.scopes, wanted)
            tx.execute {
                val at = KitClock.now()
                val rule = Rule(name = name, trigger = trigger, condition = parsed, purpose = purpose, promptKey = promptKey, actionKey = act.key, mode = mode, scopes = wanted.sorted(), enabled = enabled, owner = userId, createdAt = at, updatedAt = at)
                em.persist(rule)
                em.flush()
                recorder.recordChange("rule.created", "rule", rule.id, mapOf("enabled" to (null to enabled), "mode" to (null to mode)), mapOf("trigger" to trigger, "action_key" to act.key, "scopes" to wanted.sorted()))
                rule
            }
        }
    }

    fun load(id: Long): Rule = em.createQuery("select r from Rule r where r.id = :id", Rule::class.java).setParameter("id", id).resultList.firstOrNull() ?: throw NotFound("규칙이 없다")

    /** 켜기/끄기·mode 바꾸기(`ai.manage`). 조건부 갱신 — 판이 다르면 409 `proposal_conflict`. */
    fun setRule(principal: Principal, ruleId: Long, enabled: Boolean? = null, mode: String? = null, version: Int? = null): Rule = audited(principal) {
        perm.require(principal, MANAGE_SCOPE)
        if (mode != null && mode !in RuleMode.ALL) throw InvalidArgs("mode 는 auto·approve", fields = mapOf("mode" to listOf("invalid")))
        val rule = load(ruleId)
        if (mode == RuleMode.AUTO && mode != rule.mode && !webSession(principal)) {
            throw recorder.refuse(SessionRequired("auto 로 바꾸기는 키트 웹 세션에서만 한다"), MANAGE_SCOPE, "session_required", "rule", rule.id ?: "")
        }
        val raising = (mode == RuleMode.AUTO && rule.mode != RuleMode.AUTO) || (enabled == true && !rule.enabled)
        if (raising) {
            within(principal.scopes, rule.scopeSet, rule)
            val owner = proposals.ruleMember(rule.owner)
            within(owner?.scopes ?: emptySet(), rule.scopeSet, rule)
        }
        val changes = linkedMapOf<String, Pair<Any?, Any?>>()
        if (enabled != null && enabled != rule.enabled) changes["enabled"] = rule.enabled to enabled
        if (mode != null && mode != rule.mode) changes["mode"] = rule.mode to mode
        if (changes.isEmpty()) return@audited rule
        tx.execute {
            val query = em.createQuery("update Rule r set r.enabled = :enabled, r.mode = :mode, r.version = r.version + 1, r.updatedAt = :at where r.id = :id and r.tenantId = :t and r.version = :v")
            query.setParameter("enabled", enabled ?: rule.enabled).setParameter("mode", mode ?: rule.mode).setParameter("at", KitClock.now())
                .setParameter("id", rule.id).setParameter("t", tenantId()).setParameter("v", version ?: rule.version)
            if (query.executeUpdate() == 0) throw ProposalConflict("규칙이 그새 바뀌었다")
            val current = checkNotNull(em.find(Rule::class.java, rule.id)) // [rule] 은 트랜잭션 밖에서 읽은 행 — 지금 세션의 행을 다시 읽는다
            em.refresh(current)
            recorder.recordChange("rule.toggled", "rule", current.id, changes)
            events.emit("ai.rule.toggled", current.id.toString())
            current
        }
    }

    /**
     * 문맥 테넌트의 켜진 규칙 중 트리거가 [event] 이고 조건이 맞는 것마다 [RuleRun] 을 쌓는다. 부른 쪽 트랜잭션 안에서 쓴다.
     * [dedupe] 가 같은 걸림은 규칙마다 한 번(주기 회차·대상 키).
     */
    fun fire(event: String, fields: Map<String, Any?>, dedupe: String? = null): List<RuleRun> {
        val depth = ChainDepth.current.get()
        val tooDeep = depth > settings().ruleMaxDepth
        val created = mutableListOf<RuleRun>()
        val rules = em.createQuery("select r from Rule r where r.trigger = :e and r.enabled = true order by r.id", Rule::class.java).setParameter("e", event).resultList
        for (rule in rules) {
            if (!matches(rule.condition, fields)) continue
            val key = dedupe ?: Ulid.next()
            val seen = em.createQuery("select count(r) from RuleRun r where r.rule.id = :rule and r.dedupeKey = :k", Long::class.javaObjectType).setParameter("rule", rule.id).setParameter("k", key).singleResult
            if (seen > 0) continue // 같은 회차·대상이 이미 쌓였다
            val run = RuleRun(rule = rule, event = event, dedupeKey = key, fields = fields, depth = depth, createdAt = KitClock.now())
            if (tooDeep) { // 규칙 연쇄 상한 — 실행하지 않고 걸림만 skipped 로 남긴다
                log.warn("규칙 {}: 연쇄 깊이 {} 가 상한을 넘어 실행하지 않는다", rule.id, depth)
                run.status = RunStatus.SKIPPED
                run.failure = "chain_too_deep"
                run.finishedAt = KitClock.now()
            }
            em.persist(run)
            em.flush()
            created += run
        }
        return created
    }

    private fun update(jpql: String, params: Map<String, Any?>): Int {
        val query = em.createQuery(jpql)
        params.forEach { (name, value) -> query.setParameter(name, value) }
        return query.executeUpdate()
    }

    private fun fresh(id: String): RuleRun = tx.execute { em.createQuery("select r from RuleRun r where r.id = :id", RuleRun::class.java).setParameter("id", id).singleResult.also { em.refresh(it) } } // 워커는 트랜잭션 밖에서 부른다

    /** 끝 상태를 쓴다 — 내가 잡은 회차(`attempts`)이고 임대가 살아 있을 때만(E2 #81). 임대가 끝났으면 쓰지 않는다. */
    private fun close(run: RuleRun, status: String, failure: String = "", aiRun: AiRun? = null, proposal: Proposal? = null): RuleRun = tx.execute { // 워커는 트랜잭션 밖에서 부른다 — 모든 마감 경로가 자기 트랜잭션을 연다(바깥이 있으면 합류)
        val now = KitClock.now()
        update(
            "update RuleRun r set r.status = :s, r.failure = :f, r.leaseUntil = null, r.finishedAt = :now" + (if (aiRun != null) ", r.aiRun = :ai" else "") + (if (proposal != null) ", r.proposal = :p" else "") +
                " where r.id = :id and r.tenantId = :t and r.status = :running and r.attempts = :a and r.leaseUntil >= :now",
            mutableMapOf<String, Any?>("s" to status, "f" to failure, "now" to now, "id" to run.id, "t" to tenantId(), "running" to RunStatus.RUNNING, "a" to run.attempts)
                .also { if (aiRun != null) it["ai"] = aiRun; if (proposal != null) it["p"] = proposal },
        )
        fresh(run.id)
    }

    private fun claim(id: String): RuleRun? {
        val now = KitClock.now()
        val until = now.plus(RULE_LEASE)
        var claimed = update(
            "update RuleRun r set r.status = :to, r.leaseUntil = :until, r.attempts = r.attempts + 1 where r.id = :id and r.tenantId = :t and r.status = :from",
            mapOf("to" to RunStatus.RUNNING, "until" to until, "id" to id, "t" to tenantId(), "from" to RunStatus.PENDING),
        )
        if (claimed == 0) {
            claimed = update(
                "update RuleRun r set r.leaseUntil = :until, r.attempts = r.attempts + 1 where r.id = :id and r.tenantId = :t and r.status = :s and r.leaseUntil < :now",
                mapOf("until" to until, "id" to id, "t" to tenantId(), "s" to RunStatus.RUNNING, "now" to now),
            )
        }
        return if (claimed == 0) null else fresh(id)
    }

    private fun executor(rule: Rule, origin: Principal): Principal =
        Principal(EXECUTOR_ISSUER, "rule:${rule.id}", PrincipalKind.AI, Via.AI, tenantId = origin.tenantId, membershipId = origin.membershipId, scopes = origin.scopes, display = "ai:rule:${rule.id}")

    private fun payloadOf(act: Action, fields: Map<String, Any?>, record: AiRun): Pair<Map<String, Any?>, String> {
        val output = record.output.orEmpty()
        val text = output["text"] as? String ?: ""
        val payload = LinkedHashMap(fields)
        (output["json"] as? Map<*, *>)?.forEach { (k, v) -> payload[k.toString()] = v }
        if (act.draftField != null && payload[act.draftField] !is String) payload[act.draftField] = text
        return payload to text
    }

    /** 걸림 하나를 처리한다. 다른 워커가 잡고 있으면 null. */
    fun process(runId: String): RuleRun? {
        val run = tx.execute { claim(runId) } ?: return null
        val rule = run.rule ?: return close(run, RunStatus.FAILED, "unknown_rule")
        if (run.attempts > MAX_ATTEMPTS) return close(run, RunStatus.FAILED, "attempts_exhausted")
        if (!rule.enabled) return close(run, RunStatus.SKIPPED, "rule_disabled")
        val origin = proposals.ruleOrigin(rule) ?: return close(run, RunStatus.FAILED, "origin_inactive")
        val act = try {
            actions.find(rule.actionKey)
        } catch (e: UnknownAction) {
            return close(run, RunStatus.FAILED, "unknown_action")
        }
        val record = try {
            AuditContexts.with(executor(rule, origin)) { service.run(executor(rule, origin), rule.purpose, run.fields, "rule:${rule.id}:${run.id}", rule.promptKey.ifEmpty { null }) }
        } catch (e: KitException) { // 프롬프트 변수 없음 등 — 다시 돌아도 같다
            return close(run, RunStatus.FAILED, e.code)
        } catch (e: KitConfigError) { // 제공자 바인딩(DEMO_MODE·fake 허용·계정) — 고칠 사람은 배포자
            log.error("설정 오류(worker ai.rules): {}", e.message, e)
            return close(run, RunStatus.FAILED, "misconfigured")
        }
        if (record.status != AiStatus.OK) return close(run, RunStatus.FAILED, "ai_${record.status.name.lowercase()}", aiRun = record)
        val (payload, text) = payloadOf(act, run.fields, record)
        val proposal = try {
            tx.execute {
                val made = proposals.proposeRule(rule, origin, payload, if (act.draftField != null) text else null, "규칙 「${rule.name}」", record)
                val closed = close(run, RunStatus.DONE, aiRun = record, proposal = made)
                if (closed.proposal?.id != made.id) throw Lost() // 임대가 끝나 다른 워커가 잡았다 — 이 제안은 되돌린다
                made
            }
        } catch (e: Lost) {
            return null
        } catch (e: KitException) {
            return close(run, RunStatus.FAILED, e.code, aiRun = record)
        }
        if (proposal.status == ProposalStatus.APPROVED) proposals.execute(proposal.id) // auto — 커밋 뒤 바로 실행
        return fresh(run.id)
    }

    /** 워커 몫(문맥 테넌트): 쌓인 걸림과 임대가 끝난 걸림을 처리한다. */
    fun processDue(limit: Int = 50): Map<String, Int> {
        val ids = em.createQuery("select r.id from RuleRun r where r.status = :p or (r.status = :run and r.leaseUntil < :now) order by r.createdAt, r.id", String::class.java)
            .setParameter("p", RunStatus.PENDING).setParameter("run", RunStatus.RUNNING).setParameter("now", KitClock.now()).setMaxResults(limit).resultList.toList()
        var done = 0
        for (id in ids) {
            try {
                if (process(id) != null) done++
            } catch (e: Exception) { // 하나가 터져도 나머지는 — 임대가 끝나면 다시 잡힌다
                log.error("규칙 걸림 {} 처리 실패", id, e)
            }
        }
        return mapOf("processed" to done)
    }

    /** `GET rules` 의 집계. */
    data class Stats(val runs7d: Long, val auto7d: Long, val pending: Long, val failed7d: Long)

    fun stats(rule: Rule): Stats {
        val since = KitClock.now().minus(WINDOW)
        fun count(jpql: String) = em.createQuery(jpql, Long::class.javaObjectType).setParameter("r", rule.id).setParameter("since", since).setParameter("t", tenantId()).singleResult
        val runs = count("select count(x) from RuleRun x where x.rule.id = :r and x.createdAt >= :since and x.tenantId = :t")
        val runFailed = count("select count(x) from RuleRun x where x.rule.id = :r and x.createdAt >= :since and x.tenantId = :t and x.status = '${RunStatus.FAILED}'")
        val auto = count("select count(p) from Proposal p where p.rule.id = :r and p.createdAt >= :since and p.tenantId = :t and p.decisionKind = '${DecisionKind.AUTO}'")
        val failed = count("select count(p) from Proposal p where p.rule.id = :r and p.createdAt >= :since and p.tenantId = :t and p.status = '${ProposalStatus.FAILED}'")
        val pending = em.createQuery("select count(p) from Proposal p where p.rule.id = :r and p.tenantId = :t and p.status = '${ProposalStatus.PENDING}'", Long::class.javaObjectType).setParameter("r", rule.id).setParameter("t", tenantId()).singleResult
        return Stats(runs, auto, pending, runFailed + failed)
    }
}
