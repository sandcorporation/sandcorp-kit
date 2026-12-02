package kr.co.sandcorp.kit.core.tenancy

import kr.co.sandcorp.kit.core.errors.NoTenantContext
import java.util.function.Supplier

/**
 * 테넌트 문맥(spec/modules/core.md 「테넌트 문맥」) — 스레드마다 하나.
 *
 * - 다중(`multi`): 문맥이 없으면 [NoTenantContext].
 * - 단일(`single`): 문맥이 없으면 기본 테넌트(slug `default`). 기본 테넌트는 시작 때 [TenantService.ensureDefault] 가 정한다.
 *
 * Hibernate 필터의 매개변수 해석기([CurrentTenantId])가 정적으로 읽어야 해서 JVM 에 하나다.
 */
object TenantRuntime {
    const val DEFAULT_SLUG = "default"

    @Volatile
    var multi: Boolean = false

    @Volatile
    var defaultTenant: TenantRef? = null

    private val current = ThreadLocal<TenantRef?>()

    fun currentOrNull(): TenantRef? = current.get() ?: if (multi) null else defaultTenant

    fun current(): TenantRef = currentOrNull() ?: throw NoTenantContext(
        if (multi) "테넌트 문맥이 없다 — TenantRuntime.with() 안에서 부른다" else "기본 테넌트가 준비되지 않았다",
    )

    fun <T> with(tenant: TenantRef, block: () -> T): T {
        val before = current.get()
        current.set(tenant)
        try {
            return block()
        } finally {
            if (before == null) current.remove() else current.set(before)
        }
    }

    /** 문맥 없이 블록을 돈다(시험·관리 도구). */
    fun <T> withNone(block: () -> T): T {
        val before = current.get()
        current.remove()
        try {
            return block()
        } finally {
            if (before != null) current.set(before)
        }
    }

    fun reset() {
        current.remove()
    }
}

/** Hibernate 필터 매개변수 해석기 — 필터가 걸릴 때마다 문맥 테넌트 id 를 읽는다(문맥이 없으면 [NoTenantContext]). */
class CurrentTenantId : Supplier<String> {
    override fun get(): String = TenantRuntime.current().id
}
