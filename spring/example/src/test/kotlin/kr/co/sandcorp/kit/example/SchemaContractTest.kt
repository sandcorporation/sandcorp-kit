package kr.co.sandcorp.kit.example

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.schema.KitSchemaMigrator
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.springframework.jdbc.datasource.DriverManagerDataSource
import tools.jackson.databind.JsonNode
import java.sql.Connection
import java.sql.DatabaseMetaData
import java.sql.Types

/**
 * 표 계약 — 키트 이전(Flyway) 이 만든 표가 Django 판 모델의 표(`spec/schema/tables.json`, Django 쪽 시험이 모델과 맞춘다)와
 * 표·열·종류·널 허용·기본 키·유일·외래키·색인이 같다.
 *
 * 비교 규칙(스냅숏 머리 주석): 종류는 `varchar(n)`·`int`·`bigint`·`bool`·`datetime`·`text`. Django 의 `json` 열은 DB 중립 `text`,
 * 고객 사용자 표를 가리키는 `ref` 열은 외래키 없는 문자열이다. 유일·색인·외래키는 이름이 아니라 열 묶음으로 본다.
 */
class SchemaContractTest {
    /** 아직 Spring 판이 없는 표 — 그 모듈의 티켓이 이 표에서 뺀다. */
    private val pending = mapOf(
        "kit_core_outbox" to "S05", "kit_core_workerheartbeat" to "S05",
        "kit_auth_" to "S03", "kit_mcp_" to "S04", "kit_notify_" to "S05", "kit_sheets_" to "S06", "kit_ai_" to "S07",
        "kit_documents_" to "범위 밖", "kit_jobs_" to "범위 밖", "kit_payments_" to "범위 밖", "kit_privacy_" to "범위 밖", "kit_storage_" to "범위 밖",
    )

    @Test
    fun `Spring 이전 파일의 표가 Django 표와 같다`() {
        val snapshot = Vectors.root.parent.resolve("schema/tables.json").let { Vectors.MAPPER.readTree(java.nio.file.Files.readString(it)) }["tables"]!!
        val ds = DriverManagerDataSource("jdbc:h2:mem:contract;DB_CLOSE_DELAY=-1", "sa", "")
        KitSchemaMigrator(ds).migrate()
        ds.connection.use { connection ->
            val meta = connection.metaData
            val ours = tables(meta)
            assertTrue(ours.isNotEmpty(), "키트 표가 없다")
            for (table in ours) {
                val expected = snapshot[table] ?: error("Django 판에 없는 표: $table")
                compare(connection, table, expected)
            }
            val missing = snapshot.propertyNames().asSequence().filter { it !in ours }.toList()
            val unexplained = missing.filter { name -> pending.keys.none { name == it || name.startsWith(it) } }
            assertEquals(emptyList<String>(), unexplained, "Spring 판에 없는데 이유도 없는 표")
        }
    }

    private fun JsonNode.items(): List<JsonNode> = (this as Iterable<JsonNode>).toList()

    private fun tables(meta: DatabaseMetaData): List<String> = meta.getTables(null, "PUBLIC", "KIT\\_%", arrayOf("TABLE")).use { rs ->
        generateSequence { if (rs.next()) rs.getString("TABLE_NAME").lowercase() else null }.filter { it != "kit_flyway_schema_history" }.toList()
    }

    private fun compare(connection: Connection, table: String, expected: JsonNode) {
        val meta = connection.metaData
        val name = table.uppercase()
        val columns = meta.getColumns(null, "PUBLIC", name, null).use { rs ->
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
        val pk = meta.getPrimaryKeys(null, "PUBLIC", name).use { rs -> generateSequence { if (rs.next()) rs.getString("COLUMN_NAME").lowercase() else null }.toList() }
        assertEquals(expected["primary_key"]!!.items().map { it.asString() }.sorted(), pk.sorted(), "$table: 기본 키")
        val unique = indexes(meta, name, unique = true).filter { it.sorted() != pk.sorted() }
        assertEquals(expected["unique"]!!.items().map { c -> c.items().map { it.asString() }.sorted() }.sortedBy { it.toString() }, unique.map { it.sorted() }.sortedBy { it.toString() }, "$table: 유일 제약")
        val foreign = meta.getImportedKeys(null, "PUBLIC", name).use { rs ->
            generateSequence { if (rs.next()) Triple(rs.getString("FK_NAME"), rs.getString("FKCOLUMN_NAME").lowercase(), rs.getString("PKTABLE_NAME").lowercase() to rs.getString("PKCOLUMN_NAME").lowercase()) else null }.toList()
        }.groupBy({ it.first }, { it.second to it.third })
        val ourFks = foreign.values.map { parts -> parts.map { it.first }.sorted() to parts.first().second.first }.map { "${it.first}→${it.second}" }.sorted()
        val wantFks = expected["foreign_keys"]!!.items().map { fk -> "${fk["columns"]!!.items().map { it.asString() }.sorted()}→${fk["table"]!!.asString()}" }.sorted()
        assertEquals(wantFks, ourFks, "$table: 외래키")
        val plain = indexes(meta, name, unique = false).map { it.sorted() }
        for (index in expected["indexes"]!!.items().map { c -> c.items().map { it.asString() }.sorted() }) assertTrue(index in plain, "$table: 색인 $index 이 없다")
    }

    /** 색인 하나의 열 묶음(기본 키 색인은 호출부에서 거른다). */
    private fun indexes(meta: DatabaseMetaData, table: String, unique: Boolean): List<List<String>> {
        val byName = linkedMapOf<String, MutableList<String>>()
        meta.getIndexInfo(null, "PUBLIC", table, unique, false).use { rs ->
            while (rs.next()) {
                val indexName = rs.getString("INDEX_NAME") ?: continue
                if (rs.getBoolean("NON_UNIQUE") == unique) continue
                byName.getOrPut(indexName) { mutableListOf() }.add(rs.getString("COLUMN_NAME").lowercase())
            }
        }
        return byName.values.toList()
    }

    private fun kind(type: Int, size: Int): String = when (type) {
        Types.VARCHAR -> if (size >= 1_000_000) "text" else "varchar($size)"
        Types.CLOB, Types.LONGVARCHAR -> "text"
        Types.INTEGER -> "int"
        Types.BIGINT -> "bigint"
        Types.BOOLEAN, Types.BIT -> "bool"
        Types.TIMESTAMP_WITH_TIMEZONE, Types.TIMESTAMP -> "datetime"
        else -> "other($type)"
    }
}
