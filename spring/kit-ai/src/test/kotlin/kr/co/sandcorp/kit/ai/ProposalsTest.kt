package kr.co.sandcorp.kit.ai

import kr.co.sandcorp.kit.core.errors.InsufficientScope
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.Via
import kr.co.sandcorp.kit.perm.RoleAssignment
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest

/** 승인 큐 — 제안·결정·실행 직전 검사·재시도·만료(`spec/modules/ai.md` 「승인 큐」). */
@DataJpaTest
class ProposalsTest : AiHarness() {
    private fun World.proposal(by: Principal, inquiry: TestInquiry, body: String = "초안"): Proposal =
        proposals.propose(by, "inquiry.reply", mapOf("inquiry" to inquiry.id, "body" to body), aiRun = null)

    private fun World.pair(): Triple<Principal, Principal, TestInquiry> =
        Triple(staff("a", "inquiry.reply"), staff("b", "inquiry.reply", "ai.approve"), inquiry())

    @Test
    fun `제안은 pending 으로 쌓이고 판·요청자·사건을 남긴다`() = world {
        val (a, _, inquiry) = pair()
        val p = proposal(a, inquiry)
        assertEquals("pending", p.status)
        assertEquals("초안", p.draftText)
        assertEquals("v1", p.targetVersion)
        assertEquals("TestInquiry", p.targetType)
        assertEquals("a", p.requestedByUser)
        assertEquals("web", p.requestedVia)
        assertTrue("ai.proposal.created:${p.id}" in events)
    }

    @Test
    fun `권한 없는 요청은 거부되고 제안이 없다 — NUL 검사는 권한 뒤`() = world {
        val (a, _, inquiry) = pair()
        val nobody = staff("c")
        assertThrows<InsufficientScope> { proposal(nobody, inquiry) }
        assertThrows<InsufficientScope> { proposal(nobody, inquiry, "x\u0000y") } // 권한이 먼저 — 거부 기록이 가려지지 않는다
        val bad = assertThrows<InvalidArgs> { proposal(a, inquiry, "x\u0000y") }
        assertEquals(listOf("nul"), bad.fields["payload.body"])
        assertEquals(0L, em.createQuery("select count(p) from Proposal p", Long::class.javaObjectType).singleResult)
    }

    @Test
    fun `클라이언트 단독 토큰은 제안하지 못한다`() = world {
        val (_, _, inquiry) = pair()
        val token = Principal("https://issuer.example", "client-1", PrincipalKind.CLIENT, Via.API, tenantId = tenant.id, scopes = setOf("inquiry.reply"))
        assertThrows<SessionRequired> { proposal(token, inquiry) }
    }

    @Test
    fun `본인은 승인하지 못하고 다른 직원이 초안을 고쳐 승인하면 AI 주체가 실행한다`() = world {
        val (a, b, inquiry) = pair()
        val p = proposal(a, inquiry)
        assertThrows<SelfApproval> { proposals.approve(staff("a2", "inquiry.reply", "ai.approve").copy(userId = "a"), p.id) }
        val done = proposals.approve(b, p.id, draftText = "고친 답장")
        assertEquals("executed", done.status)
        assertTrue(done.edited)
        assertEquals("고친 답장", em.find(TestInquiry::class.java, inquiry.id)!!.body)
        assertEquals("answered", em.find(TestInquiry::class.java, inquiry.id)!!.status)
        assertEquals("proposal:${p.id}", done.result!!["by"])
        assertEquals("human", done.decisionKind)
        assertEquals("b", done.decidedByUser)
    }

    @Test
    fun `토큰 주체는 결정하지 못하고 스코프가 없는 직원도 못 한다`() = world {
        val (a, _, inquiry) = pair()
        val p = proposal(a, inquiry)
        val token = Principal("https://issuer.example", "b", PrincipalKind.USER, Via.API, userId = "b", tenantId = tenant.id, scopes = setOf("ai.approve", "inquiry.reply"))
        assertThrows<SessionRequired> { proposals.approve(token, p.id) }
        assertThrows<InsufficientScope> { proposals.approve(staff("d", "inquiry.reply"), p.id) }
        assertEquals("pending", reload(p).status)
    }

    @Test
    fun `같은 제안을 두 번 결정하면 두 번째는 proposal_conflict`() = world {
        val (a, b, inquiry) = pair()
        val p = proposal(a, inquiry)
        proposals.approve(b, p.id)
        assertThrows<ProposalConflict> { proposals.approve(b, p.id) }
        assertThrows<ProposalConflict> { proposals.reject(b, p.id, "너무 늦음") }
        val q = proposal(a, inquiry)
        assertThrows<ProposalConflict> { proposals.reject(b, q.id, "버전 어긋남", version = 9) }
        assertEquals("rejected", proposals.reject(b, q.id, "사유").status)
    }

    @Test
    fun `대상이 그새 바뀌면 target_changed 로 실패하고 효과가 없다`() = world {
        val (a, b, inquiry) = pair()
        val p = proposal(a, inquiry)
        inquiry.version += 1
        em.flush()
        val done = proposals.approve(b, p.id)
        assertEquals("failed", done.status)
        assertEquals("target_changed", done.failure)
        assertEquals("open", em.find(TestInquiry::class.java, inquiry.id)!!.status)
        assertEquals(0, replies.size)
    }

    @Test
    fun `요청자 역할이 빠지면 forbidden, 멤버십이 멈추면 origin_inactive`() = world {
        val (a, b, inquiry) = pair()
        val p = proposal(a, inquiry)
        em.createQuery("delete from RoleAssignment x where x.membershipId = :m").setParameter("m", em.createQuery("select m.id from Membership m where m.userId = 'a'", Long::class.javaObjectType).singleResult).executeUpdate()
        assertEquals("forbidden", proposals.approve(b, p.id).failure)
        val q = proposal(b, inquiry)
        em.createQuery("update Membership m set m.status = 'suspended' where m.userId = 'b'").executeUpdate()
        em.clear()
        val d = staff("d", "inquiry.reply", "ai.approve")
        assertEquals("origin_inactive", proposals.approve(d, q.id).failure)
    }

    @Test
    fun `승인자 역할이 실행 직전에 빠지면 approver_revoked`() = world {
        val (a, b, inquiry) = pair()
        val p = proposal(a, inquiry)
        // 승인 커밋 뒤 실행 전에 승인자의 역할이 빠졌다(approved 로 남은 제안을 워커가 이어 실행)
        em.createQuery("update Proposal p set p.status = 'approved', p.decisionKind = 'human', p.decidedByUser = 'b', p.decidedAt = :at where p.id = :id").setParameter("at", p.createdAt).setParameter("id", p.id).executeUpdate()
        em.createQuery("delete from RoleAssignment x where x.membershipId = :m").setParameter("m", em.createQuery("select m.id from Membership m where m.userId = 'b'", Long::class.javaObjectType).singleResult).executeUpdate()
        em.clear()
        assertEquals("approver_revoked", proposals.execute(p.id).failure)
    }

    @Test
    fun `임대가 끝난 executing 은 같은 키로 다시 잡혀도 효과는 한 번이다`() = world {
        val (a, b, inquiry) = pair()
        val p = proposal(a, inquiry)
        proposals.approve(b, p.id)
        assertEquals(1, replies.size)
        em.createQuery("update Proposal p set p.status = 'executing', p.leaseUntil = :past, p.attempts = 1, p.result = null where p.id = :id").setParameter("past", clock.at.minusSeconds(1)).setParameter("id", p.id).executeUpdate()
        em.clear()
        val again = proposals.execute(p.id)
        assertEquals("executed", again.status)
        assertEquals(2, again.attempts)
        assertEquals(1, replies.size) // 같은 execution_key 로 불려 효과는 한 번
    }

    @Test
    fun `시한이 지난 제안은 워커가 expired 로 닫는다`() = world {
        val (a, _, inquiry) = pair()
        val p = proposal(a, inquiry)
        advanceMs(73L * 3600 * 1000)
        assertEquals(1, proposals.sweep()["expired"])
        assertEquals("expired", reload(p).status)
    }

    @Test
    fun `AI 초안 표시는 한 필드에 한 줄이고 사람이 고치면 edited`() = world {
        val (_, _, inquiry) = pair()
        authored.mark(inquiry, "body", aiRun = null)
        assertEquals(Badge(null, null, false), authored.badges(inquiry)["body"])
        authored.touched(inquiry, "body")
        assertTrue(authored.badges(inquiry)["body"]!!.edited)
        assertThrows<IllegalArgumentException> { authored.mark(inquiry, "nope", aiRun = null) }
        Unit
    }
}
