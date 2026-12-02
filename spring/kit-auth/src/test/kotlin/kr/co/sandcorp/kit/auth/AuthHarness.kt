package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.auth.testing.TestKeys
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.schema.KitSchemaMigrator
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.jdbc.datasource.DataSourceTransactionManager
import org.springframework.jdbc.datasource.DriverManagerDataSource
import org.springframework.security.crypto.factory.PasswordEncoderFactories
import org.springframework.transaction.support.TransactionTemplate
import java.util.concurrent.atomic.AtomicInteger

/** 인가 서버 시험 틀 — 스프링 문맥 없이 H2 와 키트 이전(Flyway)만으로 서버를 세운다. */
class AuthHarness(settings: AuthSettings, cimd: () -> CimdFetcher? = { null }, active: (String) -> Boolean = { true }) {
    val ds = DriverManagerDataSource("jdbc:h2:mem:auth${counter.incrementAndGet()};DB_CLOSE_DELAY=-1", "sa", "")
    val jdbc = JdbcTemplate(ds)
    val tx = TransactionTemplate(DataSourceTransactionManager(ds))
    val secrets = AuthSecrets("test-server-secret", "test-key-encryption-key")
    val keys = SigningKeys(jdbc, tx, secrets)
    val grants = Grants(jdbc, tx)
    var current = settings
    val clients = Clients(jdbc, tx, { current }, PasswordEncoderFactories.createDelegatingPasswordEncoder(), cimd, grants)
    val server = OAuthServer(jdbc, tx, secrets, keys, grants, clients, { current }, object : AuthUsers { override fun isActive(userId: String) = active(userId) })
    val tenant: AuthTenant

    init {
        KitSchemaMigrator(ds).migrate()
        val id = Ulid.next()
        jdbc.update("INSERT INTO kit_core_tenant (id, slug, name, status, settings) VALUES (?, 'hanbit', '한빛', 'active', '{}')", id)
        tenant = AuthTenant(id, "hanbit")
        TestKeys.install(keys)
    }

    companion object {
        private val counter = AtomicInteger()
    }
}
