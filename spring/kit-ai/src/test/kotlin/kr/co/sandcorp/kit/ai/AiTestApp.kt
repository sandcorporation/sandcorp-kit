package kr.co.sandcorp.kit.ai

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.Table
import kr.co.sandcorp.kit.audit.AuditProperties
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.audit.AuditRuntime
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.schema.KitSchemaMigrator
import kr.co.sandcorp.kit.core.schema.KitSchemaOrdering
import kr.co.sandcorp.kit.core.tenancy.TenantGuard
import kr.co.sandcorp.kit.core.tenancy.TenantScoped
import kr.co.sandcorp.kit.core.tenancy.TenantService
import org.springframework.boot.autoconfigure.SpringBootApplication
import org.springframework.boot.hibernate.autoconfigure.HibernatePropertiesCustomizer
import org.springframework.context.annotation.Bean
import org.springframework.transaction.PlatformTransactionManager
import javax.sql.DataSource

/** 시험용 업무 행 — 승인 큐의 대상(문의). */
@Entity
@Table(name = "ai_inquiry")
class TestInquiry(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(length = 200, nullable = false) var subject: String = "",
    @Column(nullable = false, columnDefinition = "text") var body: String = "",
    @Column(length = 16, nullable = false) var status: String = "open",
    @Column(nullable = false) var version: Int = 1,
) : TenantScoped()

/** AI 시험 설정 — 스타터 없이 키트 표(Flyway)·감사·테넌트 가드를 직접 건다. */
@SpringBootApplication
@org.springframework.boot.persistence.autoconfigure.EntityScan(basePackages = ["kr.co.sandcorp.kit"])
class AiTestApp {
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
