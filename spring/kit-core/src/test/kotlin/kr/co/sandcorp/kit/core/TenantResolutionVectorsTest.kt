package kr.co.sandcorp.kit.core

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.conformance.VectorCase
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.tenancy.RequestFacts
import kr.co.sandcorp.kit.core.tenancy.TenantModelCheck
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.subdomainOf
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestFactory
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.JsonNode

/** `core/tenant-resolution.json` — 요청 테넌트 문맥 해석·멤버십. */
@DataJpaTest
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class TenantResolutionVectorsTest {
    @Autowired
    lateinit var em: EntityManager

    @Autowired
    lateinit var transactions: PlatformTransactionManager

    @Autowired
    lateinit var props: KitProperties

    @Autowired
    lateinit var tenants: TenantService

    @AfterEach
    fun reset() = TenantRuntime.reset()

    @TestFactory
    fun `테넌트 해석 벡터`() = Vectors.load("core/tenant-resolution.json").let { vector ->
        vector.tests(setOf("tenancy", "request")) { case -> run(vector.fixtures, case) }
    }

    private fun load(fixtures: JsonNode) {
        clearTenantData(em, transactions)
        TransactionTemplate(transactions).executeWithoutResult {
            em.createQuery("delete from Membership").executeUpdate()
            em.createQuery("delete from Tenant where slug in ('a','b','s','default')").executeUpdate()
        }
        val byName = fixtures["tenants"]!!.properties().associate { (name, spec) -> name to tenants.create(spec["slug"]!!.asString(), status = spec["status"]!!.asString()) }
        for ((user, spec) in fixtures["users"]!!.properties()) {
            for ((tenant, status) in spec["memberships"]!!.properties()) tenants.addMembership(byName[tenant]!!.id, user, status.asString())
        }
    }

    private fun run(fixtures: JsonNode, case: VectorCase) {
        props.tenancy = case["tenancy"]!!.asString()
        load(fixtures)
        tenants.configure()
        val request = case["request"]!!
        val domain = fixtures["tenant_domain"]!!.asString()
        val facts = RequestFacts(
            token = request["token"]?.asString(),
            header = request["header"]?.asString(),
            subdomain = request["subdomain"]?.asString()?.let { subdomainOf("$it.$domain:8000", domain) },
            session = request["session"]?.asString(),
        )
        val expect = case.expect
        val outcome = runCatching { tenants.resolve(facts) }
        if (expect["status"]!!.asInt() != 200) {
            val error = kitError(outcome.exceptionOrNull() ?: org.junit.jupiter.api.Assertions.fail("거부를 기대했는데 성공했다"))!!
            assertEquals(expect["status"]!!.asInt(), error.status)
            assertEquals(expect["error"]!!.asString(), error.code)
            return
        }
        val resolved = outcome.getOrElse { throw it }
        assertEquals(expect["tenant"]!!.let { if (it.isNull) null else it.asString() }, resolved.tenant?.slug)
        val principal = expect["principal"]!!
        if (principal.isNull) {
            assertNull(resolved.principal)
        } else {
            val got = resolved.principal!!
            assertEquals(principal["user"]!!.asString(), got.userId)
            assertEquals(principal["kind"]!!.asString(), got.kind.wire)
            assertEquals(principal["via"]!!.asString(), got.via.wire)
            assertEquals(principal["membership"]!!.asBoolean(), got.membershipId != null)
        }
    }

    @Test
    fun `호스트에서 서브도메인을 뽑는다`() {
        assertEquals("a", subdomainOf("a.academy.test", "academy.test"))
        assertEquals("a", subdomainOf("A.Academy.Test:8080", "academy.test"))
        assertNull(subdomainOf("academy.test", "academy.test"))
        assertNull(subdomainOf("a.b.academy.test", "academy.test"))
        assertNull(subdomainOf("a.other.test", "academy.test"))
        assertNull(subdomainOf("a.academy.test", null))
    }

    @Test
    fun `테넌트 모델의 컬렉션은 모두 필터를 달았다`() {
        assertEquals(emptyList<String>(), TenantModelCheck.problems(em))
    }
}
