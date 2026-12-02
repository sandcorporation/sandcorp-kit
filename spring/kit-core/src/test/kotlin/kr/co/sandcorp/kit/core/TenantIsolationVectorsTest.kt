package kr.co.sandcorp.kit.core

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.conformance.VectorCase
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.tenancy.Membership
import kr.co.sandcorp.kit.core.tenancy.MembershipStatus
import kr.co.sandcorp.kit.core.tenancy.Scoped
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.testapp.Booking
import kr.co.sandcorp.kit.core.testapp.Course
import kr.co.sandcorp.kit.core.testapp.Student
import org.hibernate.Session
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.fail
import org.junit.jupiter.api.TestFactory
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.JsonNode

/** `core/tenant-isolation.json` — `TenantScoped` 우회·교차 FK(Hibernate 필터 + TenantGuard + Scoped). */
@DataJpaTest
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class TenantIsolationVectorsTest {
    @Autowired
    lateinit var em: EntityManager

    @Autowired
    lateinit var transactions: PlatformTransactionManager

    @Autowired
    lateinit var props: KitProperties

    @Autowired
    lateinit var tenants: TenantService

    private val keys = setOf("tenancy", "context", "op", "model", "target", "values", "relation", "filter", "reason")
    private var audited = 0
    private lateinit var scoped: Scoped

    private fun tx(block: () -> Unit) = TransactionTemplate(transactions).executeWithoutResult { block() }

    private lateinit var fx: AcademyFixtures
    private val tenantIds get() = fx.tenantIds
    private val ids get() = fx.ids
    private val memberIds get() = fx.memberIds

    @AfterEach
    fun reset() = TenantRuntime.reset()

    @TestFactory
    fun `테넌트 격리 벡터`() = Vectors.load("core/tenant-isolation.json").let { vector ->
        vector.tests(keys) { case -> run(vector.fixtures, case) }
    }

    private fun run(fixtures: JsonNode, case: VectorCase) {
        props.tenancy = case["tenancy"]!!.asString()
        audited = 0
        scoped = Scoped(em) { _, _ -> audited++ }
        fx = AcademyFixtures(em, transactions, tenants)
        fx.load(fixtures)
        val before = snapshot()
        val outcome = try {
            Result.success(execute(case))
        } catch (e: Throwable) {
            Result.failure(e)
        }
        TenantRuntime.reset()
        val expect = case.expect
        expect["error"]?.let { code ->
            val error = kitError(outcome.exceptionOrNull() ?: fail("오류 $code 를 기대했는데 성공했다")) ?: fail("키트 오류가 아니다: ${outcome.exceptionOrNull()}")
            assertEquals(code.asString(), error.code)
        } ?: run {
            outcome.exceptionOrNull()?.let { throw it }
        }
        val result = outcome.getOrNull() ?: Outcome()
        expect["ids"]?.let { want -> assertEquals(want.toList().map { it.asString() }.sorted(), result.ids.sorted(), "ids") }
        expect["rows"]?.let { assertEquals(it.asInt(), result.rows, "rows") }
        val after = snapshot()
        val changed = after.filter { (id, state) -> before[id] != null && before[id] != state }.keys.map(::nameOf).sorted()
        assertEquals(expect["changed"]?.toList()?.map { it.asString() }?.sorted() ?: emptyList<String>(), changed, "changed")
        assertEquals(expect["created"]?.asInt() ?: 0, after.size - before.size, "created")
        expect["audited"]?.let { assertEquals(it.asInt(), audited, "audited") }
    }

    private class Outcome(val ids: List<String> = emptyList(), val rows: Int = 0)

    private fun nameOf(id: String) = fx.nameOf(id)

    /** 행마다 값 묶음 — `changed`·`created` 판정용. 필터를 끄고 읽는다. */
    private fun snapshot(): Map<String, String> {
        val out = linkedMapOf<String, String>()
        TransactionTemplate(transactions).executeWithoutResult {
            em.unwrap(Session::class.java).disableFilter(kr.co.sandcorp.kit.core.tenancy.TENANT_FILTER)
            em.createQuery("select b from Booking b", Booking::class.java).resultList.forEach {
                out[it.id] = "${it.tenantId}|${it.status}|${it.memo}|${it.course?.id}|${it.student?.id}"
            }
            em.createQuery("select c from Course c", Course::class.java).resultList.forEach { out[it.id] = "${it.tenantId}|${it.name}|${it.instructor?.id}" }
        }
        return out
    }

    private fun resolveValue(key: String, value: JsonNode): Any? = when (key) {
        "course", "course_id" -> em.find(Course::class.java, ids[value.asString()])
        "student", "student_id" -> em.find(Student::class.java, ids[value.asString()])
        "instructor" -> em.find(Membership::class.java, memberIds[value.asString()])
        "tenant" -> tenantIds[value.asString()]!!.id
        else -> value.asString()
    }

    private fun apply(row: Any, values: JsonNode) {
        for ((key, value) in values.properties()) {
            when (row) {
                is Booking -> when (key) {
                    "course", "course_id" -> row.course = resolveValue(key, value) as Course?
                    "student", "student_id" -> row.student = resolveValue(key, value) as Student?
                    "status" -> row.status = value.asString()
                    "memo" -> row.memo = value.asString()
                    "tenant" -> row.tenantId = tenantIds[value.asString()]!!.id
                    else -> error("모르는 값 $key")
                }
                is Course -> when (key) {
                    "instructor" -> row.instructor = resolveValue(key, value) as Membership?
                    "name" -> row.name = value.asString()
                    else -> error("모르는 값 $key")
                }
                else -> error("모르는 모델")
            }
        }
    }

    private fun newBooking(values: JsonNode?): Booking = Booking(Ulid.next(), memo = "").also { if (values != null) apply(it, values) }

    private fun <T> inContext(context: JsonNode?, block: () -> T): T {
        val name = context?.takeIf { !it.isNull }?.asString()
        return if (name == null) TenantRuntime.withNone(block) else TenantRuntime.with(tenantIds[name]!!, block)
    }

    private fun idsOf(rows: List<Any>) = rows.map { nameOf((it as? Booking)?.id ?: (it as Course).id) }

    private fun execute(case: VectorCase): Outcome {
        TenantRuntime.multi = props.multiTenant
        val model = case["model"]?.asString()
        val type: Class<out kr.co.sandcorp.kit.core.tenancy.TenantScoped> = if (model == "course") Course::class.java else Booking::class.java
        val target = case["target"]?.asString()?.let { ids[it]!! }
        val values = case["values"]
        return inContext(case["context"]) {
            var outcome = Outcome()
            val op = case["op"]!!.asString()
            when (op) {
                "list" -> tx { outcome = Outcome(idsOf(em.createQuery("select e from ${type.simpleName} e", type).resultList)) }
                "base_list" -> tx { outcome = Outcome(idsOf(scoped.baseList(type))) }
                "get_scoped" -> tx { outcome = Outcome(idsOf(listOf(scoped.getScoped(type, target!!)))) }
                "reverse_fk" -> tx { outcome = Outcome(idsOf(em.find(Course::class.java, target!!)!!.bookings)) }
                "forward_fk" -> tx { outcome = Outcome(idsOf(listOf(em.find(Booking::class.java, target!!)!!.course!!))) }
                "join_filter" -> tx {
                    val rows = em.createQuery("select b from Booking b where b.course.name = :n", Booking::class.java).setParameter("n", case["filter"]!!["course__name"]!!.asString()).resultList
                    outcome = Outcome(idsOf(rows))
                }
                "queryset_update", "bulk_update", "scoped_update" -> tx {
                    val translated = values!!.properties().associate { (k, v) -> (if (k == "course_id") "course" else k) to resolveRaw(k, v) }
                    outcome = Outcome(rows = scoped.update(Booking::class.java, listOf(target!!), translated))
                }
                "scoped_bulk_update" -> {
                    val row = TransactionTemplate(transactions).execute { em.find(Booking::class.java, target!!).also { apply(it, values!!) } }
                    tx { outcome = Outcome(rows = scoped.bulkUpdate(listOf(row))) }
                }
                "scoped_bulk_update_forged", "save_forged" -> tx {
                    val forged = newBooking(values).also { it.id = target!! }
                    if (op == "save_forged") {
                        em.merge(forged); em.flush()
                    } else {
                        scoped.bulkUpdate(listOf(forged))
                    }
                    outcome = Outcome(rows = 1)
                }
                "scoped_bulk_create" -> tx { outcome = Outcome(rows = scoped.bulkCreate(listOf(newBooking(values))).size) }
                "save" -> tx {
                    val row: Any = if (model == "course") em.find(Course::class.java, target!!)!! else em.find(Booking::class.java, target!!)!!
                    apply(row, values!!)
                    em.flush()
                    outcome = Outcome(rows = 1)
                }
                "save_new" -> tx { em.persist(newBooking(values)); em.flush(); outcome = Outcome(rows = 1) }
                "unscoped" -> tx { scoped.unscoped(type, case["reason"]!!.asString()) { rows -> outcome = Outcome(idsOf(rows)) } }
                else -> fail("모르는 op $op")
            }
            outcome
        }
    }

    /** `scoped_update` 의 값 — 연관은 행 또는 id 그대로(경계가 검사한다). */
    private fun resolveRaw(key: String, value: JsonNode): Any? = when (key) {
        "course", "course_id" -> ids[value.asString()]
        "tenant" -> tenantIds[value.asString()]!!.id
        else -> value.asString()
    }
}
