package kr.co.sandcorp.kit.perm

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.audit.AuditContexts
import kr.co.sandcorp.kit.core.errors.InsufficientScope
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.kitCause
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.tenancy.MembershipStatus
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.Via
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.security.authentication.TestingAuthenticationToken
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.annotation.Propagation
import org.springframework.transaction.annotation.Transactional
import org.springframework.transaction.support.TransactionTemplate
import java.util.Random
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors
import javax.sql.DataSource

/** 판단(check)과 쿼리 필터(filter)의 일치·위임·동시 강등 — spec/modules/perm.md 시험 기준. */
@DataJpaTest
@Transactional(propagation = Propagation.NOT_SUPPORTED)
class PermBehaviorTest {
    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var dataSource: DataSource

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var perm: Perm

    @Autowired lateinit var rules: PermRules

    @Autowired lateinit var roles: Roles

    @Autowired lateinit var scopes: EffectiveScopes

    @Autowired lateinit var props: KitProperties

    private val jdbc by lazy { JdbcTemplate(dataSource) }
    private lateinit var tenant: TenantRef

    @BeforeEach
    fun setUp() {
        listOf("kit_audit_event", "kit_audit_chain_head", "kit_testapp_doc", "kit_perm_roleassignment", "kit_perm_role", "kit_core_membership", "kit_core_tenant").forEach { jdbc.update("delete from $it") }
        props.tenancy = "multi"
        TenantRuntime.multi = true
        roles.syncGlobal(declaredRoles(emptyMap()))
        tenant = tenants.create("t1").ref()
        rules.unregister("OwnerOnly")
    }

    @AfterEach
    fun tearDown() {
        TenantRuntime.reset()
        rules.unregister("OwnerOnly")
    }

    private fun principal(user: String, held: Set<String>, tenantId: String? = tenant.id) =
        Principal("kit:session", user, PrincipalKind.USER, Via.WEB, userId = user, tenantId = tenantId, scopes = held, display = user)

    private fun registerOwnerRule() = rules.register(
        "OwnerOnly", "doc.update", Doc::class.java,
        test = { p, doc -> doc.owner == p.userId },
        filter = { p -> org.springframework.data.jpa.domain.Specification { root, _, cb -> cb.equal(root.get<String>("owner"), p.userId) } },
    )

    @Test
    fun `판단 순서는 스코프 규칙 테넌트다`() {
        registerOwnerRule()
        val doc = Doc(Ulid.next(), "kim").also { it.tenantId = tenant.id }
        assertTrue(perm.check(principal("kim", setOf("doc.*")), "doc.update", doc) is Decision.Allowed)
        assertEquals(DenyReason.SCOPE, (perm.check(principal("kim", setOf("doc.read")), "doc.update", doc) as Decision.Denied).reason)
        assertEquals(DenyReason.RULE, (perm.check(principal("lee", setOf("doc.*")), "doc.update", doc) as Decision.Denied).reason)
        assertEquals(DenyReason.TENANT, (perm.check(principal("kim", setOf("doc.*"), tenantId = "OTHER"), "doc.update", doc) as Decision.Denied).reason)
        assertTrue(perm.check(principal("lee", setOf("doc.*")), "doc.read", doc) is Decision.Allowed, "규칙이 없는 스코프는 규칙을 안 건다")
    }

    @Test
    fun `객체 규칙의 판단 함수와 쿼리 필터는 같은 결과를 낸다`() {
        registerOwnerRule()
        val random = Random(7)
        val owners = listOf("kim", "lee", "park")
        TenantRuntime.with(tenant) {
            TransactionTemplate(transactions).executeWithoutResult { repeat(30) { em.persist(Doc(Ulid.next(), owners[random.nextInt(3)]).also { it.tenantId = tenant.id }) } }
        }
        val other = tenants.create("t2").ref()
        TenantRuntime.with(other) { TransactionTemplate(transactions).executeWithoutResult { em.persist(Doc(Ulid.next(), "kim").also { it.tenantId = other.id }) } }
        repeat(20) {
            val who = owners[random.nextInt(3)]
            val held = if (random.nextBoolean()) setOf("doc.update") else setOf("doc.read")
            val principal = principal(who, held)
            val byCheck = TenantRuntime.with(tenant) {
                TransactionTemplate(transactions).execute { em.createQuery("select d from Doc d", Doc::class.java).resultList.filter { perm.check(principal, "doc.update", it) is Decision.Allowed }.map { it.id }.sorted() }
            }
            val byFilter = TenantRuntime.with(tenant) {
                TransactionTemplate(transactions).execute {
                    val cb = em.criteriaBuilder
                    val cq = cb.createQuery(Doc::class.java)
                    val root = cq.from(Doc::class.java)
                    cq.select(root).where(perm.filter(principal, "doc.update", Doc::class.java).toPredicate(root, cq, cb))
                    em.createQuery(cq).resultList.map { it.id }.sorted()
                }
            }
            assertEquals(byCheck, byFilter, "$who $held")
        }
    }

    @Test
    fun `규칙의 짝이 틀리면 등록 오류다`() {
        assertThrows<KitConfigError> { rules.register("Bad", "Doc.update", Doc::class.java, { _, _ -> true }, { org.springframework.data.jpa.domain.Specification { _, _, cb -> cb.conjunction() } }) }
    }

    @Test
    fun `토큰 스코프가 역할보다 넓어도 교집합만이고 역할을 빼면 다음 요청부터 준다`() {
        val membership = tenants.addMembership(tenant.id, "kim")
        val staff = roles.visibleRoles(tenant.id).first { it.key == "staff" }
        val admin = roles.visibleRoles(tenant.id).first { it.key == "admin" }
        TransactionTemplate(transactions).executeWithoutResult {
            em.createQuery("update Role r set r.scopes = :s where r.id = :id").setParameter("s", listOf("booking.read", "booking.update")).setParameter("id", staff.id).executeUpdate()
        }
        val assignment = TransactionTemplate(transactions).execute { RoleAssignment(null, membership.id!!, staff.id!!, null, kr.co.sandcorp.kit.core.clock.KitClock.now()).also { em.persist(it) } }
        assertEquals(setOf("booking.read"), scopes.delegated(listOf("booking.read", "student.*"), membership.id!!))
        assertEquals(setOf("booking.read", "booking.update"), scopes.ofMembership(membership.id!!))
        TransactionTemplate(transactions).executeWithoutResult { em.createQuery("delete from RoleAssignment a where a.id = :id").setParameter("id", assignment.id).executeUpdate() }
        assertEquals(emptySet<String>(), scopes.delegated(listOf("booking.read"), membership.id!!))
        assertTrue(admin.scopes.isNotEmpty())
    }

    @Test
    fun `비활성 멤버십은 스코프가 없다`() {
        val membership = tenants.addMembership(tenant.id, "kim", MembershipStatus.DISABLED)
        val owner = roles.visibleRoles(tenant.id).first { it.key == "owner" }
        TransactionTemplate(transactions).executeWithoutResult { em.persist(RoleAssignment(null, membership.id!!, owner.id!!, null, kr.co.sandcorp.kit.core.clock.KitClock.now())) }
        assertEquals(emptySet<String>(), scopes.ofMembership(membership.id!!))
    }

    @Test
    fun `거부마다 보안 기록 한 건 — 요구하면 던지고 업무가 롤백돼도 남는다`() {
        val kim = principal("kim", setOf("doc.read"))
        val error = runCatching {
            TenantRuntime.with(tenant) { AuditContexts.with(kim, "r1") { TransactionTemplate(transactions).executeWithoutResult { perm.require(kim, "doc.update") } } }
        }.exceptionOrNull()?.kitCause()
        assertTrue(error is InsufficientScope)
        val rows = jdbc.queryForList("select action, result from kit_audit_event where kind = 'security'")
        assertEquals(listOf(mapOf("action" to "doc.update", "result" to "denied")), rows)
    }

    @Test
    fun `스프링 시큐리티 PermissionEvaluator 가 같은 판단을 한다`() {
        registerOwnerRule()
        val evaluator = KitPermissionEvaluator(perm)
        val doc = Doc(Ulid.next(), "kim").also { it.tenantId = tenant.id }
        val kim = TestingAuthenticationToken(principal("kim", setOf("doc.*")), null)
        val lee = TestingAuthenticationToken(principal("lee", setOf("doc.*")), null)
        assertTrue(evaluator.hasPermission(kim, doc, "doc.update"))
        assertTrue(!evaluator.hasPermission(lee, doc, "doc.update"))
        assertTrue(evaluator.hasPermission(lee, doc, "doc.read"))
        assertTrue(!evaluator.hasPermission(TestingAuthenticationToken("anonymous", null), doc, "doc.read"))
    }

    @Test
    fun `ID 와 타입으로 묻는 PermissionEvaluator 도 객체 규칙과 테넌트를 본다`() {
        registerOwnerRule()
        val other = tenants.create("t2").ref()
        val mine = Doc(Ulid.next(), "kim").also { it.tenantId = tenant.id }
        val foreign = Doc(Ulid.next(), "kim").also { it.tenantId = other.id }
        TenantRuntime.with(tenant) { TransactionTemplate(transactions).executeWithoutResult { em.persist(mine) } }
        TenantRuntime.with(other) { TransactionTemplate(transactions).executeWithoutResult { em.persist(foreign) } }
        val evaluator = KitPermissionEvaluator(perm, targets = JpaTargetResolver(em))
        val kim = TestingAuthenticationToken(principal("kim", setOf("doc.*")), null)
        val lee = TestingAuthenticationToken(principal("lee", setOf("doc.*")), null)
        for (who in listOf(kim, lee)) {
            for (scope in listOf("doc.update", "doc.read")) {
                assertEquals(evaluator.hasPermission(who, mine, scope), evaluator.hasPermission(who, mine.id, "Doc", scope), "객체 방식과 ID 방식의 판정이 같다: $scope")
                assertEquals(evaluator.hasPermission(who, foreign, scope), evaluator.hasPermission(who, foreign.id, "Doc", scope), "다른 테넌트: $scope")
            }
        }
        assertTrue(evaluator.hasPermission(kim, mine.id, "Doc", "doc.update"))
        assertTrue(!evaluator.hasPermission(lee, mine.id, "Doc", "doc.update"), "객체 규칙")
        assertTrue(!evaluator.hasPermission(kim, foreign.id, "Doc", "doc.update"), "다른 테넌트의 객체")
        assertTrue(!evaluator.hasPermission(kim, "없는-id", "Doc", "doc.update"), "해석할 수 없는 대상은 거부")
        assertTrue(!evaluator.hasPermission(kim, mine.id, "없는타입", "doc.update"), "해석할 수 없는 타입은 거부")
        assertTrue(!KitPermissionEvaluator(perm).hasPermission(kim, mine.id, "Doc", "doc.read"), "해석기가 없으면 기본 거부")
    }

    @Test
    fun `owner 둘이 동시에 서로 강등하면 정확히 하나만 성공한다`() {
        repeat(5) { round ->
            listOf("kit_perm_roleassignment", "kit_core_membership").forEach { jdbc.update("delete from $it") }
            val owner = roles.visibleRoles(tenant.id).first { it.key == "owner" }
            val a = tenants.addMembership(tenant.id, "a$round")
            val b = tenants.addMembership(tenant.id, "b$round")
            TransactionTemplate(transactions).executeWithoutResult {
                em.persist(RoleAssignment(null, a.id!!, owner.id!!, null, kr.co.sandcorp.kit.core.clock.KitClock.now()))
                em.persist(RoleAssignment(null, b.id!!, owner.id!!, null, kr.co.sandcorp.kit.core.clock.KitClock.now()))
            }
            val pa = principal("a$round", setOf("*")).copy(membershipId = a.id)
            val pb = principal("b$round", setOf("*")).copy(membershipId = b.id)
            val start = CountDownLatch(1)
            val pool = Executors.newFixedThreadPool(2)
            val demote = { who: Principal, target: Long ->
                pool.submit<Boolean> {
                    start.await()
                    runCatching { TenantRuntime.with(tenant) { AuditContexts.with(who, "r") { roles.unassign(who, target, "owner") } } }.isSuccess
                }
            }
            val first = demote(pa, b.id!!)
            val second = demote(pb, a.id!!)
            start.countDown()
            val results = listOf(first.get(), second.get())
            pool.shutdown()
            assertEquals(1, results.count { it }, "round $round: $results")
            assertEquals(1L, jdbc.queryForObject("select count(*) from kit_perm_roleassignment", Long::class.java))
        }
    }
}
