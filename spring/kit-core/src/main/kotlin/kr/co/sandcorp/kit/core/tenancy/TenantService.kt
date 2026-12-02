package kr.co.sandcorp.kit.core.tenancy

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.TenantForbidden
import kr.co.sandcorp.kit.core.errors.TenantMismatch
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ext.TenantContext
import kr.co.sandcorp.kit.core.ids.Ulid
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate

/** [TenantContext] 의 실체 — 정적 [TenantRuntime] 을 읽는다. */
class TenantHolder : TenantContext {
    override fun currentSlug(): String? = TenantRuntime.currentOrNull()?.slug

    override fun currentId(): String? = TenantRuntime.currentOrNull()?.id
}

/** 요청이 싣고 온 테넌트 후보와 로그인 사용자(`session`). 모두 생략할 수 있다. */
data class RequestFacts(val token: String? = null, val header: String? = null, val subdomain: String? = null, val session: String? = null)

/** 해석 결과 — 문맥 테넌트(없을 수 있다)와 세션 주체(로그인하지 않았으면 `null`). */
data class Resolved(val tenant: TenantRef?, val principal: Principal?)

/** 테넌트·멤버십 읽기·쓰기와 요청의 테넌트 문맥 해석. */
class TenantService(private val em: EntityManager, private val transactions: PlatformTransactionManager, private val props: KitProperties) {
    private fun <T> tx(block: () -> T): T = TransactionTemplate(transactions).execute { block() }!!

    fun bySlug(slug: String): Tenant? =
        em.createQuery("select t from Tenant t where t.slug = :slug", Tenant::class.java).setParameter("slug", slug).resultList.firstOrNull()

    fun byId(id: String): Tenant? = em.find(Tenant::class.java, id)

    fun create(slug: String, name: String = slug, status: String = TenantStatus.ACTIVE): Tenant = tx {
        if (slug.isBlank()) throw InvalidArgs("slug 가 비었다", fields = mapOf("slug" to listOf("required")))
        Tenant(Ulid.next(), slug, name, status).also { em.persist(it) }
    }

    /** 단일 모드의 기본 테넌트(slug `default`)를 만들고 문맥에 올린다. 다중이면 아무것도 하지 않는다. */
    fun configure(): TenantRef? {
        TenantRuntime.multi = props.multiTenant
        if (props.multiTenant) {
            TenantRuntime.defaultTenant = null
            return null
        }
        val tenant = bySlug(TenantRuntime.DEFAULT_SLUG) ?: create(TenantRuntime.DEFAULT_SLUG)
        return tenant.ref().also { TenantRuntime.defaultTenant = it }
    }

    fun membership(tenantId: String, userId: String): Membership? =
        em.createQuery("select m from Membership m where m.tenantId = :t and m.userId = :u", Membership::class.java)
            .setParameter("t", tenantId).setParameter("u", userId).resultList.firstOrNull()

    fun addMembership(tenantId: String, userId: String, status: String = MembershipStatus.ACTIVE): Membership = tx {
        Membership(null, tenantId, userId, status).also { em.persist(it) }
    }

    /**
     * 요청의 테넌트 후보(토큰·헤더·서브도메인)를 **모두** 모아 해석한다 — 값이 둘 이상이면 [TenantMismatch](먼저 잡힌 것을 쓰지 않는다).
     * 후보가 있는데 없는 테넌트·`suspended` 면 [TenantForbidden]. 세션 사용자는 문맥 테넌트의 `active` 멤버십이 있어야 한다
     * (단일: 멤버십이 없어도 되지만 있으면 `active`).
     */
    fun resolve(facts: RequestFacts): Resolved {
        val tenant: TenantRef? = if (props.multiTenant) {
            val slugs = listOfNotNull(facts.token, facts.header, facts.subdomain).filter { it.isNotEmpty() }.toSet()
            if (slugs.size > 1) throw TenantMismatch("테넌트 후보가 서로 다르다")
            slugs.firstOrNull()?.let { slug ->
                val found = bySlug(slug)
                if (found == null || found.status != TenantStatus.ACTIVE) throw TenantForbidden("테넌트를 쓸 수 없다")
                found.ref()
            }
        } else {
            TenantRuntime.defaultTenant
        }
        val user = facts.session ?: return Resolved(tenant, null)
        if (tenant == null) return Resolved(null, Principal(SESSION_ISSUER, user, PrincipalKind.USER, Via.WEB, userId = user, display = user))
        val membership = membership(tenant.id, user)
        if (membership != null && membership.status != MembershipStatus.ACTIVE) throw TenantForbidden("멤버십이 활성 상태가 아니다")
        if (membership == null && props.multiTenant) throw TenantForbidden("이 테넌트의 멤버십이 없다")
        return Resolved(tenant, Principal(SESSION_ISSUER, user, PrincipalKind.USER, Via.WEB, userId = user, tenantId = tenant.id, membershipId = membership?.id, display = user))
    }
}

/** 요청 호스트에서 서브도메인 후보를 뽑는다 — `<값>.<기준 도메인>` 꼴일 때만(포트·대소문자 무시). */
fun subdomainOf(host: String?, tenantDomain: String?): String? {
    if (host.isNullOrBlank() || tenantDomain.isNullOrBlank()) return null
    val name = host.substringBeforeLast(':').lowercase()
    val label = name.substringBefore('.')
    val rest = name.substringAfter('.', "")
    return if (rest == tenantDomain.lowercase() && label.isNotEmpty()) label else null
}
