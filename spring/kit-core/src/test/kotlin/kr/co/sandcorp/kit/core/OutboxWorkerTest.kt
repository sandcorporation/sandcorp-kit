package kr.co.sandcorp.kit.core

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.clock.FixedClock
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.Conflict
import kr.co.sandcorp.kit.core.errors.NeedsHuman
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.errors.Transient
import kr.co.sandcorp.kit.core.ext.ImproperlyConfigured
import kr.co.sandcorp.kit.core.outbox.LEASE
import kr.co.sandcorp.kit.core.outbox.OUTBOX
import kr.co.sandcorp.kit.core.outbox.Outbox
import kr.co.sandcorp.kit.core.outbox.OutboxHandler
import kr.co.sandcorp.kit.core.outbox.OutboxHandlers
import kr.co.sandcorp.kit.core.outbox.OutboxService
import kr.co.sandcorp.kit.core.outbox.OutboxStatus
import kr.co.sandcorp.kit.core.outbox.OutboxWorker
import kr.co.sandcorp.kit.core.outbox.Seen
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestFactory
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.transaction.PlatformTransactionManager
import java.time.Instant
import org.junit.jupiter.api.Assertions.assertEquals

/** 벡터가 예외 클래스를 이름으로 가리킨다 — 클래스 이름이 행에 남는 글(`RuntimeError: 버그`)이라 같은 이름의 시험용 클래스를 둔다. */
class RuntimeError(message: String) : RuntimeException(message)

class ProposalConflict(message: String) : Conflict(message)

/** 보낸 횟수·재조회 횟수·`failed` 콜백을 세는 시험 처리기. */
class ProbeHandler : OutboxHandler {
    var sendRaises: Throwable? = null
    var lookupResult: String? = null
    var lookupRaises: Throwable? = null
    var lookupAfter: String? = null
    var onSend: (Outbox) -> Unit = {}
    val sent = mutableListOf<String>()
    var sends = 0
    var lookups = 0
    val failedCalls = mutableListOf<String>()

    override fun send(row: Outbox) {
        sends++
        sent += row.idempotencyKey
        onSend(row)
        sendRaises?.let { throw it }
    }

    override fun lookup(row: Outbox): Seen {
        lookups++
        if (lookupAfter != null && lookups > 1) return Seen.valueOf(lookupAfter!!.uppercase())
        lookupRaises?.let { throw it }
        return Seen.valueOf((lookupResult ?: "not_found").uppercase())
    }

    override fun failed(row: Outbox, error: String) {
        failedCalls += "${row.status.name.lowercase()}:$error"
    }
}

/** Outbox 전이표·재시도 간격·임대 경계·워커 결과 표(`core/outbox*`, `core/compat/transitions/outbox.json`, `core/compat/errors/worker.json`). */
@DataJpaTest
class OutboxWorkerTest {
    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    private val start = Instant.parse("2026-03-02T09:00:00Z")
    private val topic = "t.probe"
    private lateinit var handlers: OutboxHandlers
    private lateinit var handler: ProbeHandler
    private lateinit var worker: OutboxWorker
    private lateinit var service: OutboxService

    private fun setup() {
        handlers = OutboxHandlers()
        handler = ProbeHandler()
        handlers.register(topic, handler)
        worker = OutboxWorker(em, transactions, handlers, tenants, propagation = org.springframework.transaction.TransactionDefinition.PROPAGATION_REQUIRED)
        service = OutboxService(em, handlers, transactions)
    }

    @AfterEach
    fun clean() = TenantRuntime.reset()

    /** 동적 시험은 시험 트랜잭션 밖이라 사례마다 되돌리는 트랜잭션을 연다. */
    private fun <T> clock(block: (FixedClock) -> T): T = org.springframework.transaction.support.TransactionTemplate(transactions).apply { propagationBehavior = org.springframework.transaction.TransactionDefinition.PROPAGATION_REQUIRES_NEW }.execute { status ->
        status.setRollbackOnly()
        KitClock.fixed(start) { clock ->
            setup()
            block(clock)
        }
    }

    private fun FixedClock.advanceMs(ms: Long) {
        at = at.plusMillis(ms)
    }

    private fun row(key: String, status: OutboxStatus = OutboxStatus.PENDING, due: Instant = start, locked: Instant? = null, attempts: Int = 0): Outbox {
        val row = Outbox(
            id = kr.co.sandcorp.kit.core.ids.Ulid.next(), topic = topic, payload = emptyMap(), idempotencyKey = key, dueAt = due, status = status,
            lockedUntil = locked, attempts = attempts, createdAt = start,
        )
        em.persist(row)
        em.flush()
        em.clear()
        return row
    }

    private fun reload(id: String): Outbox {
        em.clear()
        return checkNotNull(em.find(Outbox::class.java, id))
    }

    private fun ms(at: Instant?): Long? = at?.let { it.toEpochMilli() - start.toEpochMilli() }

    @Test
    fun `전이표가 벡터와 같다`() {
        val vector = Vectors.plain(Vectors.load("core/outbox/transitions.json").root)
        assertEquals(vector, Vectors.plain(Vectors.MAPPER.valueToTree(OUTBOX.asTable())))
        assertEquals(emptyList<String>(), OUTBOX.problems())
    }

    @TestFactory
    fun `재시도 간격과 dead 시점`(): List<DynamicTest> = Vectors.load("core/outbox-retry.json").tests(setOf("max_attempts", "failures")) { case ->
        clock { clock ->
            handler.sendRaises = Transient("일시")
            val maxAttempts = case["max_attempts"]!!.asInt()
            val failures = case["failures"]!!.asInt()
            val id = row("k", attempts = 0).also { em.createQuery("update Outbox o set o.maxAttempts = :m where o.id = :i").setParameter("m", maxAttempts).setParameter("i", it.id).executeUpdate() }.id
            val waits = mutableListOf<Long>()
            repeat(failures) {
                worker.runOnce("w1")
                val now = reload(id)
                if (now.status == OutboxStatus.PENDING) {
                    waits += (now.dueAt.epochSecond - KitClock.now().epochSecond) / 60
                    clock.advanceMs(1000L * (now.dueAt.epochSecond - KitClock.now().epochSecond))
                }
            }
            if (reload(id).status == OutboxStatus.PENDING) { // 실패를 다 겪은 뒤 다음 시도가 성공한다
                handler.sendRaises = null
                clock.advanceMs(1000L * (reload(id).dueAt.epochSecond - KitClock.now().epochSecond))
                worker.runOnce("w1")
            }
            val last = reload(id)
            val expect = case.expect
            assertEquals(expect["waits_minutes"].toList().map { it.asLong() }, waits)
            assertEquals(expect["status"].asString(), last.status.name.lowercase())
            assertEquals(expect["attempts"].asInt(), last.attempts)
        }
    }

    @Test
    fun `성공은 세 번째 시도에서 done`() = clock { clock ->
        handler.sendRaises = Transient("일시")
        val id = row("k").id
        worker.runOnce("w1")
        clock.advanceMs(60_000)
        worker.runOnce("w1")
        clock.advanceMs(300_000)
        handler.sendRaises = null
        worker.runOnce("w1")
        assertEquals(OutboxStatus.DONE, reload(id).status)
        assertEquals(3, reload(id).attempts)
    }

    @TestFactory
    fun `집기 경계 — 만료 정각과 1ms 뒤`(): List<DynamicTest> {
        val vector = Vectors.load("core/compat/transitions/outbox.json")
        assertEquals(LEASE.toMillis(), vector.root["lease_ms"].asLong())
        val cases = vector.root["claim"].toList()
        return cases.map { case ->
            DynamicTest.dynamicTest(case["name"].asString()) {
                clock {
                    val status = OutboxStatus.valueOf(case["status"].asString().uppercase())
                    val locked = case["locked_ms"].takeUnless { it.isNull }?.let { start.plusMillis(it.asLong()) }
                    val id = row("k", status, start.plusMillis(case["due_ms"].asLong()), locked, case["attempts"].asInt()).id
                    val claimed = worker.claim()
                    val expect = case["expect"]
                    assertEquals(if (expect["claimed"].asBoolean()) listOf(id) else emptyList(), claimed.map { it.row.id })
                    if (expect["claimed"].asBoolean()) assertEquals(expect["reclaimed"].asBoolean(), claimed[0].reclaimed)
                    val now = reload(id)
                    assertEquals(expect["status"].asString(), now.status.name.lowercase())
                    assertEquals(expect["attempts"].asInt(), now.attempts)
                    assertEquals(expect["locked_ms"].takeUnless { it.isNull }?.asLong(), ms(now.lockedUntil))
                }
            }
        }
    }

    @TestFactory
    fun `임대가 끝난 뒤의 마감 쓰기`(): List<DynamicTest> = Vectors.load("core/compat/transitions/outbox.json").root["late_finish"].toList().map { case ->
        DynamicTest.dynamicTest(case["name"].asString()) {
            clock { clock ->
                row("k")
                val mine = worker.claim().single().row
                clock.advanceMs(case["advance_ms"].asLong())
                if (case["reclaimed_by_other"].asBoolean()) assertEquals(1, worker.claim().size)
                val written = worker.finish(mine, handler, OutboxStatus.DONE, "")
                val now = reload(mine.id)
                val expect = case["expect"]
                assertEquals(expect["written"].asInt(), if (written) 1 else 0)
                assertEquals(expect["status"].asString(), now.status.name.lowercase())
                assertEquals(expect["attempts"].asInt(), now.attempts)
            }
        }
    }

    @Test
    fun `묶음의 첫 행이 임대를 넘기면 뒤 행은 건너뛴다`() = clock { clock ->
        val case = Vectors.load("core/compat/transitions/outbox.json").root["batch_overrun"]
        handler.onSend = { if (handler.sends == 1) clock.advanceMs(case["advance_ms_in_first_send"].asLong()) }
        val ids = case["keys"].toList().map { row(it.asString()).id }
        worker.runOnce("w1")
        assertEquals(case["expect"]["sent_count"].asInt(), handler.sends)
        assertEquals(case["expect"]["status"].toList().map { it.asString() }, ids.map { reload(it).status.name.lowercase() })
    }

    @Test
    fun `보내기마다 30초 곱하기 20건이어도 뒤 행의 임대가 이어진다`() = clock { clock ->
        val case = Vectors.load("core/compat/transitions/outbox.json").root["batch_slow_sends"]
        val keys = (0 until case["rows"].asInt()).map { "k%02d".format(it) }
        val ids = keys.map { row(it).id }
        val other = mutableListOf<Int>()
        handler.onSend = {
            clock.advanceMs(case["advance_ms_each_send"].asLong())
            if (handler.sends == case["other_worker_claims_in_send"].asInt()) other += worker.claim().size
        }
        worker.runOnce("w1")
        assertEquals(keys, handler.sent.sorted())
        assertEquals(listOf(case["expect"]["other_claimed"].asInt()), other)
        assertEquals(setOf("done"), ids.map { reload(it).status.name.lowercase() }.toSet())
    }

    private fun build(node: tools.jackson.databind.JsonNode): Throwable {
        val message = node["args"][0].asString()
        return when (node["class"].asString().substringAfterLast('.')) {
            "Transient" -> Transient(message)
            "Rejected" -> Rejected(message)
            "NeedsHuman" -> NeedsHuman(message)
            "NotFound" -> NotFound(message)
            "RuntimeError" -> RuntimeError(message)
            "ProposalConflict" -> ProposalConflict(message)
            "ImproperlyConfigured" -> ImproperlyConfigured(message)
            else -> error("모르는 예외 클래스 ${node["class"]}")
        }
    }

    @TestFactory
    fun `워커 결과 표 — Outbox 처리기 예외와 재조회`(): List<DynamicTest> =
        Vectors.load("core/compat/errors/worker.json").cases.filter { it["target"]?.asString() == "outbox" }.map { case ->
            DynamicTest.dynamicTest(case.name) {
                clock { clock ->
                    case["send_raises"]?.let { handler.sendRaises = build(it) }
                    case["lookup"]?.let { if (it.isObject) handler.lookupRaises = build(it) else handler.lookupResult = it.asString() }
                    case["lookup_after"]?.let { handler.lookupAfter = it.asString() }
                    val ref = tenants.create("hanbit", "한빛").ref()
                    val id = TenantRuntime.with(ref) { service.enqueue(topic, mapOf("n" to 1), "k1").id }
                    em.flush()
                    em.clear()
                    when (checkNotNull(case["start"]).asString()) {
                        "last_attempt" -> em.createQuery("update Outbox o set o.attempts = o.maxAttempts - 1 where o.id = :i").setParameter("i", id).executeUpdate()
                        "reclaimed" -> em.createQuery("update Outbox o set o.status = :s, o.attempts = 1, o.lockedUntil = :l where o.id = :i")
                            .setParameter("s", OutboxStatus.SENDING).setParameter("l", start.minusSeconds(1)).setParameter("i", id).executeUpdate()
                        "retry_wait" -> em.createQuery("update Outbox o set o.attempts = 1, o.lastError = :e where o.id = :i").setParameter("e", "일시").setParameter("i", id).executeUpdate()
                        "new" -> Unit
                        else -> error("모르는 start")
                    }
                    em.clear()
                    worker.runOnce("w1")
                    case["rerun_after_minutes"]?.let {
                        clock.advanceMs(it.asLong() * 60_000)
                        worker.runOnce("w1")
                    }
                    val row = reload(id)
                    val expect = case.expect
                    assertEquals(expect["status"].asString(), row.status.name.lowercase())
                    assertEquals(expect["attempts"].asInt(), row.attempts)
                    assertEquals(expect["last_error"].asString(), row.lastError)
                    assertEquals(expect["due_in_minutes"].asLong(), Math.round((row.dueAt.toEpochMilli() - start.toEpochMilli()) / 60000.0))
                    assertEquals(expect["failed"].toList().map { it.asString() }, handler.failedCalls)
                    assertEquals(expect["send_calls"].asInt(), handler.sends)
                    assertEquals(expect["lookup_calls"].asInt(), handler.lookups)
                }
            }
        }
}
