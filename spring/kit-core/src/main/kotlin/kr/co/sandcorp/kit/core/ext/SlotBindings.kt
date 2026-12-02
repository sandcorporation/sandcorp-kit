package kr.co.sandcorp.kit.core.ext

import jakarta.persistence.Column
import jakarta.persistence.EntityManager
import jakarta.persistence.Entity
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.LockModeType
import jakarta.persistence.Table
import jakarta.persistence.UniqueConstraint
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.AccountNotAllowed
import kr.co.sandcorp.kit.core.errors.InvalidBinding
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantScoped
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.time.Instant

/** (테넌트, 자리, 키) → (어댑터, 계정 별칭). 테넌트로 갈리는 모델이라 조회는 문맥 테넌트의 행만 낸다. */
@Entity
@Table(name = "kit_core_slotbinding", uniqueConstraints = [UniqueConstraint(name = "kit_core_slotbinding_key", columnNames = ["tenant_id", "slot", "key"])])
class SlotBinding(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(length = 100, nullable = false) var slot: String = "",
    @Column(name = "`key`", length = 64, nullable = false) var key: String = "",
    @Column(length = 64, nullable = false) var adapter: String = "",
    @Column(length = 64, nullable = false) var account: String = "",
    @Column(name = "updated_at", nullable = false) var updatedAt: Instant = Instant.EPOCH,
) : TenantScoped()

/** 바인딩 변경의 감사 이음매 — 감사 모듈(`kit-audit`)이 `core.slot_binding.changed` 를 남기는 구현을 낸다. 업무 트랜잭션 안에서 불린다. */
fun interface BindingAudit {
    fun record(rowId: Any?, before: String?, after: String?, via: String, tenantId: String)

    companion object {
        val NONE = BindingAudit { _, _, _, _, _ -> }
    }
}

/**
 * 테넌트 바인딩 저장 [bind]·[unbind] 와 해석이 읽는 조회 [find].
 *
 * 관리 명령·관리 화면·시험이 모두 [bind] 하나로 [SlotBinding] 을 바꾼다. 경계는 [KitSlotResolver.admitBinding](①–⑤, 생성 없이).
 * 사람의 입력이므로 거부는 설정 오류가 아니라 [InvalidBinding](400)·[AccountNotAllowed](403, 보안 기록)다.
 * [resolver] 는 해석기가 이 객체를 가지므로 늦게 받는다(순환).
 */
class SlotBindings(
    private val em: EntityManager,
    private val transactions: PlatformTransactionManager,
    private val props: KitProperties,
    private val audit: BindingAudit = BindingAudit.NONE,
    private val resolver: () -> KitSlotResolver,
) : TenantBindings {
    /** 문맥 테넌트의 그 자리·키 바인딩 — (어댑터, 별칭) 또는 없음. 해석([KitSlotResolver.resolve])이 부른다. */
    override fun find(slot: String, key: String, tenantSlug: String): Pair<String, String>? =
        em.createQuery("select b from SlotBinding b where b.slot = :slot and b.key = :key", SlotBinding::class.java)
            .setParameter("slot", slot).setParameter("key", key).resultList.firstOrNull()?.let { it.adapter to it.account }

    private fun slotNamed(name: String): KitSlot<*> = KitSlot.named(name) ?: throw InvalidBinding("모르는 자리 '$name'")

    private fun keyFor(slot: KitSlot<*>, key: String): String = if (slot.cardinality == Cardinality.KEYED) slot.keyOf(key.ifEmpty { null }) else ""

    /**
     * (테넌트, 자리, 키) → (어댑터, 계정 별칭). 같은 행이 있으면 바꾼다. 감사 `core.slot_binding.changed`.
     * 단일 테넌트에서는 해석이 테넌트 바인딩을 읽지 않으므로 [SingleTenantBinding](설정 오류) — 효과 없는 성공을 답하지 않는다.
     */
    fun bind(tenant: TenantRef, slot: String, key: String, adapter: String, account: String, via: String = "code"): SlotBinding {
        val target = slotNamed(slot)
        if (!props.multiTenant) {
            throw SingleTenantBinding("${target.name}: 단일 테넌트(tenancy=single)는 테넌트 바인딩을 읽지 않는다 — 설정 slots 로 바꾼다")
        }
        val k: String
        try {
            k = keyFor(target, key)
            resolver().admitBinding(target, k, adapter, account, tenant.slug)
        } catch (error: BindingNotAllowed) {
            throw AccountNotAllowed(error.message.orEmpty())
        } catch (error: SlotMisconfigured) {
            throw invalid(error)
        }
        return TenantRuntime.with(tenant) {
            TransactionTemplate(transactions).execute {
                val row = em.createQuery("select b from SlotBinding b where b.slot = :slot and b.key = :key", SlotBinding::class.java)
                    .setParameter("slot", target.name).setParameter("key", k).setLockMode(LockModeType.PESSIMISTIC_WRITE).resultList.firstOrNull()
                val before = row?.let { "${it.adapter}/${it.account}" }
                val saved = row ?: SlotBinding(slot = target.name, key = k).also { em.persist(it) }
                saved.adapter = adapter
                saved.account = account
                saved.updatedAt = KitClock.now()
                em.flush()
                audit.record(saved.id, before, "$adapter/$account", via, tenant.id)
                saved
            }
        }
    }

    /** 바인딩을 지운다(그 키는 설정 `slots` 로 떨어진다). 지웠으면 `true`. */
    fun unbind(tenant: TenantRef, slot: String, key: String = "", via: String = "code"): Boolean {
        val target = slotNamed(slot)
        val k = try {
            keyFor(target, key)
        } catch (error: SlotMisconfigured) {
            throw invalid(error)
        }
        return TenantRuntime.with(tenant) {
            TransactionTemplate(transactions).execute {
                val row = em.createQuery("select b from SlotBinding b where b.slot = :slot and b.key = :key", SlotBinding::class.java)
                    .setParameter("slot", target.name).setParameter("key", k).resultList.firstOrNull()
                if (row == null) {
                    false
                } else {
                    val rowId = row.id
                    em.remove(row)
                    em.flush()
                    audit.record(rowId, "${row.adapter}/${row.account}", null, via, tenant.id)
                    true
                }
            }
        }
    }

    /** 설정 오류 → `invalid_binding`, `fields={"adapter"|"account": [<원래 code>]}`. */
    private fun invalid(error: SlotMisconfigured): InvalidBinding {
        val code = error.javaClass.simpleName.replace(Regex("(?<!^)(?=[A-Z])"), "_").lowercase()
        val field = if (error is UnknownAccount) "account" else "adapter"
        return InvalidBinding(error.message.orEmpty(), fields = mapOf(field to listOf(code)))
    }
}
