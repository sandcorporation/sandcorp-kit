package kr.co.sandcorp.kit.core

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.tenancy.MembershipStatus
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.testapp.Booking
import kr.co.sandcorp.kit.core.testapp.Course
import kr.co.sandcorp.kit.core.testapp.Student
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.JsonNode
import java.time.OffsetDateTime

/** 벡터 `fixtures` 의 학원 예약 자료(테넌트·멤버십·학생·수업·예약)를 시험 DB 에 깐다. 행은 이름으로 가리킨다. */
class AcademyFixtures(private val em: EntityManager, private val transactions: PlatformTransactionManager, private val tenants: TenantService) {
    val tenantIds = mutableMapOf<String, TenantRef>()
    val ids = mutableMapOf<String, String>()
    val memberIds = mutableMapOf<String, Long>()

    fun nameOf(id: String): String = ids.entries.firstOrNull { it.value == id }?.key ?: id

    private fun tx(block: () -> Unit) = TransactionTemplate(transactions).executeWithoutResult { block() }

    fun load(fixtures: JsonNode) {
        tx {
            clearTenantData(em, transactions)
            em.createQuery("delete from Membership").executeUpdate()
            em.createQuery("delete from Tenant where slug in ('a','b','default')").executeUpdate()
        }
        tenantIds.clear(); ids.clear(); memberIds.clear()
        for ((name, spec) in fixtures["tenants"]!!.properties()) tenantIds[name] = tenants.create(spec["slug"]!!.asString()).ref()
        tenants.configure()
        fixtures["memberships"]?.properties()?.forEach { (name, spec) ->
            memberIds[name] = tenants.addMembership(tenantIds[spec["tenant"]!!.asString()]!!.id, spec["user"]!!.asString(), MembershipStatus.ACTIVE).id!!
        }
        fun persistAll(kind: String, make: (String, JsonNode) -> Any) {
            for ((name, spec) in fixtures[kind]!!.properties()) {
                val tenant = tenantIds[spec["tenant"]!!.asString()]!!
                tx { TenantRuntime.with(tenant) { em.persist(make(name, spec)) } }
            }
        }
        persistAll("students") { name, spec ->
            Student(newId(name), spec["name"]!!.asString(), spec["phone"]!!.asString(), spec["access_code_hash"]?.asString() ?: "")
        }
        persistAll("courses") { name, spec -> Course(newId(name), spec["name"]!!.asString()) }
        persistAll("bookings") { name, spec ->
            Booking(
                newId(name), em.find(Course::class.java, ids[spec["course"]!!.asString()]), em.find(Student::class.java, ids[spec["student"]!!.asString()]),
                spec["status"]!!.asString(), startsAt = spec["starts_at"]?.asString()?.let { OffsetDateTime.parse(it).toInstant() },
            )
        }
    }

    fun newId(name: String) = Ulid.next().also { ids[name] = it }
}
