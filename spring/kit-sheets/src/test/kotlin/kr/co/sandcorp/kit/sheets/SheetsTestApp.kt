package kr.co.sandcorp.kit.sheets

import jakarta.persistence.Column
import jakarta.persistence.Entity
import jakarta.persistence.GeneratedValue
import jakarta.persistence.GenerationType
import jakarta.persistence.Id
import jakarta.persistence.JoinColumn
import jakarta.persistence.ManyToOne
import jakarta.persistence.Table
import jakarta.persistence.UniqueConstraint
import kr.co.sandcorp.kit.audit.AuditProperties
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.audit.AuditRuntime
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.listing.ReadScope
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

@Entity
@Table(name = "sheets_course")
class TestCourse(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(length = 200, nullable = false) var name: String = "",
) : TenantScoped()

@Entity
@Table(name = "sheets_person", uniqueConstraints = [UniqueConstraint(name = "sheets_person_phone", columnNames = ["tenant_id", "phone"])])
class TestPerson(
    @Id @GeneratedValue(strategy = GenerationType.IDENTITY) var id: Long? = null,
    @Column(length = 200, nullable = false) var name: String = "",
    @Column(length = 32, nullable = false) var phone: String = "",
    @ReadScope("student.read_contact") @Column(length = 254, nullable = false) var email: String = "",
    @ManyToOne @JoinColumn(name = "course_id") var course: TestCourse? = null,
) : TenantScoped()

/** 시트 시험 설정 — 스타터 없이 키트 표(Flyway)·감사·테넌트 가드를 직접 건다. */
@SpringBootApplication
@org.springframework.boot.persistence.autoconfigure.EntityScan(basePackages = ["kr.co.sandcorp.kit"])
class SheetsTestApp {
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
