package kr.co.sandcorp.kit.core.tenancy

import jakarta.persistence.Column
import jakarta.persistence.Convert
import jakarta.persistence.Entity
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.Table
import jakarta.persistence.UniqueConstraint
import kr.co.sandcorp.kit.core.ops.JsonMapConverter

object TenantStatus {
    const val ACTIVE = "active"
    const val SUSPENDED = "suspended"
}

object MembershipStatus {
    const val INVITED = "invited"
    const val ACTIVE = "active"
    const val DISABLED = "disabled"
}

/** 테넌트 행의 주인이 있는 모델 — 교차 테넌트 참조 검사(`TenantGuard`)가 FK 대상의 테넌트를 읽는 길. 테넌트가 없으면(전역 행) `null`. */
interface TenantOwned {
    val ownerTenantId: String?
}

/** 테넌트 하나(`id` 는 ULID). 문맥에 싣는 최소 모양은 [TenantRef]. */
@Entity
@Table(name = "kit_core_tenant", uniqueConstraints = [UniqueConstraint(name = "kit_core_tenant_slug", columnNames = ["slug"])])
class Tenant(
    @Id @Column(length = 26) var id: String = "",
    @Column(length = 63, nullable = false) var slug: String = "",
    @Column(length = 200, nullable = false) var name: String = "",
    @Column(length = 16, nullable = false) var status: String = TenantStatus.ACTIVE,
    @Column(nullable = false, columnDefinition = "text") @Convert(converter = JsonMapConverter::class) var settings: Map<String, Any?> = emptyMap(),
) {
    fun ref(): TenantRef = TenantRef(id, slug)
}

/** 테넌트와 내부 사용자의 관계. 역할은 `kit-perm` 이 붙인다. [userId] 는 고객 사용자 표를 가리키는 문자열이다(외래키 없음). */
@Entity
@Table(name = "kit_core_membership", uniqueConstraints = [UniqueConstraint(name = "kit_core_membership_unique", columnNames = ["tenant_id", "user_id"])])
class Membership(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(name = "tenant_id", length = 26, nullable = false) var tenantId: String = "",
    @Column(name = "user_id", length = 64, nullable = false) var userId: String = "",
    @Column(length = 16, nullable = false) var status: String = MembershipStatus.INVITED,
) : TenantOwned {
    override val ownerTenantId: String get() = tenantId
}

/** 문맥 테넌트 — 요청·작업이 지금 일하는 테넌트. */
data class TenantRef(val id: String, val slug: String)
