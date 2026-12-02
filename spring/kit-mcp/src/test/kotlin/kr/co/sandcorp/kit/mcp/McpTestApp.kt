package kr.co.sandcorp.kit.mcp

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.Table
import kr.co.sandcorp.kit.audit.AuditProperties
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.audit.AuditRuntime
import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.listing.HmacCursorSigner
import kr.co.sandcorp.kit.core.listing.ReadScope
import kr.co.sandcorp.kit.core.listing.Secret
import kr.co.sandcorp.kit.core.schema.KitSchemaMigrator
import kr.co.sandcorp.kit.core.schema.KitSchemaOrdering
import kr.co.sandcorp.kit.core.schema.KitSchemaStep
import kr.co.sandcorp.kit.core.tenancy.TenantGuard
import kr.co.sandcorp.kit.core.tenancy.TenantScoped
import kr.co.sandcorp.kit.core.tenancy.TenantService
import org.flywaydb.core.Flyway
import org.springframework.beans.factory.InitializingBean
import org.springframework.boot.autoconfigure.SpringBootApplication
import org.springframework.boot.hibernate.autoconfigure.HibernatePropertiesCustomizer
import org.springframework.context.annotation.Bean
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.transaction.PlatformTransactionManager
import javax.sql.DataSource

/** 시험 모델 — 연락처는 읽기 스코프가 있고 접근 코드 해시는 비밀. */
@Entity
@Table(name = "kit_testapp_student")
class Student(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(length = 100, nullable = false) var name: String = "",
    @ReadScope("student.read_contact") @Column(length = 32, nullable = false) var phone: String = "",
    @Secret @Column(name = "access_code_hash", length = 64, nullable = false) var accessCodeHash: String = "",
) : TenantScoped()

/** mcp 시험 설정 — 스타터 없이 키트 표(Flyway)·감사·확인 토큰·서버를 직접 건다. */
@SpringBootApplication
@org.springframework.boot.persistence.autoconfigure.EntityScan(basePackages = ["kr.co.sandcorp.kit"])
class McpTestApp {
    @Bean
    fun kitSchemaMigrator(dataSource: DataSource) = KitSchemaMigrator(dataSource)

    @Bean
    fun testappSchema(dataSource: DataSource, kit: KitSchemaMigrator) = StudentSchema(dataSource)

    @Bean
    fun kitProperties() = KitProperties()

    @Bean
    fun tenantGuardCustomizer() = HibernatePropertiesCustomizer { it["hibernate.session_factory.interceptor"] = TenantGuard() }

    @Bean
    fun auditProperties() = AuditProperties()

    @Bean
    fun auditRecorder(dataSource: DataSource, props: AuditProperties) = AuditRecorder(dataSource, props).also { AuditRuntime.recorder = it }

    @Bean
    fun tenantService(em: jakarta.persistence.EntityManager, transactions: PlatformTransactionManager, props: KitProperties) = TenantService(em, transactions, props)

    @Bean
    fun errorBoundary() = ErrorBoundary { alerts += it }

    @Bean
    fun confirmTokens(jdbc: JdbcTemplate, transactions: PlatformTransactionManager, recorder: AuditRecorder) = ConfirmTokens(jdbc, transactions, "test-secret", recorder)

    @Bean
    fun cursorSigner() = HmacCursorSigner("test-secret")

    companion object {
        /** 운영 알림 사건(`KitOpsAlert`)이 쌓인다. */
        val alerts = java.util.concurrent.CopyOnWriteArrayList<Any>()

        @Bean
        @JvmStatic
        fun kitSchemaOrdering() = KitSchemaOrdering()
    }
}

class StudentSchema(private val dataSource: DataSource) : KitSchemaStep, InitializingBean {
    override fun afterPropertiesSet() {
        Flyway.configure().dataSource(dataSource).locations("classpath:db/kit-testapp").table("testapp_flyway_history").baselineOnMigrate(true).baselineVersion("0").load().migrate()
    }
}
