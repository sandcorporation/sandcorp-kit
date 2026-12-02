package kr.co.sandcorp.kit.notify

import kr.co.sandcorp.kit.audit.AuditProperties
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.audit.AuditRuntime
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.schema.KitSchemaMigrator
import kr.co.sandcorp.kit.core.schema.KitSchemaOrdering
import kr.co.sandcorp.kit.core.tenancy.TenantGuard
import kr.co.sandcorp.kit.core.tenancy.TenantService
import org.springframework.boot.autoconfigure.SpringBootApplication
import org.springframework.boot.hibernate.autoconfigure.HibernatePropertiesCustomizer
import org.springframework.context.annotation.Bean
import org.springframework.transaction.PlatformTransactionManager
import javax.sql.DataSource

/** 알림 시험 설정 — 스타터 없이 키트 표(Flyway)·감사·테넌트 가드를 직접 건다. */
@SpringBootApplication
@org.springframework.boot.persistence.autoconfigure.EntityScan(basePackages = ["kr.co.sandcorp.kit"])
class NotifyTestApp {
    @Bean
    fun kitSchemaMigrator(dataSource: DataSource) = KitSchemaMigrator(dataSource)

    @Bean
    fun kitProperties() = KitProperties().also { it.tenancy = "multi" }

    @Bean
    fun tenantGuardCustomizer() = HibernatePropertiesCustomizer { it["hibernate.session_factory.interceptor"] = TenantGuard() }

    @Bean
    fun auditProperties() = AuditProperties()

    @Bean
    fun auditRecorder(dataSource: DataSource, props: AuditProperties) = AuditRecorder(dataSource, props).also { AuditRuntime.recorder = it }

    @Bean
    fun tenantService(em: jakarta.persistence.EntityManager, transactions: PlatformTransactionManager, props: KitProperties) = TenantService(em, transactions, props)

    companion object {
        @Bean
        @JvmStatic
        fun kitSchemaOrdering() = KitSchemaOrdering()
    }
}
