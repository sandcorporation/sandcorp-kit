package kr.co.sandcorp.kit.audit

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.EntityManager
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.Table
import kr.co.sandcorp.kit.core.listing.Secret
import kr.co.sandcorp.kit.core.schema.KitSchemaMigrator
import kr.co.sandcorp.kit.core.schema.KitSchemaOrdering
import kr.co.sandcorp.kit.core.schema.KitSchemaStep
import org.flywaydb.core.Flyway
import org.springframework.beans.factory.InitializingBean
import org.springframework.boot.autoconfigure.SpringBootApplication
import org.springframework.context.annotation.Bean
import javax.sql.DataSource

@Entity
@Table(name = "kit_testapp_note")
class Note(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(name = "tenant_id", length = 26) var tenantId: String? = null,
    @Column(length = 200, nullable = false) var title: String = "",
    @Column(length = 500, nullable = false) var body: String = "",
    @Secret @Column(length = 64, nullable = false) var token: String = "",
)

/** 감사 시험 설정 — 스타터 없이 키트 표(Flyway)·감사 빈을 직접 건다. */
@SpringBootApplication
@org.springframework.boot.persistence.autoconfigure.EntityScan(basePackages = ["kr.co.sandcorp.kit"])
class AuditTestApp {
    @Bean
    fun kitSchemaMigrator(dataSource: DataSource) = KitSchemaMigrator(dataSource)

    @Bean
    fun testappSchema(dataSource: DataSource, kit: KitSchemaMigrator) = NoteSchema(dataSource)

    @Bean
    fun auditProperties() = AuditProperties()

    @Bean
    fun auditRecorder(dataSource: DataSource, props: AuditProperties) = AuditRecorder(dataSource, props).also { AuditRuntime.recorder = it }

    @Bean
    fun auditTracking(em: EntityManager) = AuditTracking(em).also { AuditRuntime.tracking = it }

    @Bean
    fun auditHistory(em: EntityManager, tracking: AuditTracking) = AuditHistory(em, tracking)

    @Bean
    fun auditVerifier(em: EntityManager) = AuditVerifier(em)

    companion object {
        @Bean
        @JvmStatic
        fun kitSchemaOrdering() = KitSchemaOrdering()
    }
}

class NoteSchema(private val dataSource: DataSource) : KitSchemaStep, InitializingBean {
    override fun afterPropertiesSet() {
        Flyway.configure().dataSource(dataSource).locations("classpath:db/kit-testapp").table("testapp_flyway_history").baselineOnMigrate(true).baselineVersion("0").load().migrate()
    }
}
