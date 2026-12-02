package kr.co.sandcorp.kit.spring.boundary

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.PrincipalKind
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.Via
import kr.co.sandcorp.kit.perm.KitPermissionEvaluator
import kr.co.sandcorp.kit.perm.Role
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.security.access.PermissionEvaluator
import org.springframework.security.authentication.TestingAuthenticationToken
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate

/** ID·타입으로 묻는 `PermissionEvaluator` 가 객체 방식과 같은 판단(스코프 → 객체 규칙 → 테넌트)을 하고, 못 풀면 거부한다. */
class PermissionEvaluatorBoundaryTest : BoundaryHarness() {
    @Autowired lateinit var evaluator: PermissionEvaluator

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    private fun who(tenantId: String) = TestingAuthenticationToken(
        Principal("kit:session", "kim", PrincipalKind.USER, Via.WEB, userId = "kim", tenantId = tenantId, scopes = setOf("role.read"), display = "kim"), null,
    )

    @Test
    fun `스타터가 낸 평가기는 ID 방식도 객체 방식과 같은 판정이고 다른 테넌트와 못 푸는 대상은 거부한다`() {
        assertTrue(evaluator is KitPermissionEvaluator)
        val mine = tenants.create("eval-mine-${System.nanoTime()}", "내 학원").ref()
        val theirs = tenants.create("eval-theirs-${System.nanoTime()}", "남의 학원").ref()
        val role = Role(null, mine.id, "eval-${System.nanoTime()}", "시험 역할", listOf("role.read"), false)
        TransactionTemplate(transactions).executeWithoutResult { em.persist(role) }
        val id = role.id!!
        for ((tenant, expected) in listOf(mine.id to true, theirs.id to false)) {
            val auth = who(tenant)
            assertEquals(expected, evaluator.hasPermission(auth, role, "role.read"), "객체 방식 $tenant")
            assertEquals(expected, evaluator.hasPermission(auth, id, "Role", "role.read"), "ID 방식 $tenant")
        }
        assertFalse(evaluator.hasPermission(who(mine.id), 999_999L, "Role", "role.read"), "없는 행은 거부")
        assertFalse(evaluator.hasPermission(who(mine.id), id, "없는타입", "role.read"), "모르는 타입은 거부")
    }
}
