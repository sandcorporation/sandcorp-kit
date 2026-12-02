package kr.co.sandcorp.kit.mcp

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.listing.CursorSigner
import kr.co.sandcorp.kit.core.listing.ListSpec
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertThrows
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.TestFactory
import org.springframework.beans.factory.annotation.Autowired

/** `mcp/2025-11-25/model-tools-fields.json` — 쓰기 필드·확인 미리보기는 필드 공개를 따른다(secret 은 쓰기 필드가 못 되고, 현재 값 `from` 은 읽을 수 있는 목록 필드만). */
class ModelToolsFieldsVectorsTest : McpHarness() {
    @Autowired lateinit var signer: CursorSigner

    @TestFactory
    fun `쓰기 필드 벡터`(): List<DynamicTest> {
        val vector = Vectors.load("mcp/2025-11-25/model-tools-fields.json")
        return vector.tests(setOf("list_fields", "write_fields", "scopes", "arguments")) { c ->
            @Suppress("UNCHECKED_CAST")
            fun strings(key: String) = (Vectors.plain(c[key]) as List<String>)
            val expect = c.expect
            fun build(): ModelToolset<Student> = ModelToolset(
                em, Student::class.java, ListSpec(em, Student::class.java, strings("list_fields")), mapOf("read" to "student.read", "write" to "student.update"), signer, transactions,
                writeFields = strings("write_fields"),
                update = { _, _, _ -> error("미리보기는 서비스를 부르지 않는다") },
                confirm = setOf("update"),
            )
            if (expect.get("registration_error").asBoolean()) {
                assertThrows(KitConfigError::class.java) { build() }
                return@tests
            }
            registry = ToolRegistry()
            jdbc.update("delete from kit_testapp_student")
            val tools = build().tools()
            tools.forEach(registry::register)
            var id = 0L
            TenantRuntime.with(hanbit) { tx { id = Student(name = "Student A", phone = "010-0000-0001", accessCodeHash = "h").also { em.persist(it) }.id!! } }
            @Suppress("UNCHECKED_CAST")
            val arguments = (Vectors.plain(c["arguments"]) as Map<String, Any?>) + ("id" to id)
            @Suppress("UNCHECKED_CAST")
            val scopes = (Vectors.plain(c["scopes"]) as List<String>).toTypedArray()
            check(jdbc.queryForObject("select count(*) from kit_testapp_student where tenant_id = ?", Long::class.java, hanbit.id) == 1L) { "학생 행이 hanbit 에 없다" }
            val message = call(server(), principal(*scopes), "update_student", arguments)
            @Suppress("UNCHECKED_CAST")
            val preview = (structured(message)["preview"] ?: error("미리보기가 없다: $message")) as Map<String, Any?>
            @Suppress("UNCHECKED_CAST")
            val wanted = Vectors.plain(expect.get("preview")) as Map<String, Any?>
            assertEquals(wanted["changes"], preview["changes"])
        }
    }
}
