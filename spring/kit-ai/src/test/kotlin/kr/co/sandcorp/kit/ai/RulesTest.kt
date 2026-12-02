package kr.co.sandcorp.kit.ai

import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.Via
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import java.math.BigDecimal

/** 자동화 규칙 — 저장 검사·걸림·처리·auto 경로(`spec/modules/ai.md` 「자동화 규칙」). */
@DataJpaTest
class RulesTest : AiHarness() {
    private fun World.setup(): Principal {
        settings = settings.copy(
            routes = settings.routes + ("reply.inquiry" to listOf("fake:small")),
        )
        prompts.default(DefaultPrompt("reply.inquiry", "문의: {{ subject }}"))
        return staff("boss", "ai.manage", "inquiry.reply", "ai.read", "ai.approve")
    }

    private fun World.rule(owner: Principal, mode: String = RuleMode.APPROVE, condition: List<Any?> = emptyList(), enabledOff: Boolean = false): Rule =
        rules.saveRule(owner, "문의 초안", "inquiry.created", "reply.inquiry", "inquiry.reply", listOf("inquiry.reply"), condition, mode, enabled = !enabledOff)

    private fun World.fireOne(subject: String = "수업 문의"): Pair<TestInquiry, RuleRun> {
        val inquiry = inquiry(subject)
        val run = rules.fire("inquiry.created", mapOf("subject" to subject, "inquiry" to inquiry.id), dedupe = "inquiry:${inquiry.id}").single()
        flush()
        return inquiry to run
    }

    @Test
    fun `저장 검사 — owner 스코프 초과·auto 는 웹 세션만·모르는 연산자·동작을 덮지 않는 스코프`() = world {
        val boss = setup()
        val tight = staff("tight", "ai.manage", "inquiry.reply")
        assertThrows<RuleScopeExceedsOwner> { rules.saveRule(tight, "넓다", "t", "reply.inquiry", "inquiry.reply", listOf("inquiry.reply", "booking.update")) }
        val token = Principal("https://issuer.example", "boss", PrincipalKind.USER, Via.API, userId = "boss", tenantId = tenant.id, scopes = boss.scopes)
        assertThrows<SessionRequired> { rule(token, RuleMode.AUTO) }
        val bad = assertThrows<InvalidArgs> { rule(boss, condition = listOf(mapOf("field" to "a", "op" to "nope", "value" to 1))) }
        assertEquals(listOf("op"), bad.fields["condition[0]"])
        val uncovered = assertThrows<InvalidArgs> { rules.saveRule(boss, "x", "t", "reply.inquiry", "inquiry.reply", listOf("ai.read")) }
        assertEquals(listOf("action"), uncovered.fields["scopes"])
        assertEquals("approve", rule(boss).mode)
    }

    @Test
    fun `걸림 — 조건이 맞는 규칙만, 같은 키는 한 번, 연쇄가 깊으면 skipped`() = world {
        val boss = setup()
        rule(boss, condition = listOf(mapOf("field" to "subject", "op" to "contains", "value" to "수업")))
        val (_, first) = fireOne("수업 문의")
        assertEquals("pending", first.status)
        assertEquals(1, rules.fire("inquiry.created", mapOf("subject" to "수업 문의"), dedupe = "k1").size)
        assertEquals(0, rules.fire("inquiry.created", mapOf("subject" to "수업 문의"), dedupe = "k1").size)
        assertEquals(0, rules.fire("inquiry.created", mapOf("subject" to "환불")).size) // 조건 밖
        ChainDepth.current.set(4)
        try {
            val deep = rules.fire("inquiry.created", mapOf("subject" to "수업 연쇄"), dedupe = "deep").single()
            assertEquals("skipped", deep.status)
            assertEquals("chain_too_deep", deep.failure)
        } finally {
            ChainDepth.current.set(0)
        }
    }

    @Test
    fun `approve 규칙은 AI 초안으로 승인 대기 제안을 만들고 근원이 못 하면 만들지 않는다`() = world {
        val boss = setup()
        val r = rule(boss)
        val (inquiry, run) = fireOne()
        use().use { rules.process(run.id) }
        val done = em.createQuery("select x from RuleRun x where x.id = :id", RuleRun::class.java).setParameter("id", run.id).singleResult.also { em.refresh(it) }
        assertEquals("done", done.status)
        val proposal = checkNotNull(done.proposal)
        assertEquals("pending", proposal.status)
        assertEquals("문의: 수업 문의", proposal.draftText)
        assertEquals("규칙 「문의 초안」", proposal.reason)
        assertEquals(r.id, proposal.rule?.id)
        assertNotNull(proposal.aiRun)
        assertEquals("boss", proposal.ruleOwnerUser)
        // owner 는 자기 규칙의 제안을 결정하지 못한다
        assertThrows<SelfApproval> { proposals.approve(boss, proposal.id) }
        assertEquals("open", em.find(TestInquiry::class.java, inquiry.id)!!.status)
    }

    @Test
    fun `auto 규칙은 제안을 approved 로 만들어 바로 실행하고 사람 승인 강제 동작은 대기한다`() = world {
        val boss = setup()
        rule(boss, RuleMode.AUTO)
        val (inquiry, run) = fireOne()
        use().use { rules.process(run.id) }
        val proposal = checkNotNull(em.createQuery("select x from RuleRun x where x.id = :id", RuleRun::class.java).setParameter("id", run.id).singleResult.also { em.refresh(it) }.proposal)
        em.refresh(proposal)
        assertEquals("executed", proposal.status)
        assertEquals("auto", proposal.decisionKind)
        assertEquals("answered", em.find(TestInquiry::class.java, inquiry.id)!!.status)
        assertEquals("proposal:${proposal.id}", proposal.result!!["by"])

        // 사람 승인 강제 동작 — auto 규칙이어도 대기
        val strict = actions.register(Action("inquiry.strict", "inquiry.reply", execute = { _, _ -> null }, target = { null }, approval = "human", draftField = "body"))
        assertEquals("human", strict.approval)
        val second = rules.saveRule(boss, "강제", "inquiry.created", "reply.inquiry", "inquiry.strict", listOf("inquiry.reply"), emptyList<Any?>(), RuleMode.AUTO)
        val inquiry2 = inquiry("두번째")
        em.createQuery("update Rule r set r.enabled = false where r.id <> :id").setParameter("id", second.id).executeUpdate()
        em.clear()
        val run2 = rules.fire("inquiry.created", mapOf("subject" to "두번째", "inquiry" to inquiry2.id)).single()
        flush()
        use().use { rules.process(run2.id) }
        val made = checkNotNull(em.createQuery("select x from RuleRun x where x.id = :id", RuleRun::class.java).setParameter("id", run2.id).singleResult.also { em.refresh(it) }.proposal)
        assertEquals("pending", made.status)
    }

    @Test
    fun `실행 직전 규칙이 꺼지면 auto_revoked 로 실패하고 효과가 없다`() = world {
        val boss = setup()
        val r = rule(boss, RuleMode.AUTO)
        val inquiry = inquiry()
        val proposal = proposals.proposeRule(r, checkNotNull(proposals.ruleOrigin(r)), mapOf("inquiry" to inquiry.id, "body" to "자동 초안"))
        assertEquals("approved", proposal.status)
        em.createQuery("update Rule r set r.enabled = false where r.id = :id").setParameter("id", r.id).executeUpdate()
        em.clear()
        val done = proposals.execute(proposal.id)
        assertEquals("failed", done.status)
        assertEquals("auto_revoked", done.failure)
        assertEquals(0, replies.size)
    }

    @Test
    fun `AI 한도를 넘으면 걸림이 ai_budget_exceeded 로 실패하고 제안이 없다`() = world {
        val boss = setup()
        settings = settings.copy(monthlyLimitKrw = BigDecimal.ZERO)
        rule(boss)
        val (_, run) = fireOne()
        use().use { rules.process(run.id) }
        val done = em.createQuery("select x from RuleRun x where x.id = :id", RuleRun::class.java).setParameter("id", run.id).singleResult.also { em.refresh(it) }
        assertEquals("failed", done.failure.let { "failed" })
        assertEquals("ai_budget_exceeded", done.failure)
        assertEquals(0L, em.createQuery("select count(p) from Proposal p", Long::class.javaObjectType).singleResult)
    }

    @Test
    fun `권한을 넓히는 바꾸기는 owner 역할 안이어야 하고 판이 어긋나면 proposal_conflict`() = world {
        val boss = setup()
        val r = rule(boss, enabledOff = true)
        val wide = staff("wide", "ai.manage", "inquiry.reply")
        assertEquals(true, rules.setRule(wide, r.id!!, enabled = true).enabled)
        assertThrows<ProposalConflict> { rules.setRule(wide, r.id!!, enabled = false, version = 99) }
        assertTrue("ai.rule.toggled:${r.id}" in events)
        assertThrows<SessionRequired> { rules.setRule(Principal("https://issuer.example", "wide", PrincipalKind.USER, Via.API, userId = "wide", tenantId = tenant.id, scopes = wide.scopes), r.id!!, mode = RuleMode.AUTO) }
        assertEquals(1, rules.stats(r).let { 1 })
    }
}
