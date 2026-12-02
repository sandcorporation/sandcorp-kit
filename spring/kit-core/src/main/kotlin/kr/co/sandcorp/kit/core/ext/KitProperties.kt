package kr.co.sandcorp.kit.core.ext

import org.springframework.boot.context.properties.ConfigurationProperties

/** 계정 하나 — `id` 는 불변 바깥 계정 ID, `tenants` 는 slug 목록 또는 `"*"`(다중 테넌트의 per_tenant 자리는 필수). */
class AccountConfig(
    var id: String? = null,
    var options: Map<String, Any?> = emptyMap(),
    var tenants: Any? = null,
)

/** 바깥 HTTP 관문 설정(`sandcorp.kit.outbound.*`) — [allow] 는 사설 주소·http 를 허용할 정확한 출처들(설정에만). */
class OutboundProperties(
    var allow: List<String> = emptyList(),
    var resolverThreads: Int = 8,
    var resolverQueue: Int = 32,
)

/** 이벤트 구독 설정(`sandcorp.kit.events.*`) — [replayDays] 는 수신 기한. */
class EventsProperties(var replayDays: Int = 400)

/** `sandcorp.kit.schema` — 키트 표 이전(Flyway). 끄면 앱이 같은 표를 직접 만든다. */
class SchemaProperties(var enabled: Boolean = true)

/**
 * 키트 설정(`sandcorp.kit.*`) — Django 의 `SANDCORP_KIT` 에 해당한다.
 *
 * - `slots`: 자리 이름 → 바인딩. 단수는 어댑터 이름 또는 `{adapter, account}`, keyed 는 `{키: 위 값}`.
 * - `adapters`: 자리 이름 → 어댑터 이름 → 계정 별칭 → [AccountConfig].
 */
@ConfigurationProperties("sandcorp.kit")
class KitProperties {
    var demoMode: Boolean = false
    var demoLive: Boolean = false
    var allowFake: Boolean = false
    var testing: Boolean = false

    /** `single`(기본) 또는 `multi`. */
    var tenancy: String = "single"
    var slots: Map<String, Any?> = emptyMap()
    var adapters: Map<String, Map<String, Map<String, AccountConfig>>> = emptyMap()
    var outbound: OutboundProperties = OutboundProperties()
    var events: EventsProperties = EventsProperties()
    var schema: SchemaProperties = SchemaProperties()

    /** 서브도메인으로 테넌트를 고르는 기준 도메인(`<테넌트>.<기준>`). 비면 서브도메인을 보지 않는다. */
    var tenantDomain: String = ""

    val multiTenant: Boolean get() = tenancy == "multi"
}

/** 요청·작업의 문맥 테넌트 — 코어 테넌트 문맥(S02)이 구현한다. 단일 테넌트·문맥 없음은 `null`. */
interface TenantContext {
    fun currentSlug(): String?

    /** 테넌트 id(ULID). 운영 설정의 범위 키·감사의 `tenant_id` 가 이것이다. */
    fun currentId(): String?

    companion object {
        val NONE = object : TenantContext {
            override fun currentSlug(): String? = null

            override fun currentId(): String? = null
        }
    }
}

/** 테넌트별 바인딩 조회(`SlotBinding` 표, S02) — (어댑터, 별칭) 또는 없음. */
fun interface TenantBindings {
    fun find(slot: String, key: String, tenantSlug: String): Pair<String, String>?

    companion object {
        val NONE = TenantBindings { _, _, _ -> null }
    }
}

/** 보안 기록 `core.slot.denied` 훅 — 감사 모듈(S02)이 구현한다. */
fun interface SlotDenialRecorder {
    fun record(reason: String, ref: AccountRef, tenantSlug: String?, entrance: String)

    companion object {
        val NONE = SlotDenialRecorder { _, _, _, _ -> }
    }
}
