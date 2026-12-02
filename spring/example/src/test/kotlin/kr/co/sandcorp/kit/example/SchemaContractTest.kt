package kr.co.sandcorp.kit.example

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.schema.KitSchemaMigrator
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.springframework.dao.DataIntegrityViolationException
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.jdbc.datasource.DriverManagerDataSource
import tools.jackson.databind.JsonNode
import java.sql.Connection
import java.sql.DatabaseMetaData
import java.sql.Types
import javax.sql.DataSource

/**
 * 표 계약 — 키트 이전(Flyway) 이 만든 표가 Django 판 모델의 표(`spec/schema/tables.json`, Django 쪽 시험이 모델과 맞춘다)와
 * 표·열·종류·널 허용·기본 키·유일·외래키·색인이 같다.
 *
 * 비교 규칙(스냅숏 머리 주석): 종류는 `varchar(n)`·`int`·`bigint`·`bool`·`datetime`·`text`. Django 의 `json` 열은 DB 중립 `text`,
 * 고객 사용자 표를 가리키는 `ref` 열은 외래키 없는 문자열이다. 유일·색인·외래키는 이름이 아니라 열 묶음으로 본다.
 * 식이 낀 유일 제약(`unique_expressions`)은 이름·열·식 자리로 대조하고 실제 중복 행으로도 확인한다(H2 는 식 색인이 없어 제외).
 *
 * 기본은 H2 메모리다. CI 의 PostgreSQL·MySQL 칸은 같은 시험을 실제 DB 로 돌린다 — 환경 변수 `KIT_TEST_DB`(`postgres`·`mysql`)·`KIT_TEST_DB_URL`·
 * `KIT_TEST_DB_USER`·`KIT_TEST_DB_PASSWORD`. `KIT_TEST_DB_RESET=1` 이면 시작 때 그 DB 의 모든 표를 지운다(시험용 빈 DB 에서만).
 */
class SchemaContractTest {
    /** 아직 Spring 판이 없는 표 — 그 모듈의 티켓이 이 표에서 뺀다. */
    private val pending = mapOf(
        "kit_documents_" to "범위 밖", "kit_jobs_" to "범위 밖", "kit_payments_" to "범위 밖", "kit_privacy_" to "범위 밖", "kit_storage_" to "범위 밖",
    )

    private val kind: String = (System.getenv("KIT_TEST_DB") ?: "h2").lowercase()

    private fun dataSource(): DataSource = when (kind) {
        "h2" -> DriverManagerDataSource("jdbc:h2:mem:contract;DB_CLOSE_DELAY=-1", "sa", "")
        "postgres", "mysql" -> DriverManagerDataSource(
            requireNotNull(System.getenv("KIT_TEST_DB_URL")) { "KIT_TEST_DB_URL 이 없다" }, System.getenv("KIT_TEST_DB_USER").orEmpty(), System.getenv("KIT_TEST_DB_PASSWORD").orEmpty(),
        )
        else -> error("KIT_TEST_DB 는 h2·postgres·mysql: $kind")
    }

    private val snapshot: JsonNode get() = Vectors.root.parent.resolve("schema/tables.json").let { Vectors.MAPPER.readTree(java.nio.file.Files.readString(it)) }["tables"]!!

    /** 시험용 빈 DB 를 만든다 — 모든 표를 지운다. */
    private fun reset(ds: DataSource) {
        if (System.getenv("KIT_TEST_DB_RESET") != "1") return
        val jdbc = JdbcTemplate(ds)
        when (kind) {
            "postgres" -> jdbc.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
            "mysql" -> ds.connection.use { connection -> // 외래키 검사를 끄는 것은 연결마다라 한 연결로 한다
                connection.createStatement().use { statement ->
                    statement.execute("SET FOREIGN_KEY_CHECKS = 0")
                    val names = statement.executeQuery("SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE()").use { rs ->
                        generateSequence { if (rs.next()) rs.getString(1) else null }.toList()
                    }
                    names.forEach { statement.execute("DROP TABLE `$it`") }
                    statement.execute("SET FOREIGN_KEY_CHECKS = 1")
                }
            }
        }
    }

    private fun migrated(): DataSource = dataSource().also { reset(it); KitSchemaMigrator(it).migrate() }

    @Test
    fun `Spring 이전 파일의 표가 Django 표와 같다`() {
        val snapshot = snapshot
        val ds = migrated()
        ds.connection.use { connection ->
            val ours = tables(connection)
            assertTrue(ours.isNotEmpty(), "키트 표가 없다")
            for ((table, actual) in ours) {
                val expected = snapshot[table] ?: error("Django 판에 없는 표: $table")
                compare(connection, table, actual, expected)
            }
            val missing = snapshot.propertyNames().asSequence().filter { it !in ours }.toList()
            val unexplained = missing.filter { name -> pending.keys.none { name == it || name.startsWith(it) } }
            assertEquals(emptyList<String>(), unexplained, "Spring 판에 없는데 이유도 없는 표")
        }
    }

    @Test
    fun `식이 낀 유일 제약은 이름·열·식 자리가 같고 실제 중복을 막는다`() {
        val snapshot = snapshot
        val ds = migrated()
        val expressions = snapshot.propertyNames().asSequence().flatMap { table -> snapshot[table]["unique_expressions"].items().map { table to it } }.toList()
        assertTrue(expressions.isNotEmpty(), "스냅숏에 식 제약이 없다 — Django 쪽 스냅숏이 식 제약을 버리는가")
        if (kind == "h2") return // H2 는 식 색인을 만들 수 없다 — `db/sandcorp-kit/standard` 에 없고 PostgreSQL(`postgresql/`)·MySQL(`mysql/`) 이전이 가진다
        ds.connection.use { connection ->
            for ((table, constraint) in expressions) {
                val entries = indexEntries(connection, table, unique = true)[constraint["name"].asString()] ?: error("$table: 식 유일 제약 ${constraint["name"].asString()} 이 없다")
                val plain = entries.filterNotNull()
                val wantColumns = constraint["columns"].items().map { it.asString() }
                assertEquals(wantColumns, plain.take(wantColumns.size), "$table.${constraint["name"].asString()}: 열")
                assertEquals(constraint["expressions"].asInt(), entries.count { it == null }, "$table.${constraint["name"].asString()}: 식 자리")
            }
        }
        providerKeyBehavior(ds)
    }

    /** `kit_notify_message_provider_id` — 같은 (테넌트, 어댑터, 계정) 의 같은 바깥 id 는 막고 빈 id·다른 계정은 막지 않는다. */
    private fun providerKeyBehavior(ds: DataSource) {
        val jdbc = JdbcTemplate(ds)
        val tenant = "T" + System.nanoTime().toString().takeLast(20)
        jdbc.update("INSERT INTO kit_core_tenant (id, slug, name, status, settings) VALUES (?, ?, 'x', 'active', '{}')", tenant, "s-$tenant")
        val keyColumn = if (kind == "mysql") "`key`" else "\"key\""
        jdbc.update(
            "INSERT INTO kit_notify_template (body, buttons, channel, fallback_template, kakao_status, kakao_template_code, $keyColumn, purpose, subject, tenant_id) VALUES ('b', '', 'sms', '', '', '', 'k', 'info', '', ?)",
            tenant,
        )
        val template = jdbc.queryForObject("SELECT id FROM kit_notify_template WHERE tenant_id = ?", Long::class.java, tenant)!!
        var n = 0
        fun message(account: String, provider: String) = jdbc.update(
            "INSERT INTO kit_notify_message (account_id, adapter, attempts, body, channel, created_at, due_at, error, idempotency_key, provider_id, recipient, related_id, related_type, status, subject, template_id, tenant_id, vars) " +
                "VALUES (?, 'solapi', 0, 'b', 'sms', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, '', ?, ?, '0100', '', '', 'queued', '', ?, ?, '{}')",
            account, "idem-${n++}", provider, template, tenant,
        )
        message("acc-1", "p-1")
        assertThrows(DataIntegrityViolationException::class.java) { message("acc-1", "p-1") } // 같은 계정의 같은 바깥 id
        message("acc-2", "p-1") // 다른 계정
        message("acc-1", "") // 빈 바깥 id 는 서로 걸리지 않는다
        message("acc-1", "")
        message("", "p-9") // 빈 계정도
        message("", "p-9")
    }

    private fun JsonNode.items(): List<JsonNode> = (this as Iterable<JsonNode>).toList()

    /** 키트 표 이름(소문자) → 이 DB 가 말하는 실제 이름. */
    private fun tables(connection: Connection): Map<String, String> {
        val meta = connection.metaData
        return meta.getTables(connection.catalog, connection.schema, "%", arrayOf("TABLE")).use { rs ->
            generateSequence { if (rs.next()) rs.getString("TABLE_NAME") else null }.toList()
        }.filter { it.lowercase().startsWith("kit_") && it.lowercase() != "kit_flyway_schema_history" }.associateBy { it.lowercase() }
    }

    private fun compare(connection: Connection, table: String, name: String, expected: JsonNode) {
        val meta = connection.metaData
        val columns = meta.getColumns(connection.catalog, connection.schema, name, null).use { rs ->
            generateSequence { if (rs.next()) Triple(rs.getString("COLUMN_NAME").lowercase(), kind(rs.getInt("DATA_TYPE"), rs.getInt("COLUMN_SIZE")), rs.getInt("NULLABLE") == DatabaseMetaData.columnNullable) else null }.toList()
        }
        val want = expected["columns"]!!
        assertEquals(want.propertyNames().asSequence().sorted().toList(), columns.map { it.first }.sorted(), "$table: 열 이름")
        for ((column, type, nullable) in columns) {
            val spec = want[column]!!
            assertEquals(spec["null"]!!.asBoolean(), nullable, "$table.$column: 널 허용")
            val wantType = spec["type"]!!.asString()
            val ok = when (wantType) {
                "json", "text" -> type == "text"
                "ref" -> type.startsWith("varchar(")
                else -> wantType == type
            }
            assertTrue(ok, "$table.$column: 종류 $wantType ≠ $type")
        }
        val pk = meta.getPrimaryKeys(connection.catalog, connection.schema, name).use { rs -> generateSequence { if (rs.next()) rs.getString("COLUMN_NAME").lowercase() else null }.toList() }
        assertEquals(expected["primary_key"]!!.items().map { it.asString() }.sorted(), pk.sorted(), "$table: 기본 키")
        val unique = indexEntries(connection, name, unique = true).values.filter { entries -> entries.none { it == null } }.map { it.filterNotNull() }.filter { it.sorted() != pk.sorted() }
        assertEquals(expected["unique"]!!.items().map { c -> c.items().map { it.asString() }.sorted() }.sortedBy { it.toString() }, unique.map { it.sorted() }.sortedBy { it.toString() }, "$table: 유일 제약")
        val foreign = meta.getImportedKeys(connection.catalog, connection.schema, name).use { rs ->
            generateSequence { if (rs.next()) Triple(rs.getString("FK_NAME"), rs.getString("FKCOLUMN_NAME").lowercase(), rs.getString("PKTABLE_NAME").lowercase() to rs.getString("PKCOLUMN_NAME").lowercase()) else null }.toList()
        }.groupBy({ it.first }, { it.second to it.third })
        val ourFks = foreign.values.map { parts -> parts.map { it.first }.sorted() to parts.first().second.first }.map { "${it.first}→${it.second}" }.sorted()
        val wantFks = expected["foreign_keys"]!!.items().map { fk -> "${fk["columns"]!!.items().map { it.asString() }.sorted()}→${fk["table"]!!.asString()}" }.sorted()
        assertEquals(wantFks, ourFks, "$table: 외래키")
        val plain = indexEntries(connection, name, unique = false).values.map { entries -> entries.filterNotNull().sorted() }
        for (index in expected["indexes"]!!.items().map { c -> c.items().map { it.asString() }.sorted() }) assertTrue(index in plain, "$table: 색인 $index 이 없다")
    }

    /** 색인 이름(소문자) → 순서대로의 열 이름(식 자리는 null). [unique] 가 참이면 유일 색인만, 거짓이면 유일이 아닌 것만. */
    private fun indexEntries(connection: Connection, table: String, unique: Boolean): Map<String, List<String?>> {
        val byName = linkedMapOf<String, MutableList<Pair<Int, String?>>>()
        connection.metaData.getIndexInfo(connection.catalog, connection.schema, table, unique, false).use { rs ->
            while (rs.next()) {
                val indexName = rs.getString("INDEX_NAME") ?: continue
                if (rs.getBoolean("NON_UNIQUE") == unique) continue
                byName.getOrPut(indexName.lowercase()) { mutableListOf() }.add(rs.getInt("ORDINAL_POSITION") to rs.getString("COLUMN_NAME")?.lowercase())
            }
        }
        val columns = connection.metaData.getColumns(connection.catalog, connection.schema, table, null).use { rs ->
            generateSequence { if (rs.next()) rs.getString("COLUMN_NAME").lowercase() else null }.toSet()
        }
        // 식 자리 — DB 에 따라 열 이름이 비어 있거나(MySQL) 식 문장이 들어 있다(PostgreSQL). 표의 열이 아니면 식이다.
        return byName.mapValues { (_, entries) -> entries.sortedBy { it.first }.map { entry -> entry.second?.takeIf { it in columns } } }
    }

    private fun kind(type: Int, size: Int): String = when (type) {
        Types.VARCHAR -> if (size >= 1_000_000) "text" else "varchar($size)"
        Types.CLOB, Types.LONGVARCHAR -> "text"
        Types.VARBINARY, Types.BINARY, Types.BLOB, Types.LONGVARBINARY -> "binary"
        Types.INTEGER -> "int"
        Types.BIGINT -> "bigint"
        Types.DECIMAL, Types.NUMERIC -> "decimal"
        Types.BOOLEAN, Types.BIT -> "bool"
        Types.TIMESTAMP_WITH_TIMEZONE, Types.TIMESTAMP -> "datetime"
        else -> "other($type)"
    }
}
