package kr.co.sandcorp.kit.ai

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.audit.AuditContexts
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.Conflict
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.errors.NotPermitted
import kr.co.sandcorp.kit.core.scopes.Scopes
import kr.co.sandcorp.kit.core.tenancy.Membership
import kr.co.sandcorp.kit.core.tenancy.MembershipStatus
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.SESSION_ISSUER
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.Via
import kr.co.sandcorp.kit.perm.EffectiveScopes
import kr.co.sandcorp.kit.perm.Perm
import org.slf4j.LoggerFactory
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.time.Duration
import java.time.Instant

/** 제안을 보고 결정하는 스코프. 결정자는 이것과 동작 스코프가 둘 다 있어야 한다. */
const val DECIDE_SCOPE = "ai.approve"
const val DECIDE_ACTION = "ai.proposal.decide"
const val EXECUTOR_ISSUER = "kit:ai"

class ProposalConflict(message: String = "") : Conflict(message) {
    override val defaultCode: String get() = "proposal_conflict"
}

class SelfApproval(message: String = "") : NotPermitted(message) {
    override val defaultCode: String get() = "self_approval"
    override val security: Boolean get() = true
}

class SessionRequired(message: String = "") : NotPermitted(message) {
    override val defaultCode: String get() = "session_required"
    override val security: Boolean get() = true
}

/** 지금 실행 중인 규칙 동작이 쏘는 이벤트의 연쇄 깊이(규칙 밖이면 0). `Rules.fire` 가 읽는다. */
object ChainDepth {
    val current: ThreadLocal<Int> = ThreadLocal.withInitial { 0 }
}

/**
 * 승인 큐(spec/modules/ai.md 「승인 큐」) — 제안 → 사람 결정 → 실행.
 *
 * - 제안 입구에서 요청자가 그 동작을 그 대상에 할 수 있어야 한다(아니면 거부·제안 0).
 * - 결정은 웹 세션 주체만(`session_required`), 요청자·규칙 owner 와 같은 `user_id` 는 거부(`self_approval`).
 *   결정자도 그때 그 동작을 할 수 있어야 하고 스코프 `ai.approve` 가 있어야 한다.
 * - 상태는 조건부 갱신만 — 영향 0 이면 409 `proposal_conflict`(동시 승인·승인/반려 경합).
 * - 실행 직전 다시 검사(모든 시도): 근원(요청자: 요청 당시 상한 ∩ 지금 역할, 규칙: 규칙 스코프 ∩ owner 지금 역할)·승인자의 지금 권한
 *   (auto 는 「자동 자격 재확인」)·대상 존재. 대상 판 비교만 첫 시도에 한한다. 재시도는 같은 `execution_key` 로 부른다.
 */
class Proposals(
    private val em: EntityManager,
    transactions: PlatformTransactionManager,
    private val perm: Perm,
    private val recorder: AuditRecorder,
    private val effective: EffectiveScopes,
    val actions: ActionRegistry,
    private val targets: TargetStore,
    private val settings: () -> AiSettings,
    private val events: AiEvents = AiEvents { _, _ -> },
) {
    private val tx = TransactionTemplate(transactions)
    private val log = LoggerFactory.getLogger(Proposals::class.java)

    private fun ttl(): Duration = Duration.ofHours(settings().proposalTtlHours)

    private fun lease(): Duration = Duration.ofSeconds(settings().executeLeaseSeconds)

    private fun tenantId(): String = TenantRuntime.current().id

    /** 요청 문맥이 없으면(작업·시험) 부른 주체로 감사 문맥을 연다. */
    private fun <T> audited(principal: Principal, block: () -> T): T = if (AuditContexts.current() != null) block() else AuditContexts.with(principal, block = block)

    private fun changed(proposal: Proposal, action: String, before: String, after: String, more: Map<String, Any?> = emptyMap()) {
        recorder.recordChange(action, "proposal", proposal.id, mapOf("status" to (before to after)), mapOf("action_key" to proposal.actionKey) + more)
    }

    private fun emit(name: String, proposal: Proposal) = events.emit(name, proposal.id)

    private fun viaOf(principal: Principal): String = when (principal.via) {
        Via.WEB -> "web"
        Via.MCP -> "mcp"
        else -> "api"
    }

    private fun find(key: String): Action = try {
        actions.find(key)
    } catch (e: UnknownAction) {
        throw InvalidArgs("모르는 동작", fields = mapOf("action" to listOf("unknown")))
    }

    // --- 제안 ---

    private fun nulPath(value: Any?, path: String = "payload"): String? = when (value) {
        is String -> if ('\u0000' in value) path else null
        is Map<*, *> -> value.entries.firstNotNullOfOrNull { (k, v) ->
            if (k is String && '\u0000' in k) "$path.${k.replace("\u0000", "")}" else nulPath(v, "$path.$k")
        }
        is List<*> -> value.withIndex().firstNotNullOfOrNull { (i, v) -> nulPath(v, "$path.$i") }
        else -> null
    }

    /**
     * 제안 저장소(`payload`·`draft_text`·`reason`·`decision_note`)에 쓰기 전 NUL 을 거부한다 — 승인 뒤 그대로 실행되는 인자라 다른 글자로 바꿔 두지 않는다.
     * **권한 검사 뒤**에 부른다 — 권한 없는 요청이 `invalid_args` 로 가려져 거부 보안 기록을 잃지 않게.
     */
    private fun requireStorable(payload: Map<String, Any?>? = null, draftText: String? = null, reason: String = "", note: String = "") {
        var found = payload?.let { nulPath(it) }
        for ((name, text) in listOf("draft_text" to draftText, "reason" to reason, "note" to note)) {
            if (found == null && text != null && '\u0000' in text) found = name
        }
        if (found != null) throw InvalidArgs("제안에 담을 수 없는 문자(NUL)가 있다", fields = mapOf(found to listOf("nul")))
    }

    private fun draftOf(act: Action, payload: Map<String, Any?>, given: String?): String = given ?: act.draftField?.let { payload[it] as? String } ?: ""

    private fun build(act: Action, target: Any?, payload: Map<String, Any?>, draft: String, reason: String, aiRun: AiRun?, at: Instant): Proposal {
        val proposal = Proposal(
            actionKey = act.key,
            targetType = target?.let(targets::typeOf).orEmpty(),
            targetId = target?.let(targets::idOf).orEmpty(),
            targetVersion = targets.versionOf(target),
            payload = payload,
            draftText = draft,
            reason = reason.lines().take(3).joinToString("\n"),
            aiRun = aiRun,
            expiresAt = at.plus(ttl()),
            createdAt = at,
        )
        proposal.executionKey = proposal.id
        proposal.executorPrincipal = "ai:proposal:${proposal.id}"
        return proposal
    }

    /** 사람(또는 그 위임 토큰)이 요청한 제안. 언제나 `pending`(사람 승인 없이 실행하지 않는다). */
    fun propose(principal: Principal, actionKey: String, payload: Map<String, Any?>, origin: String = Origin.MANUAL, draftText: String? = null, reason: String = "", aiRun: AiRun? = null): Proposal {
        require(origin == Origin.MANUAL || origin == Origin.MCP) { "propose: origin $origin 은 규칙 경로(proposeRule)의 몫이다" }
        val act = find(actionKey)
        val target = act.targetOf(payload)
        if (principal.userId == null) { // 사람 요청자만 — 클라이언트 단독 토큰은 근원이 될 수 없다
            throw recorder.refuse(SessionRequired("사람 사용자만 제안할 수 있다"), act.scope, "requester", target?.let(targets::typeOf).orEmpty(), target?.let(targets::idOf).orEmpty())
        }
        return audited(principal) {
            perm.require(principal, act.scope, target, target?.let(targets::typeOf).orEmpty(), target?.let(targets::idOf).orEmpty())
            requireStorable(payload, draftText, reason)
            tx.execute {
                val proposal = build(act, target, payload, draftOf(act, payload, draftText), reason, aiRun, KitClock.now())
                proposal.origin = origin
                proposal.requestedByUser = principal.userId.orEmpty()
                proposal.requestedVia = viaOf(principal)
                proposal.requestedScopes = principal.scopes.sorted()
                em.persist(proposal)
                em.flush()
                changed(proposal, "proposal.created", "", ProposalStatus.PENDING, mapOf("origin" to origin))
                emit("ai.proposal.created", proposal)
                proposal
            }
        }
    }

    /** 자동 실행 자격 — 규칙이 켜져 있고 mode=auto 이고 동작이 사람 승인 강제가 아니다. */
    fun autoEligible(rule: Rule, act: Action): Boolean = rule.enabled && rule.mode == RuleMode.AUTO && act.approval != "human"

    fun autoBy(proposal: Proposal): String = "auto(rule=${proposal.rule?.id})"

    /**
     * 규칙이 만든 제안. [origin] 은 규칙 owner 의 실효 주체(규칙 스코프 ∩ owner 역할). auto 자격이면 approved·decision_kind=auto 로 만든다 —
     * 실행은 부른 쪽이 [execute] 로(커밋 뒤).
     */
    fun proposeRule(rule: Rule, origin: Principal, payload: Map<String, Any?>, draftText: String? = null, reason: String = "", aiRun: AiRun? = null): Proposal {
        val act = find(rule.actionKey)
        val target = act.targetOf(payload)
        return audited(origin) {
            perm.require(origin, act.scope, target, target?.let(targets::typeOf).orEmpty(), target?.let(targets::idOf).orEmpty())
            requireStorable(payload, draftText, reason)
            val auto = autoEligible(rule, act)
            tx.execute {
                val at = KitClock.now()
                val proposal = build(act, target, payload, draftOf(act, payload, draftText), reason, aiRun, at)
                proposal.rule = rule
                proposal.origin = Origin.RULE
                proposal.requestedScopes = origin.scopes.sorted()
                proposal.ruleOwnerUser = rule.owner
                if (auto) {
                    proposal.status = ProposalStatus.APPROVED
                    proposal.decisionKind = DecisionKind.AUTO
                    proposal.decidedAt = at
                }
                em.persist(proposal)
                em.flush()
                changed(proposal, "proposal.created", "", ProposalStatus.PENDING, mapOf("origin" to Origin.RULE))
                emit("ai.proposal.created", proposal)
                if (auto) {
                    changed(proposal, "proposal.approved", ProposalStatus.PENDING, ProposalStatus.APPROVED, mapOf("decided_by" to autoBy(proposal)))
                    emit("ai.proposal.decided", proposal)
                }
                proposal
            }
        }
    }

    // --- 결정 ---

    fun load(id: String): Proposal =
        em.createQuery("select p from Proposal p where p.id = :id", Proposal::class.java).setParameter("id", id).resultList.firstOrNull() ?: throw NotFound("제안이 없다")

    /** 조건부 갱신이 바꾼 행을 다시 읽는다. */
    private fun fresh(id: String): Proposal = tx.execute { load(id).also { em.refresh(it) } } // 워커·HTTP 는 트랜잭션 밖에서 부른다

    private fun targetOf(proposal: Proposal): Pair<Any?, Boolean> {
        if (proposal.targetType.isEmpty()) return null to false
        val row = targets.fetch(proposal.targetType, proposal.targetId)
        return row to (row == null)
    }

    /** 결정 자격 — 웹 세션, 스코프, 자기 결정 아님. 거부는 보안 기록. */
    private fun decider(principal: Principal, proposal: Proposal) {
        if (principal.iss != SESSION_ISSUER || principal.via != Via.WEB || principal.userId == null) {
            throw recorder.refuse(SessionRequired("결정은 키트 웹 세션에서만 한다"), DECIDE_ACTION, "session_required", "proposal", proposal.id)
        }
        perm.require(principal, DECIDE_SCOPE, null, "proposal", proposal.id)
        val own = setOf(proposal.requestedByUser, proposal.ruleOwnerUser) - ""
        if (principal.userId in own) throw recorder.refuse(SelfApproval("자기 요청은 결정할 수 없다"), DECIDE_ACTION, "self_approval", "proposal", proposal.id)
    }

    /** 승인(초안을 고칠 수 있다) 뒤 바로 실행한다. 돌려주는 제안은 실행 뒤 상태. */
    fun approve(principal: Principal, proposalId: String, draftText: String? = null, version: Int? = null, note: String = ""): Proposal {
        val proposal = load(proposalId)
        val act = find(proposal.actionKey)
        audited(principal) {
            decider(principal, proposal)
            val target = targetOf(proposal).first
            perm.require(principal, act.scope, target, proposal.targetType, proposal.targetId)
            requireStorable(draftText = draftText, note = note)
            val at = KitClock.now()
            val edits = draftText != null && draftText != proposal.draftText
            if (edits && act.draftField == null) throw InvalidArgs("이 동작은 초안을 고칠 수 없다", fields = mapOf("draft_text" to listOf("read_only")))
            tx.execute {
                val won = update(
                    "update Proposal p set p.status = :to, p.version = p.version + 1, p.decidedByUser = :by, p.decidedAt = :at, p.decisionNote = :note, p.decisionKind = :kind" +
                        (if (edits) ", p.draftText = :draft, p.payload = :payload, p.edited = true" else "") +
                        " where p.id = :id and p.tenantId = :t and p.status = :from and p.version = :v and p.expiresAt > :at",
                    mutableMapOf<String, Any?>("to" to ProposalStatus.APPROVED, "by" to principal.userId, "at" to at, "note" to note, "kind" to DecisionKind.HUMAN, "id" to proposal.id, "t" to tenantId(), "from" to ProposalStatus.PENDING, "v" to (version ?: proposal.version))
                        .also { if (edits) { it["draft"] = draftText; it["payload"] = proposal.payload + (act.draftField!! to draftText) } },
                )
                if (won == 0) throw ProposalConflict("이미 결정됐거나 바뀌었거나 만료된 제안이다")
                val after = fresh(proposal.id)
                changed(after, "proposal.approved", ProposalStatus.PENDING, ProposalStatus.APPROVED, mapOf("edited" to after.edited))
                emit("ai.proposal.decided", after)
            }
        }
        return execute(proposal.id)
    }

    fun reject(principal: Principal, proposalId: String, note: String, version: Int? = null): Proposal {
        val proposal = load(proposalId)
        return audited(principal) {
            decider(principal, proposal)
            requireStorable(note = note)
            tx.execute {
                val at = KitClock.now()
                val won = update(
                    "update Proposal p set p.status = :to, p.version = p.version + 1, p.decidedByUser = :by, p.decidedAt = :at, p.decisionNote = :note, p.decisionKind = :kind " +
                        "where p.id = :id and p.tenantId = :t and p.status = :from and p.version = :v and p.expiresAt > :at",
                    mapOf("to" to ProposalStatus.REJECTED, "by" to principal.userId, "at" to at, "note" to note, "kind" to DecisionKind.HUMAN, "id" to proposal.id, "t" to tenantId(), "from" to ProposalStatus.PENDING, "v" to (version ?: proposal.version)),
                )
                if (won == 0) throw ProposalConflict("이미 결정됐거나 바뀌었거나 만료된 제안이다")
                val after = fresh(proposal.id)
                changed(after, "proposal.rejected", ProposalStatus.PENDING, ProposalStatus.REJECTED)
                emit("ai.proposal.decided", after)
                after
            }
        }
    }

    private fun update(jpql: String, params: Map<String, Any?>): Int {
        val query = em.createQuery(jpql)
        params.forEach { (name, value) -> query.setParameter(name, value) }
        return query.executeUpdate()
    }

    // --- 실행 ---

    /** 지금 이 테넌트의 활성 멤버 주체(역할 스코프, [cap] 이 있으면 그것과 교집합). */
    fun member(userId: String, cap: Collection<String>? = null): Principal? {
        val membership = em.createQuery("select m from Membership m where m.tenantId = :t and m.userId = :u and m.status = :s", Membership::class.java)
            .setParameter("t", tenantId()).setParameter("u", userId).setParameter("s", MembershipStatus.ACTIVE).resultList.firstOrNull() ?: return null
        val held = effective.ofMembership(checkNotNull(membership.id))
        val scopes = if (cap == null) held else Scopes.intersect(Scopes.normalize(cap), held)
        return Principal(SESSION_ISSUER, userId, PrincipalKind.USER, Via.WEB, userId = userId, tenantId = tenantId(), membershipId = membership.id, scopes = scopes, display = userId)
    }

    /** 규칙 owner 의 실효 주체(비활성·멤버십 정지면 null). */
    fun ruleOrigin(rule: Rule): Principal? = member(rule.owner, rule.scopeSet)

    /** 규칙 owner 의 지금 역할 그대로(상한 없음) — 규칙 바꾸기 검사용. */
    fun ruleMember(userId: String): Principal? = member(userId)

    /** 권한의 근원 — mcp·manual 은 요청자(요청 당시 상한 ∩ 지금 역할), rule 은 규칙 owner. */
    private fun originOf(proposal: Proposal): Principal? = when (proposal.origin) {
        Origin.MANUAL, Origin.MCP -> member(proposal.requestedByUser, proposal.requestedScopeSet)
        Origin.RULE -> proposal.rule?.let(::ruleOrigin)
        else -> null
    }

    private fun finish(proposal: Proposal, status: String, failure: String = "", result: Map<String, Any?>? = null): Proposal = tx.execute {
        // 주인 조건(E2 #81) — 집을 때의 attempts AND 임대 마감. 늦은 실행자는 새 주인을 덮지 않는다.
        val now = KitClock.now()
        val done = update(
            "update Proposal p set p.status = :to, p.version = p.version + 1, p.leaseUntil = null, p.executedAt = :now, p.failure = :failure, p.result = :result " +
                "where p.id = :id and p.tenantId = :t and p.status = :from and p.attempts = :a and p.leaseUntil >= :now",
            mapOf("to" to status, "now" to now, "failure" to failure, "result" to result, "id" to proposal.id, "t" to tenantId(), "from" to ProposalStatus.EXECUTING, "a" to proposal.attempts),
        )
        val after = fresh(proposal.id)
        if (done > 0) {
            changed(after, "proposal.$status", ProposalStatus.EXECUTING, status, if (failure.isNotEmpty()) mapOf("failure" to failure) else emptyMap())
            emit("ai.proposal.executed", after)
        }
        after
    }

    private fun fail(proposal: Proposal, failure: String, scope: String = "", target: Any? = null): Proposal {
        if (scope.isNotEmpty()) { // 권한 거부는 보안 기록
            recorder.recordSecurity(scope, failure, target?.let(targets::typeOf).orEmpty(), target?.let(targets::idOf).orEmpty(), mapOf("proposal" to proposal.id))
        }
        return finish(proposal, ProposalStatus.FAILED, failure)
    }

    /** approved → executing, 또는 임대가 끝난 executing 을 다시 잡는다. 못 잡으면 null. */
    private fun claim(id: String): Proposal? = tx.execute {
        val now = KitClock.now()
        val until = now.plus(lease())
        var claimed = update(
            "update Proposal p set p.status = :to, p.version = p.version + 1, p.leaseUntil = :until, p.attempts = p.attempts + 1 where p.id = :id and p.tenantId = :t and p.status = :from and p.expiresAt > :now",
            mapOf("to" to ProposalStatus.EXECUTING, "until" to until, "id" to id, "t" to tenantId(), "from" to ProposalStatus.APPROVED, "now" to now),
        )
        if (claimed == 0) {
            claimed = update(
                "update Proposal p set p.leaseUntil = :until, p.attempts = p.attempts + 1 where p.id = :id and p.tenantId = :t and p.status = :s and p.leaseUntil < :now",
                mapOf("until" to until, "id" to id, "t" to tenantId(), "s" to ProposalStatus.EXECUTING, "now" to now),
            )
        }
        if (claimed == 0) null else fresh(id)
    }

    /** 승인된 제안을 실행한다(이미 다른 쪽이 잡았거나 끝났으면 그 상태 그대로 돌려준다). */
    fun execute(proposalId: String): Proposal {
        val proposal = claim(proposalId) ?: return fresh(proposalId)
        val act = try {
            actions.find(proposal.actionKey)
        } catch (e: UnknownAction) {
            return fail(proposal, "unknown_action")
        }
        val (target, gone) = targetOf(proposal)
        val origin = originOf(proposal) ?: return fail(proposal, "origin_inactive")
        // 실행 직전 검사 — 모든 시도(재시도 포함). 권한은 시도마다 지금 것으로 다시 본다.
        val rule = proposal.rule
        if (proposal.decisionKind == DecisionKind.AUTO && (rule == null || !autoEligible(rule, act))) return fail(proposal, "auto_revoked") // 규칙이 다시 걸리면 새로 제안
        if (perm.check(origin, act.scope, target) !is kr.co.sandcorp.kit.perm.Decision.Allowed) return fail(proposal, "forbidden", act.scope, target)
        if (proposal.decisionKind == DecisionKind.HUMAN) {
            val approver = member(proposal.decidedByUser)
            if (approver == null || perm.check(approver, act.scope, target) !is kr.co.sandcorp.kit.perm.Decision.Allowed) return fail(proposal, "approver_revoked", act.scope, target)
        }
        // 판 비교는 첫 시도만 — 재시도 때의 다른 판은 첫 시도 자신의 효과일 수 있다.
        if (gone || (proposal.attempts == 1 && tx.execute { targets.versionOf(target) } != proposal.targetVersion)) return fail(proposal, "target_changed")
        val executor = Principal(EXECUTOR_ISSUER, "proposal:${proposal.id}", PrincipalKind.AI, Via.AI, tenantId = proposal.tenantId, membershipId = origin.membershipId, scopes = origin.scopes, display = proposal.executorPrincipal)
        val meta = mapOf(
            "proposal" to proposal.id,
            "approved_by" to if (proposal.decisionKind == DecisionKind.AUTO) autoBy(proposal) else proposal.decidedByUser,
            "rule" to rule?.id,
            "requested_by" to proposal.requestedByUser,
            "ai_draft" to (proposal.aiRun != null),
        )
        var depth = 0
        if (proposal.origin == Origin.RULE) {
            val parent = em.createQuery("select r.depth from RuleRun r where r.proposal.id = :p", Int::class.javaObjectType).setParameter("p", proposal.id).resultList.firstOrNull()
            depth = (parent ?: 0) + 1
        }
        val before = ChainDepth.current.get()
        ChainDepth.current.set(depth)
        try {
            return run(proposal, act, executor, meta)
        } finally {
            ChainDepth.current.set(before)
        }
    }

    private fun run(proposal: Proposal, act: Action, executor: Principal, meta: Map<String, Any?>): Proposal {
        val result = AuditContexts.with(executor, meta = meta) {
            try {
                Executed(tx.execute { act.execute(ActionContext(executor, proposal.executionKey, proposal), proposal.payload) })
            } catch (e: KitException) {
                return@with Executed(null, e.code)
            } catch (e: Exception) {
                log.error("제안 {} 실행 실패", proposal.id, e)
                return@with Executed(null, "internal_error")
            }
        }
        if (result.failure != null) return fail(proposal, result.failure)
        val value = result.value
        @Suppress("UNCHECKED_CAST")
        return finish(proposal, ProposalStatus.EXECUTED, result = if (value == null) null else value as? Map<String, Any?> ?: mapOf("value" to value))
    }

    private class Executed(val value: Any?, val failure: String? = null)

    /** 워커 몫(문맥 테넌트): 만료 표시, 남은 approved 실행, 임대가 끝난 executing 재실행. */
    fun sweep(): Map<String, Int> {
        val now = KitClock.now()
        val expired = tx.execute {
            update(
                "update Proposal p set p.status = :to, p.version = p.version + 1 where p.tenantId = :t and p.status in :s and p.expiresAt <= :now",
                mapOf("to" to ProposalStatus.EXPIRED, "t" to tenantId(), "s" to listOf(ProposalStatus.PENDING, ProposalStatus.APPROVED), "now" to now),
            )
        }
        val due = em.createQuery("select p.id from Proposal p where p.status = :a or (p.status = :e and p.leaseUntil < :now)", String::class.java)
            .setParameter("a", ProposalStatus.APPROVED).setParameter("e", ProposalStatus.EXECUTING).setParameter("now", now).setMaxResults(100).resultList.toList()
        var ran = 0
        for (id in due) {
            if (execute(id).status in setOf(ProposalStatus.EXECUTED, ProposalStatus.FAILED)) ran++
        }
        return mapOf("expired" to expired, "executed" to ran)
    }
}

/** MCP 사람 승인 도구 — 검사를 지난 인자로 제안(origin=mcp)을 만들고 제안 id 를 돌려준다. */
class McpProposals(private val proposals: Proposals) : kr.co.sandcorp.kit.mcp.ProposalQueue {
    override fun propose(principal: Principal, action: String, payload: Map<String, Any?>): Any = proposals.propose(principal, action, payload, origin = Origin.MCP).id
}
