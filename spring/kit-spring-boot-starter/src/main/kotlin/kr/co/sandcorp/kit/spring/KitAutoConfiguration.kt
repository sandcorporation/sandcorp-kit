package kr.co.sandcorp.kit.spring

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.events.EventCatalog
import kr.co.sandcorp.kit.core.events.EventDelivery
import kr.co.sandcorp.kit.core.events.KitSubscriberCollector
import kr.co.sandcorp.kit.core.events.SubscriberRegistry
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.ext.BindingAudit
import kr.co.sandcorp.kit.core.ext.KitRuntime
import kr.co.sandcorp.kit.core.ext.SlotBindings
import kr.co.sandcorp.kit.core.ext.SlotDenialRecorder
import kr.co.sandcorp.kit.core.ext.TenantBindings
import kr.co.sandcorp.kit.core.ext.TenantContext
import kr.co.sandcorp.kit.core.outbox.OUTBOX
import kr.co.sandcorp.kit.core.transitions.StateMachine
import kr.co.sandcorp.kit.core.ops.OpsDeclarations
import kr.co.sandcorp.kit.core.ops.OpsSettingsService
import kr.co.sandcorp.kit.core.ops.OpsWriteGuard
import kr.co.sandcorp.kit.core.outbound.Credential
import kr.co.sandcorp.kit.core.outbound.Limits
import kr.co.sandcorp.kit.core.outbound.Network
import kr.co.sandcorp.kit.core.outbound.ResolverPool
import kr.co.sandcorp.kit.core.outbound.Target
import kr.co.sandcorp.kit.core.outbound.Transmitter
import kr.co.sandcorp.kit.core.outbound.allowedOrigins
import kr.co.sandcorp.kit.core.outbound.configuredTransmitter
import kr.co.sandcorp.kit.core.outbound.publicTransmitter
import org.springframework.boot.autoconfigure.AutoConfiguration
import org.springframework.boot.autoconfigure.AutoConfigurationPackage
import org.springframework.boot.autoconfigure.condition.ConditionalOnMissingBean
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty
import org.springframework.boot.context.properties.EnableConfigurationProperties
import org.springframework.context.ApplicationContext
import org.springframework.context.ApplicationEventPublisher
import org.springframework.context.ApplicationListener
import org.springframework.context.event.ContextRefreshedEvent
import org.springframework.context.annotation.Bean
import org.springframework.transaction.PlatformTransactionManager
import kr.co.sandcorp.kit.audit.AuditHistory
import kr.co.sandcorp.kit.audit.AuditProperties
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.audit.AuditRuntime
import kr.co.sandcorp.kit.audit.AuditTracking
import kr.co.sandcorp.kit.audit.AuditVerifier
import kr.co.sandcorp.kit.core.errors.KitErrorAnswered
import kr.co.sandcorp.kit.core.errors.KitWorkerDenied
import kr.co.sandcorp.kit.core.schema.KitSchemaMigrator
import kr.co.sandcorp.kit.perm.EffectiveScopes
import kr.co.sandcorp.kit.perm.Perm
import kr.co.sandcorp.kit.perm.PermProperties
import kr.co.sandcorp.kit.perm.PermRules
import kr.co.sandcorp.kit.perm.Roles
import kr.co.sandcorp.kit.perm.declaredRoles
import org.springframework.context.event.EventListener
import kr.co.sandcorp.kit.core.tenancy.Scoped
import kr.co.sandcorp.kit.core.tenancy.TenantGuard
import kr.co.sandcorp.kit.core.tenancy.TenantModelCheck
import kr.co.sandcorp.kit.core.tenancy.TenantHolder
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.UnscopedAudit
import org.springframework.beans.factory.InitializingBean
import org.springframework.beans.factory.ObjectProvider
import org.springframework.beans.factory.SmartInitializingSingleton
import org.springframework.boot.hibernate.autoconfigure.HibernatePropertiesCustomizer
import kr.co.sandcorp.kit.core.schema.KitSchemaOrdering
import javax.sql.DataSource

/** 늦게 만들어지는 등록부를 지금 만들도록 읽는다(값은 쓰지 않는다). 각 모듈의 자동 구성이 시작 때 부른다. */
internal fun touchRegistries(@Suppress("UNUSED_PARAMETER") vararg registries: Any) {}

/** 키트 코어를 앱에 조립한다. 앱이 같은 형식의 빈을 내면 앱의 것이 이긴다. */
@AutoConfiguration(afterName = ["org.springframework.boot.jdbc.autoconfigure.DataSourceAutoConfiguration"])
@AutoConfigurationPackage(basePackages = ["kr.co.sandcorp.kit.core", "kr.co.sandcorp.kit.audit", "kr.co.sandcorp.kit.perm"]) // 키트 엔티티를 JPA 가 읽게 한다
@EnableConfigurationProperties(KitProperties::class, AuditProperties::class, PermProperties::class)
class KitAutoConfiguration {
    /** `sandcorp.kit.testing` 을 확장 상태에 싣는다 — 시험 도구(`KitTesting.isolated`·override)가 읽는다. */
    @Bean
    fun kitRuntimeTesting(props: KitProperties): InitializingBean = InitializingBean { KitRuntime.testing = props.testing }

    /** 앱이 모두 떠 모든 싱글톤이 초기화되면 확장 상태를 봉인한다 — 그 뒤의 Registry·Slot 등록은 [kr.co.sandcorp.kit.core.ext.RegistrySealed]. */
    @Bean
    fun kitRuntimeSeal(): ApplicationListener<ContextRefreshedEvent> = ApplicationListener {
        // 늦게 만들어지는 등록부(전이표 등록 표·Outbox 전이표)는 봉인 전에 만들어 둔다 — 봉인 뒤 첫 사용에서 만들면 요청마다 실패한다.
        touchRegistries(StateMachine.MACHINES, OUTBOX)
        KitRuntime.seal()
    }

    // --- 키트 표(Flyway) ---

    @Bean
    @ConditionalOnMissingBean
    @ConditionalOnProperty(prefix = "sandcorp.kit.schema", name = ["enabled"], havingValue = "true", matchIfMissing = true)
    fun kitSchemaMigrator(dataSource: DataSource): KitSchemaMigrator = KitSchemaMigrator(dataSource)

    // --- 감사 ---

    @Bean
    @ConditionalOnMissingBean
    fun auditRecorder(dataSource: DataSource, props: AuditProperties): AuditRecorder = AuditRecorder(dataSource, props).also { AuditRuntime.recorder = it }

    @Bean
    @ConditionalOnMissingBean
    fun auditTracking(em: EntityManager): AuditTracking = AuditTracking(em).also { AuditRuntime.tracking = it }

    @Bean
    @ConditionalOnMissingBean
    fun auditHistory(em: EntityManager, tracking: AuditTracking): AuditHistory = AuditHistory(em, tracking)

    @Bean
    @ConditionalOnMissingBean
    fun auditVerifier(em: EntityManager): AuditVerifier = AuditVerifier(em)

    /** 우회 조회(`Scoped.unscoped`)마다 감사 `core.unscoped` 1건. */
    @Bean
    @ConditionalOnMissingBean
    fun unscopedAudit(recorder: AuditRecorder): UnscopedAudit = UnscopedAudit { entity, reason -> recorder.recordChange("core.unscoped", entity, "", meta = mapOf("reason" to reason)) }

    /** 슬롯 해석 거부(`core.slot.denied`)를 보안 기록으로 — 비밀 없음. */
    @Bean
    @ConditionalOnMissingBean
    fun slotDenialRecorder(recorder: AuditRecorder, tenants: TenantService): SlotDenialRecorder = SlotDenialRecorder { reason, ref, tenantSlug, entrance ->
        recorder.recordSecurity(
            "core.slot.denied", reason,
            meta = mapOf("slot" to ref.slot, "adapter" to ref.adapter, "account" to ref.alias, "account_id" to ref.id, "entrance" to entrance),
            tenantId = tenantSlug?.let { tenants.bySlug(it)?.id },
        )
    }

    @Bean
    fun auditEventListeners(recorder: AuditRecorder, requestInfo: ObjectProvider<RequestInfo>): AuditEventListeners = AuditEventListeners(recorder, requestInfo.getIfAvailable { RequestInfo { null } })

    // --- 권한 ---

    @Bean
    @ConditionalOnMissingBean
    fun permRules(): PermRules = PermRules()

    @Bean
    @ConditionalOnMissingBean
    fun perm(rules: PermRules, recorder: AuditRecorder): Perm = Perm(rules, recorder)

    @Bean
    @ConditionalOnMissingBean
    fun effectiveScopes(em: EntityManager): EffectiveScopes = EffectiveScopes(em)

    @Bean
    @ConditionalOnMissingBean
    fun roles(em: EntityManager, transactions: PlatformTransactionManager, recorder: AuditRecorder, perm: Perm, events: ApplicationEventPublisher): Roles =
        Roles(em, transactions, recorder, perm, events)

    /** 선언한 전역 역할을 DB 로 옮긴다(시작 때). */
    @Bean
    fun kitRoleSync(roles: Roles, props: PermProperties): SmartInitializingSingleton = SmartInitializingSingleton { roles.syncGlobal(declaredRoles(props.roles)) }

    // --- 테넌트 ---

    @Bean
    @ConditionalOnMissingBean
    fun tenantService(em: EntityManager, transactions: PlatformTransactionManager, props: KitProperties): TenantService = TenantService(em, transactions, props)

    @Bean
    @ConditionalOnMissingBean(TenantContext::class)
    fun tenantContext(): TenantContext = TenantHolder()

    /** 문맥 모드(단일·다중)를 정하고 단일이면 기본 테넌트를 만들어 올린다. */
    @Bean
    fun kitTenantBootstrap(tenants: TenantService): SmartInitializingSingleton = SmartInitializingSingleton { tenants.configure() }

    /** 테넌트 모델의 컬렉션에 필터가 빠졌으면 시작을 막는다. */
    @Bean
    fun kitTenantModelCheck(em: EntityManager): SmartInitializingSingleton = SmartInitializingSingleton {
        val problems = TenantModelCheck.problems(em)
        if (problems.isNotEmpty()) throw kr.co.sandcorp.kit.core.errors.KitConfigError("테넌트 모델 점검 실패: ${problems.joinToString("; ")}")
    }

    /** 저장 때 테넌트·FK 대상을 검사한다(교차 테넌트 참조 거부). */
    @Bean
    fun kitTenantGuard(): HibernatePropertiesCustomizer = HibernatePropertiesCustomizer { it["hibernate.session_factory.interceptor"] = TenantGuard() }

    @Bean
    @ConditionalOnMissingBean
    fun scoped(em: EntityManager, audit: ObjectProvider<UnscopedAudit>): Scoped = Scoped(em, audit.getIfAvailable())

    @Bean
    @ConditionalOnMissingBean
    fun errorBoundary(events: ApplicationEventPublisher): ErrorBoundary = ErrorBoundary { events.publishEvent(it) }

    /** 테넌트 바인딩 저장·조회 — 해석기가 읽고(`TenantBindings`), 관리 길이 `bind()`·`unbind()` 로 쓴다. 변경은 감사 `core.slot_binding.changed`. */
    @Bean
    @ConditionalOnMissingBean(TenantBindings::class)
    fun slotBindings(
        em: EntityManager,
        transactions: PlatformTransactionManager,
        props: KitProperties,
        recorder: ObjectProvider<AuditRecorder>,
        resolver: ObjectProvider<KitSlotResolver>,
    ): SlotBindings = SlotBindings(
        em, transactions, props,
        BindingAudit { rowId, before, after, via, tenantId ->
            recorder.getIfAvailable()?.recordChange(
                "core.slot_binding.changed", "kit_core.SlotBinding", rowId, mapOf("binding" to (before to after)), mapOf("via" to via), tenantId,
            )
        },
    ) { resolver.getObject() }

    @Bean
    @ConditionalOnMissingBean
    fun kitSlotResolver(
        props: KitProperties,
        tenants: org.springframework.beans.factory.ObjectProvider<TenantContext>,
        bindings: org.springframework.beans.factory.ObjectProvider<TenantBindings>,
        denials: org.springframework.beans.factory.ObjectProvider<SlotDenialRecorder>,
    ): KitSlotResolver = KitSlotResolver(
        props, tenants.getIfAvailable { TenantContext.NONE }, bindings.getIfAvailable { TenantBindings.NONE }, denials.getIfAvailable { SlotDenialRecorder.NONE },
    )

    // --- 이벤트 구독 ---

    @Bean
    @ConditionalOnMissingBean
    fun eventCatalog(): EventCatalog = EventCatalog()

    @Bean
    @ConditionalOnMissingBean
    fun subscriberRegistry(catalog: EventCatalog): SubscriberRegistry = SubscriberRegistry(catalog)

    @Bean
    @ConditionalOnMissingBean
    fun kitSubscriberCollector(context: ApplicationContext, registry: SubscriberRegistry): KitSubscriberCollector = KitSubscriberCollector(context, registry)

    @Bean
    @ConditionalOnMissingBean
    fun eventDelivery(em: EntityManager, transactions: PlatformTransactionManager, props: KitProperties): EventDelivery =
        EventDelivery(em, transactions, props.events.replayDays)

    // --- 운영 설정 ---

    @Bean
    @ConditionalOnMissingBean
    fun opsDeclarations(): OpsDeclarations = OpsDeclarations()

    @Bean
    @ConditionalOnMissingBean
    fun opsSettingsService(
        em: EntityManager,
        transactions: PlatformTransactionManager,
        declarations: OpsDeclarations,
        tenants: org.springframework.beans.factory.ObjectProvider<TenantContext>,
        guard: org.springframework.beans.factory.ObjectProvider<OpsWriteGuard>,
        events: ApplicationEventPublisher,
    ): OpsSettingsService = OpsSettingsService(
        em, transactions, declarations, tenants.getIfAvailable { TenantContext.NONE }, guard.getIfAvailable { OpsWriteGuard.TRUSTED_ONLY }, events,
    )

    companion object {
        /** JPA·고객 Flyway 가 키트 이전을 기다리게 한다 — 빈 후처리기라 정적 팩터리여야 한다. */
        @Bean
        @JvmStatic
        fun kitSchemaOrdering(): KitSchemaOrdering = KitSchemaOrdering()
    }

    // --- 바깥 HTTP 관문 ---

    @Bean
    @ConditionalOnMissingBean
    fun outboundGate(props: KitProperties): OutboundGate {
        ResolverPool.configureShared(props.outbound.resolverThreads, props.outbound.resolverQueue)
        return OutboundGate(props)
    }
}

/** 설정의 허용 목록(`sandcorp.kit.outbound.allow`)을 단 전송기 발급소 — 바깥으로 나가는 HTTP 는 모두 여기서 받은 전송기를 거친다. */
class OutboundGate(private val props: KitProperties, private val network: Network = Network()) {
    private fun allow(): Set<String> = allowedOrigins(props.outbound.allow)

    fun public(limits: Limits = Limits.METADATA): Transmitter = publicTransmitter(limits, network)

    fun configured(
        name: String,
        origins: Collection<String>,
        limits: Limits,
        credentials: List<Credential> = emptyList(),
        bearerTo: Collection<Target> = emptyList(),
    ): Transmitter = configuredTransmitter(name, origins, limits, credentials, bearerTo, network, ::allow)
}

/** 요청 정보(경로·메서드) — 보안 기록의 `meta` 에 붙는다. 웹이 아니면 없다. */
fun interface RequestInfo {
    fun current(): Pair<String, String>?
}

/** 오류 경계·워커가 낸 사건을 감사의 보안 기록으로 잇는다. */
class AuditEventListeners(private val recorder: AuditRecorder, private val requestInfo: RequestInfo) {
    @EventListener
    fun answered(event: KitErrorAnswered) {
        val (path, method) = requestInfo.current() ?: ("" to "")
        recorder.onErrorAnswered(event.error, path, method)
    }

    @EventListener
    fun denied(event: KitWorkerDenied) = recorder.onWorkerDenied(event.error, event.source)
}
