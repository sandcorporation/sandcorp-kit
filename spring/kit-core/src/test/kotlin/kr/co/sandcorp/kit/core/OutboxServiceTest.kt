package kr.co.sandcorp.kit.core

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.errors.IllegalTransition
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.errors.Transient
import kr.co.sandcorp.kit.core.ext.RegistryConflict
import kr.co.sandcorp.kit.core.outbox.Outbox
import kr.co.sandcorp.kit.core.outbox.OutboxHandler
import kr.co.sandcorp.kit.core.outbox.OutboxHandlers
import kr.co.sandcorp.kit.core.outbox.OutboxService
import kr.co.sandcorp.kit.core.outbox.OutboxStatus
import kr.co.sandcorp.kit.core.outbox.OutboxWorker
import kr.co.sandcorp.kit.core.outbox.WorkerHeartbeat
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertSame
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.transaction.PlatformTransactionManager

/** Outbox 쓰기 입구·취소·재큐·박동·테넌트 문맥(`spec/modules/core.md` 「Outbox·워커」). */
@DataJpaTest
class OutboxServiceTest {
    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    private val handlers = OutboxHandlers()
    private val handler = ProbeHandler()
    private val service by lazy { OutboxService(em, handlers, transactions) }
    private val worker by lazy { OutboxWorker(em, transactions, handlers, tenants, propagation = org.springframework.transaction.TransactionDefinition.PROPAGATION_REQUIRED) }

    init {
        handlers.register("t.probe", handler)
    }

    @AfterEach
    fun clean() = TenantRuntime.reset()

    private fun reload(id: String): Outbox {
        em.flush()
        em.clear()
        return checkNotNull(em.find(Outbox::class.java, id))
    }

    @Test
    fun `같은 topic 과 키로 또 쓰면 앞 행을 돌려준다`() {
        val first = service.enqueue("t.probe", mapOf("a" to 1), "k")
        val again = service.enqueue("t.probe", mapOf("a" to 2), "k")
        assertSame(first, again)
        assertEquals(1L, em.createQuery("select count(o) from Outbox o", Long::class.javaObjectType).singleResult)
    }

    @Test
    fun `등록되지 않은 topic 은 오류이고 다른 클래스를 겹쳐 등록하면 충돌`() {
        assertThrows<KitConfigError> { service.enqueue("t.none", emptyMap(), "k") }
        handlers.register("t.probe", handler) // 같은 클래스는 그대로
        assertThrows<RegistryConflict> { handlers.register("t.probe", object : OutboxHandler { override fun send(row: Outbox) {} }) }
    }

    @Test
    fun `행은 문맥 테넌트로 쓰이고 워커가 그 테넌트 문맥으로 처리기를 부른다`() {
        val ref = tenants.create("hanbit", "한빛").ref()
        val seen = mutableListOf<String?>()
        handler.onSend = { seen += TenantRuntime.currentOrNull()?.id }
        val id = TenantRuntime.with(ref) { service.enqueue("t.probe", emptyMap(), "k").id }
        val global = service.enqueue("t.probe", emptyMap(), "g").id
        em.flush()
        em.clear()
        worker.runOnce("w1")
        assertEquals(setOf(ref.id, null), seen.toSet())
        assertEquals(ref.id, reload(id).tenantId)
        assertNull(reload(global).tenantId)
        assertEquals(OutboxStatus.DONE, reload(id).status)
    }

    @Test
    fun `취소는 pending 만 — 집은 뒤에는 거부`() {
        val row = service.enqueue("t.probe", emptyMap(), "k")
        service.cancel(row)
        assertEquals(OutboxStatus.DONE, row.status)
        assertEquals("cancelled", row.lastError)
        assertThrows<IllegalTransition> { service.cancel(row) }
    }

    @Test
    fun `재큐 — attempts 는 두고 max_attempts 를 늘리며 훅이 거부하면 그대로`() {
        handler.sendRaises = Rejected("번호 오류")
        val id = service.enqueue("t.probe", emptyMap(), "k").id
        em.flush()
        em.clear()
        worker.runOnce("w1")
        assertEquals(OutboxStatus.DEAD, reload(id).status)
        assertThrows<NotFound> { service.requeue("없는-행", "tester") }
        handlers.requeueCheck("t.probe") { throw Rejected("재큐 금지") }
        assertThrows<Rejected> { service.requeue(id, "tester") }
        assertEquals(OutboxStatus.DEAD, reload(id).status)
        assertThrows<KitConfigError> { handlers.requeueCheck("t.probe") { } } // 다른 함수를 겹치면 오류
    }

    @Test
    fun `재큐한 행은 다시 pending 이고 재시도 몫이 늘어난다`() {
        val handlers2 = OutboxHandlers().also { it.register("t.probe", handler) }
        val svc = OutboxService(em, handlers2, transactions)
        handler.sendRaises = Rejected("번호 오류")
        val id = svc.enqueue("t.probe", emptyMap(), "k").id
        em.flush()
        em.clear()
        OutboxWorker(em, transactions, handlers2, tenants, propagation = org.springframework.transaction.TransactionDefinition.PROPAGATION_REQUIRED).runOnce("w1")
        val dead = reload(id)
        assertEquals(1, dead.attempts)
        val requeued = svc.requeue(id, "tester")
        assertEquals(OutboxStatus.PENDING, requeued.status)
        assertEquals(1, requeued.attempts)
        assertEquals(1 + 8, requeued.maxAttempts)
        assertNull(requeued.finishedAt)
        assertThrows<IllegalTransition> { svc.requeue(id, "tester") }
    }

    @Test
    fun `박동은 worker_id 마다 한 행`() {
        worker.beat("w1")
        worker.beat("w1")
        worker.beat("w2")
        assertEquals(2L, em.createQuery("select count(h) from WorkerHeartbeat h", Long::class.javaObjectType).singleResult)
        assertEquals("w1", em.find(WorkerHeartbeat::class.java, "w1")?.workerId)
    }

    @Test
    fun `failed 콜백이 예외를 내도 행 상태는 그대로이고 다음 행을 처리한다`() {
        val boom = object : OutboxHandler {
            override fun send(row: Outbox) = throw Rejected("끝")
            override fun failed(row: Outbox, error: String) = throw IllegalStateException("콜백 오류")
        }
        handlers.register("t.boom", boom)
        val a = service.enqueue("t.boom", emptyMap(), "a").id
        val b = service.enqueue("t.probe", emptyMap(), "b").id
        em.flush()
        em.clear()
        worker.runOnce("w1")
        assertEquals(OutboxStatus.DEAD, reload(a).status)
        assertEquals(OutboxStatus.DONE, reload(b).status)
    }

    @Test
    fun `일시 오류는 재시도 대기`() {
        handler.sendRaises = Transient("바쁨")
        val id = service.enqueue("t.probe", emptyMap(), "k").id
        em.flush()
        em.clear()
        worker.runOnce("w1")
        val row = reload(id)
        assertEquals(OutboxStatus.PENDING, row.status)
        assertEquals("바쁨", row.lastError)
    }
}
