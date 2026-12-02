package kr.co.sandcorp.kit.core

import kr.co.sandcorp.kit.core.schema.kitMigrationLocations
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test
import java.nio.file.Files
import java.nio.file.Path

/** DB 별 이전 위치 — H2·PostgreSQL 은 `standard`(PostgreSQL 은 `postgresql` 더), MySQL·MariaDB 는 `mysql`. 모듈마다 두 위치의 파일 이름이 같다. */
class SchemaLocationsTest {
    private val root = "classpath:db/sandcorp-kit"

    @Test
    fun `제품 이름으로 이전 위치를 고른다`() {
        assertEquals(listOf("$root/standard"), kitMigrationLocations("H2"))
        assertEquals(listOf("$root/standard", "$root/postgresql"), kitMigrationLocations("PostgreSQL"))
        assertEquals(listOf("$root/mysql"), kitMigrationLocations("MySQL"))
        assertEquals(listOf("$root/mysql"), kitMigrationLocations("MariaDB"))
    }

    @Test
    fun `standard 와 mysql 은 모듈마다 같은 이름의 이전 파일을 둔다`() {
        val modules = Path.of("..").toAbsolutePath().normalize()
        val found = Files.list(modules).use { dirs -> dirs.filter { it.fileName.toString().startsWith("kit-") }.toList() }
        var checked = 0
        for (module in found) {
            val base = module.resolve("src/main/resources/db/sandcorp-kit")
            if (!Files.isDirectory(base)) continue
            fun names(kind: String) = Files.list(base.resolve(kind)).use { files -> files.map { it.fileName.toString() }.sorted().toList() }
            assertEquals(names("standard"), names("mysql"), "${module.fileName}: standard 와 mysql 의 이전 파일 이름")
            checked++
        }
        assertEquals(true, checked >= 8, "이전 파일이 있는 모듈 수: $checked")
    }
}
