package kr.co.sandcorp.kit.perm

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.audit.AuditProperties
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.audit.AuditRuntime
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.schema.KitSchemaMigrator
import kr.co.sandcorp.kit.core.schema.KitSchemaOrdering
import kr.co.sandcorp.kit.core.schema.KitSchemaStep
import org.flywaydb.core.Flyway
import org.springframework.beans.factory.InitializingBean
import kr.co.sandcorp.kit.core.tenancy.TenantService
import org.springframework.boot.autoconfigure.SpringBootApplication
import org.springframework.context.ApplicationEventPublisher
import org.springframework.context.annotation.Bean
import org.springframework.transaction.PlatformTransactionManager
import javax.sql.DataSource

/** 권한 시험 설정 — 스타터 없이 키트 표(Flyway)·감사·권한 빈을 직접 건다. */
@SpringBootApplication
@org.springframework.boot.persistence.autoconfigure.EntityScan(basePackages = ["kr.co.sandcorp.kit"])
class PermTestApp {
    @Bean
    fun kitSchemaMigrator(dataSource: DataSource) = KitSchemaMigrator(dataSource)

    @Bean
    fun testappSchema(dataSource: DataSource, kit: KitSchemaMigrator) = DocSchema(dataSource)

    @Bean
    fun kitProperties() = KitProperties()

    @Bean
    fun auditProperties() = AuditProperties()

    @Bean
    fun auditRecorder(dataSource: DataSource, props: AuditProperties) = AuditRecorder(dataSource, props).also { AuditRuntime.recorder = it }

    @Bean
    fun permRules() = PermRules()

    @Bean
    fun perm(rules: PermRules, recorder: AuditRecorder) = Perm(rules, recorder)

    @Bean
    fun effectiveScopes(em: EntityManager) = EffectiveScopes(em)

    @Bean
    fun roles(em: EntityManager, transactions: PlatformTransactionManager, recorder: AuditRecorder, perm: Perm, events: ApplicationEventPublisher) =
        Roles(em, transactions, recorder, perm, events)

    @Bean
    fun tenantService(em: EntityManager, transactions: PlatformTransactionManager, props: KitProperties) = TenantService(em, transactions, props)

    companion object {
        @Bean
        @JvmStatic
        fun kitSchemaOrdering() = KitSchemaOrdering()
    }
}

class DocSchema(private val dataSource: DataSource) : KitSchemaStep, InitializingBean {
    override fun afterPropertiesSet() {
        Flyway.configure().dataSource(dataSource).locations("classpath:db/kit-testapp").table("testapp_flyway_history").baselineOnMigrate(true).baselineVersion("0").load().migrate()
    }
}
