package kr.co.sandcorp.kit.core.schema

import org.flywaydb.core.Flyway
import org.springframework.beans.factory.InitializingBean
import org.springframework.beans.factory.config.BeanDefinition
import org.springframework.beans.factory.config.BeanFactoryPostProcessor
import org.springframework.beans.factory.config.ConfigurableListableBeanFactory
import javax.sql.DataSource

/** 키트 이전 파일 뿌리 — 고객 앱의 이전과 섞이지 않는다 — Flyway 기본 위치 `db/migration` 은 하위 폴더까지 읽으므로 그 밖에 둔다. */
const val KIT_MIGRATION_LOCATION = "classpath:db/sandcorp-kit"

/**
 * DB 별 이전 위치 — H2·PostgreSQL 은 `standard`(같은 SQL), PostgreSQL 은 `postgresql`(식 색인 등 그 DB 만의 것)을 더하고, MySQL·MariaDB 는 `mysql`(AUTO_INCREMENT·DATETIME(6)·백틱)이다.
 * 모듈 jar 마다 자기 파일을 이 아래에 낸다.
 */
fun kitMigrationLocations(product: String): List<String> = when {
    product.contains("mysql", ignoreCase = true) || product.contains("mariadb", ignoreCase = true) -> listOf("$KIT_MIGRATION_LOCATION/mysql")
    product.contains("postgres", ignoreCase = true) -> listOf("$KIT_MIGRATION_LOCATION/standard", "$KIT_MIGRATION_LOCATION/postgresql")
    else -> listOf("$KIT_MIGRATION_LOCATION/standard")
}

/** 키트 전용 이력 표 — 고객 앱의 `flyway_schema_history` 와 따로다. */
const val KIT_HISTORY_TABLE = "kit_flyway_schema_history"

/**
 * 키트 표를 만든다(Flyway). 시작 때, JPA 가 뜨기 전에 한 번 돈다 — [KitSchemaOrdering] 이 순서를 건다.
 *
 * 고객 앱의 Flyway 와 겹치지 않도록 위치·이력 표를 따로 쓰고, 고객 DB 에 이미 표가 있어도 기준선(baseline)을
 * 0 으로 두어 키트 이전 V1 부터 적용한다. `Flyway` 빈으로 내지 않는다(Boot 의 Flyway 자동 구성이 물러난다).
 */
class KitSchemaMigrator(
    private val dataSource: DataSource,
    private val locations: List<String>? = null,
    private val historyTable: String = KIT_HISTORY_TABLE,
) : InitializingBean {
    private fun locations(): List<String> = locations ?: kitMigrationLocations(dataSource.connection.use { it.metaData.databaseProductName })

    fun flyway(): Flyway = Flyway.configure()
        .dataSource(dataSource)
        .locations(*locations().toTypedArray())
        .table(historyTable)
        .baselineOnMigrate(true)
        .baselineVersion("0")
        .validateOnMigrate(true)
        .outOfOrder(true) // 모듈을 나중에 더해도(낮은 버전의 이전이 늦게 나타나도) 적용된다
        .cleanDisabled(true)
        .load()

    fun migrate() {
        flyway().migrate()
    }

    override fun afterPropertiesSet() = migrate()
}

/** 키트 표를 더 만드는 쪽(시험 앱 등)의 표지 — JPA 는 이 빈들이 끝난 뒤에 뜬다. */
interface KitSchemaStep

/**
 * JPA(EntityManagerFactory)와 고객 앱의 Flyway 가 키트 이전([KitSchemaMigrator]·[KitSchemaStep])을 기다리게 한다.
 * 고객 이전은 키트 표를 가리키는 외래키를 가질 수 있으므로 키트가 먼저다.
 */
class KitSchemaOrdering : BeanFactoryPostProcessor {
    override fun postProcessBeanFactory(beanFactory: ConfigurableListableBeanFactory) {
        val first = (
            beanFactory.getBeanNamesForType(KitSchemaMigrator::class.java, true, false) +
                beanFactory.getBeanNamesForType(KitSchemaStep::class.java, true, false)
            ).distinct()
        if (first.isEmpty()) return
        val later = beanFactory.getBeanNamesForType(jakarta.persistence.EntityManagerFactory::class.java, true, false).toList() +
            beanFactory.getBeanNamesForType(Flyway::class.java, true, false).toList()
        for (name in later) {
            val definition: BeanDefinition = beanFactory.getBeanDefinition(name)
            val depends = (definition.dependsOn.orEmpty().toSet() + first.filter { it != name }).toTypedArray()
            definition.setDependsOn(*depends)
        }
    }
}
