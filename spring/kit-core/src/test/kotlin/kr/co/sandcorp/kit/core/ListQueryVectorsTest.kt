package kr.co.sandcorp.kit.core

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.conformance.VectorCase
import kr.co.sandcorp.kit.core.errors.InvalidFilter
import kr.co.sandcorp.kit.core.listing.ListResult
import kr.co.sandcorp.kit.core.listing.ListSpec
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.testapp.Booking
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestFactory
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.JsonNode

/** `core/list-query.json` — 목록 쿼리·필드 공개(검색·필터·정렬·집계의 필드 권한). */
@DataJpaTest
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class ListQueryVectorsTest {
    @Autowired
    lateinit var em: EntityManager

    @Autowired
    lateinit var transactions: PlatformTransactionManager

    @Autowired
    lateinit var tenants: TenantService

    @Autowired
    lateinit var props: kr.co.sandcorp.kit.core.ext.KitProperties

    @AfterEach
    fun reset() = TenantRuntime.reset()

    @TestFactory
    fun `목록 쿼리 벡터`(): List<org.junit.jupiter.api.DynamicTest> {
        val vector = Vectors.load("core/list-query.json")
        return vector.tests(setOf("context", "scopes", "list", "query")) { case -> run(vector.fixtures, case) }
    }

    private fun spec(definition: JsonNode) = ListSpec(
        em, Booking::class.java, strings(definition["fields"]), strings(definition["search"]),
        definition["filters"]!!.properties().associate { (k, v) -> k to strings(v) },
        strings(definition["sorts"]), strings(definition["group_by"]),
    )

    private fun strings(node: JsonNode?): List<String> = node?.toList()?.map { it.asString() }.orEmpty()

    private fun run(fixtures: JsonNode, case: VectorCase) {
        props.tenancy = "multi"
        val fx = AcademyFixtures(em, transactions, tenants)
        fx.load(fixtures)
        val list = spec(fixtures["lists"]!![case["list"]!!.asString()]!!)
        val scopes = strings(case["scopes"]).toSet()
        val query = case["query"]!!.properties().associate { (k, v) -> k to v.asString() }
        val expect = case.expect
        val outcome = runCatching {
            TenantRuntime.with(fx.tenantIds[case["context"]!!.asString()]!!) { TransactionTemplate(transactions).execute { list.run(scopes, query) } }
        }
        if (expect["status"]!!.asInt() == 400) {
            val error = outcome.exceptionOrNull() as? InvalidFilter ?: org.junit.jupiter.api.Assertions.fail("거부를 기대했는데: ${outcome.exceptionOrNull()}")
            assertEquals(expect["error"]!!.asString(), error.code)
            assertEquals(expect["fields"]!!.properties().associate { (k, v) -> k to strings(v) }, error.fields)
            return
        }
        val result = outcome.getOrElse { throw it }
        when (result) {
            is ListResult.Items -> {
                val page = result.page
                assertEquals(strings(expect["items"]), page.items.map { fx.nameOf(it["id"] as String) }, "items(응답 순서 그대로)")
                assertEquals(expect["total"]!!.asLong(), page.total)
                assertEquals(expect["page"]!!.asInt(), page.page)
                assertEquals(expect["page_size"]!!.asInt(), page.pageSize)
                assertEquals(strings(expect["keys"]), page.items.flatMap { it.keys }.toSortedSet().toList(), "keys")
                assert(page.items.map { it.keys }.toSet().size <= 1) { "모든 항목이 같은 키를 가진다" }
            }
            is ListResult.Groups -> {
                val groups = result.page.groups.map { g -> mapOf("key" to g.key.mapValues { (k, v) -> if (k == "course" || k == "student") fx.nameOf(v as String) else v }, "count" to g.count.toInt()) }
                val want = expect["groups"]!!.toList().map { g -> mapOf("key" to g["key"]!!.properties().associate { (k, v) -> k to Vectors.plain(v) }, "count" to g["count"]!!.asInt()) }
                assertEquals(want, groups)
                assertEquals(expect["total"]!!.asLong(), result.page.total)
            }
        }
    }

    @Test
    fun `필드 규칙은 벡터가 말한 것과 같다`() {
        val rules = Vectors.load("core/list-query.json").fixtures["field_rules"]!!
        val phone = kr.co.sandcorp.kit.core.testapp.Student::class.members.first { it.name == "phone" }.annotations.filterIsInstance<kr.co.sandcorp.kit.core.listing.ReadScope>().single()
        assertEquals(rules["student.phone"]!!["read_scope"]!!.asString(), phone.value)
        assert(kr.co.sandcorp.kit.core.testapp.Student::class.members.first { it.name == "accessCodeHash" }.annotations.any { it is kr.co.sandcorp.kit.core.listing.Secret })
    }
}
