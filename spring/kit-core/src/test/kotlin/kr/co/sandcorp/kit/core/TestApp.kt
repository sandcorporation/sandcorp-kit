package kr.co.sandcorp.kit.core

import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.schema.KitSchemaMigrator
import kr.co.sandcorp.kit.core.schema.KitSchemaOrdering
import kr.co.sandcorp.kit.core.schema.KitSchemaStep
import kr.co.sandcorp.kit.core.tenancy.TenantGuard
import kr.co.sandcorp.kit.core.tenancy.TenantService
import org.flywaydb.core.Flyway
import org.springframework.beans.factory.InitializingBean
import org.springframework.boot.autoconfigure.SpringBootApplication
import org.springframework.boot.hibernate.autoconfigure.HibernatePropertiesCustomizer
import org.springframework.context.annotation.Bean
import javax.sql.DataSource

/** `@DataJpaTest` 가 찾는 시험 설정 — 이 패키지 아래 시험 모델(`testapp`)을 엔티티로 읽는다. 스타터 없이 키트 표(Flyway)·테넌트 가드를 직접 건다. */
@SpringBootApplication
@org.springframework.boot.persistence.autoconfigure.EntityScan(basePackages = ["kr.co.sandcorp.kit"])
class TestApp {
    @Bean
    fun kitSchemaMigrator(dataSource: DataSource) = KitSchemaMigrator(dataSource)

    @Bean
    fun testappSchema(dataSource: DataSource, kit: KitSchemaMigrator) = TestappSchema(dataSource)

    @Bean
    fun tenantGuardCustomizer() = HibernatePropertiesCustomizer { it["hibernate.session_factory.interceptor"] = TenantGuard() }

    @Bean
    fun kitProperties() = KitProperties()

    @Bean
    fun tenantService(em: jakarta.persistence.EntityManager, transactions: org.springframework.transaction.PlatformTransactionManager, props: KitProperties) =
        TenantService(em, transactions, props)

    companion object {
        @Bean
        @JvmStatic
        fun kitSchemaOrdering() = KitSchemaOrdering()
    }
}

/** 시험 앱 표 — 고객 앱이 자기 Flyway 로 만드는 표의 모사. 키트 표 뒤에 돈다. */
class TestappSchema(private val dataSource: DataSource) : KitSchemaStep, InitializingBean {
    override fun afterPropertiesSet() {
        Flyway.configure().dataSource(dataSource).locations("classpath:db/kit-testapp").table("testapp_flyway_history").baselineOnMigrate(true).baselineVersion("0").load().migrate()
    }
}
