package kr.co.sandcorp.kit.spring

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.events.EventCatalog
import kr.co.sandcorp.kit.core.events.EventDelivery
import kr.co.sandcorp.kit.core.events.KitSubscriberCollector
import kr.co.sandcorp.kit.core.events.SubscriberRegistry
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.ext.SlotDenialRecorder
import kr.co.sandcorp.kit.core.ext.TenantBindings
import kr.co.sandcorp.kit.core.ext.TenantContext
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
import org.springframework.boot.context.properties.EnableConfigurationProperties
import org.springframework.context.ApplicationContext
import org.springframework.context.ApplicationEventPublisher
import org.springframework.context.annotation.Bean
import org.springframework.transaction.PlatformTransactionManager

/** 키트 코어를 앱에 조립한다. 앱이 같은 형식의 빈을 내면 앱의 것이 이긴다. */
@AutoConfiguration
@AutoConfigurationPackage(basePackages = ["kr.co.sandcorp.kit.core"]) // 키트 엔티티(처리 표·운영 설정 표)를 JPA 가 읽게 한다
@EnableConfigurationProperties(KitProperties::class)
class KitAutoConfiguration {
    @Bean
    @ConditionalOnMissingBean
    fun errorBoundary(events: ApplicationEventPublisher): ErrorBoundary = ErrorBoundary { events.publishEvent(it) }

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
