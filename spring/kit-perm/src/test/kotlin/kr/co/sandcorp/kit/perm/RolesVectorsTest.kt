package kr.co.sandcorp.kit.perm

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.audit.AuditContexts
import kr.co.sandcorp.kit.conformance.VectorCase
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.errors.kitCause
import kr.co.sandcorp.kit.core.scopes.Scopes
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.Via
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.fail
import org.junit.jupiter.api.TestFactory
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional
import tools.jackson.databind.JsonNode
import javax.sql.DataSource

/** `perm/roles.json` — 역할 배정·복제·고치기·보호 규칙과 보안 기록. */
@DataJpaTest
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class RolesVectorsTest {
    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var dataSource: DataSource

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var roles: Roles

    @Autowired lateinit var scopes: EffectiveScopes

    @Autowired lateinit var props: KitProperties

    private val jdbc by lazy { JdbcTemplate(dataSource) }
    private val tenantRefs = mutableMapOf<String, TenantRef>()
    private val memberIds = mutableMapOf<String, Long>()
    private val memberTenant = mutableMapOf<String, String>()

    @AfterEach
    fun reset() = TenantRuntime.reset()

    private fun strings(node: JsonNode?) = node?.toList()?.map { it.asString() }.orEmpty()

    @TestFactory
    fun `역할 벡터`(): List<org.junit.jupiter.api.DynamicTest> {
        val vector = Vectors.load("perm/roles.json")
        return vector.tests(setOf("context", "actor", "op", "member", "role", "scopes", "from", "key")) { case -> run(vector.fixtures, case) }
    }

    private fun load(fixtures: JsonNode) {
        listOf("kit_audit_event", "kit_audit_chain_head", "kit_testapp_doc", "kit_perm_roleassignment", "kit_perm_role", "kit_core_membership", "kit_core_tenant").forEach { jdbc.update("delete from $it") }
        props.tenancy = "multi"
        tenantRefs.clear(); memberIds.clear(); memberTenant.clear()
        val declared = fixtures["global_roles"]!!.properties().associate { (k, v) -> k to RoleDeclaration(scopes = strings(v)) }
        roles.syncGlobal(declaredRoles(declared))
        for ((name, spec) in fixtures["tenants"]!!.properties()) tenantRefs[name] = tenants.create(spec["slug"]!!.asString()).ref()
        for ((key, spec) in fixtures["tenant_roles"]!!.properties()) {
            val tenant = tenantRefs[spec["tenant"]!!.asString()]!!
            org.springframework.transaction.support.TransactionTemplate(transactionManager).executeWithoutResult {
                em.persist(Role(null, tenant.id, key, key, Scopes.normalize(strings(spec["scopes"])).sorted(), false))
            }
        }
        for ((name, spec) in fixtures["members"]!!.properties()) {
            val tenantName = spec["tenant"]!!.asString()
            val membership = tenants.addMembership(tenantRefs[tenantName]!!.id, name, spec["status"]!!.asString())
            memberIds[name] = membership.id!!
            memberTenant[name] = tenantName
            for (key in strings(spec["roles"])) {
                org.springframework.transaction.support.TransactionTemplate(transactionManager).executeWithoutResult {
                    val role = em.createQuery("select r from Role r where r.key = :k and (r.tenantId is null or r.tenantId = :t) order by r.tenantId desc", Role::class.java)
                        .setParameter("k", key).setParameter("t", tenantRefs[tenantName]!!.id).resultList.first()
                    em.persist(RoleAssignment(null, membership.id!!, role.id!!, null, kr.co.sandcorp.kit.core.clock.KitClock.now()))
                }
            }
        }
    }

    @Autowired lateinit var transactionManager: org.springframework.transaction.PlatformTransactionManager

    private fun principalOf(actor: String, context: TenantRef): Principal =
        if (actor == "system") {
            Principal("kit:system", "kit_ops", PrincipalKind.SYSTEM, Via.CLI, tenantId = context.id, scopes = setOf("*"), display = "system")
        } else {
            scopes.withScopes(Principal("kit:session", actor, PrincipalKind.USER, Via.WEB, userId = actor, tenantId = context.id, membershipId = memberIds[actor], display = actor))
        }

    private fun state(): String = listOf(
        jdbc.queryForList("select role_id, membership_id from kit_perm_roleassignment order by role_id, membership_id").toString(),
        jdbc.queryForList("select tenant_id, \"key\", scopes from kit_perm_role order by tenant_id, \"key\"").toString(),
        jdbc.queryForList("select id, status from kit_core_membership order by id").toString(),
    ).joinToString("|")

    private fun run(fixtures: JsonNode, case: VectorCase) {
        load(fixtures)
        val tenant = tenantRefs[case["context"]!!.asString()]!!
        val before = state()
        val principal = principalOf(case["actor"]!!.asString(), tenant)
        val outcome = runCatching {
            TenantRuntime.with(tenant) {
                AuditContexts.with(principal, "req-${case.name}") { execute(case, principal) }
            }
        }
        val expect = case.expect
        val status: Int
        var result: Map<String, Any?> = emptyMap()
        if (expect["error"] != null) {
            val error: KitException = outcome.exceptionOrNull()?.kitCause() ?: fail("오류를 기대했는데: ${outcome.exceptionOrNull()}")
            assertEquals(expect["error"]!!.asString(), error.code)
            status = error.status
            assertEquals(before, state(), "실패한 사례 뒤 상태는 그대로")
        } else {
            result = outcome.getOrElse { throw it }
            status = if (case["op"]!!.asString() == "clone") 201 else 200
        }
        assertEquals(expect["status"]!!.asInt(), status)
        for ((key, want) in expect.properties()) {
            when (key) {
                "status", "error", "security" -> Unit
                "keys" -> assertEquals(strings(want), result["keys"])
                "roles" -> assertEquals(strings(want), result["roles"])
                "membership_status" -> assertEquals(want.asString(), result["membership_status"])
                "role" -> assertEquals(mapOf("key" to want["key"]!!.asString(), "scopes" to strings(want["scopes"])), result["role"])
                else -> fail("모르는 기대 키 $key")
            }
        }
        val security = jdbc.queryForList("select action, meta from kit_audit_event where kind = 'security'")
        val want = expect["security"]!!
        if (want.isNull) {
            assertEquals(0, security.size, "보안 기록 없음")
        } else {
            assertEquals(1, security.size, "보안 기록 1건")
            assertEquals(want["action"]!!.asString(), security[0]["action"])
            val meta = kr.co.sandcorp.kit.audit.AuditRecorder.MAPPER.readValue(security[0]["meta"].toString(), Map::class.java)
            assertEquals(want["reason"]!!.asString(), meta["reason"])
        }
    }

    private fun execute(case: VectorCase, principal: Principal): Map<String, Any?> {
        fun member() = memberIds[case["member"]!!.asString()]!!
        return when (val op = case["op"]!!.asString()) {
            "list" -> mapOf("keys" to roles.listRoles(principal).map { it.key })
            "assign" -> mapOf("roles" to roles.assign(principal, member(), case["role"]!!.asString()))
            "unassign" -> mapOf("roles" to roles.unassign(principal, member(), case["role"]!!.asString()))
            "disable" -> mapOf("membership_status" to roles.disable(principal, member()).status)
            "update" -> roles.update(principal, case["role"]!!.asString(), strings(case["scopes"])).let { mapOf("role" to mapOf("key" to it.key, "scopes" to it.scopes)) }
            "clone" -> roles.clone(principal, case["from"]!!.asString(), case["key"]!!.asString(), case["key"]!!.asString()).let { mapOf("role" to mapOf("key" to it.key, "scopes" to it.scopes)) }
            else -> fail("모르는 op $op")
        }
    }
}
