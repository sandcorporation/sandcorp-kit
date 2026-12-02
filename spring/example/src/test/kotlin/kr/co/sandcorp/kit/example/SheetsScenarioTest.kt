package kr.co.sandcorp.kit.example

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.tenancy.TenantRef
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.example.booking.Course
import kr.co.sandcorp.kit.example.booking.Student
import kr.co.sandcorp.kit.perm.Role
import kr.co.sandcorp.kit.perm.RoleAssignment
import org.apache.poi.ss.usermodel.WorkbookFactory
import org.apache.poi.xssf.usermodel.XSSFWorkbook
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.Test
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.boot.test.context.SpringBootTest
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc
import org.springframework.http.MediaType
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.mock.web.MockMultipartFile
import org.springframework.test.web.servlet.MockMvc
import org.springframework.test.web.servlet.ResultActions
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.multipart
import org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath
import org.springframework.test.web.servlet.result.MockMvcResultMatchers.status
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import tools.jackson.databind.JsonNode
import tools.jackson.databind.json.JsonMapper
import java.io.ByteArrayOutputStream

/**
 * S06 시나리오(`spec/modules/sheets.md` 「데모 — 수강생 일괄 등록」) — 원장은 엑셀로 수강생을 일괄 등록하고, 강사는 올릴 수 있지만 줄마다 거절되며,
 * 열람자는 올릴 수 없다. 내보낸 파일을 그대로 올리면 변경이 없고, 오류 파일은 올린 사람과 쓰기 권한자만 받는다.
 */
@SpringBootTest
@AutoConfigureMockMvc
class SheetsScenarioTest {
    @Autowired lateinit var mvc: MockMvc

    @Autowired lateinit var em: EntityManager

    @Autowired lateinit var transactions: PlatformTransactionManager

    @Autowired lateinit var tenants: TenantService

    @Autowired lateinit var jdbc: JdbcTemplate

    private lateinit var hanbit: TenantRef
    private val mapper = JsonMapper.builder().build()
    private val xlsxType = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

    private fun tx(block: () -> Unit) = TransactionTemplate(transactions).executeWithoutResult { block() }

    private fun clean() {
        listOf("kit_sheets_importjob", "kit_audit_event", "kit_audit_chain_head", "booking_booking", "booking_student", "booking_course", "kit_perm_roleassignment", "kit_core_membership")
            .forEach { jdbc.update("delete from $it") }
        jdbc.update("delete from kit_perm_role where tenant_id is not null")
        jdbc.update("delete from kit_core_tenant where slug in ('sheets-hanbit','sheets-byeol')")
    }

    private fun member(tenant: TenantRef, user: String, role: String) {
        val membership = tenants.addMembership(tenant.id, user)
        tx {
            val found = em.createQuery("select r from Role r where r.key = :k and r.tenantId is null", Role::class.java).setParameter("k", role).singleResult
            em.persist(RoleAssignment(null, membership.id!!, found.id!!, null, KitClock.now()))
        }
    }

    @BeforeEach
    fun seed() {
        clean()
        hanbit = tenants.create("sheets-hanbit", "한빛 수학학원").ref()
        val byeol = tenants.create("sheets-byeol", "별 수학학원").ref()
        member(hanbit, "manager", "admin")
        member(hanbit, "teacher", "staff")
        member(hanbit, "reader", "viewer")
        member(byeol, "outsider", "admin")
        TenantRuntime.with(hanbit) { tx { em.persist(Course(name = "수학 1반")) } }
    }

    @AfterEach
    fun reset() {
        TenantRuntime.reset()
        clean()
    }

    private fun xlsx(vararg rows: List<Any?>, headers: List<String> = listOf("이름", "연락처", "이메일", "수업")): ByteArray {
        val book = XSSFWorkbook()
        val sheet = book.createSheet("s")
        (listOf(headers) + rows).forEachIndexed { r, values ->
            val row = sheet.createRow(r)
            values.forEachIndexed { c, v -> if (v != null) row.createCell(c).setCellValue(v.toString()) }
        }
        return ByteArrayOutputStream().also { book.write(it) }.toByteArray().also { book.close() }
    }

    private fun upload(user: String, content: ByteArray, tenant: String = "sheets-hanbit"): ResultActions =
        mvc.perform(multipart("/kit/sheets/specs/students/imports").file(MockMultipartFile("file", "students.xlsx", xlsxType, content)).header("X-Demo-User", user).header("X-Tenant", tenant))

    private fun commit(user: String, id: String, mode: String? = null, tenant: String = "sheets-hanbit"): ResultActions {
        val request = post("/kit/sheets/imports/$id/commit").header("X-Demo-User", user).header("X-Tenant", tenant).contentType(MediaType.APPLICATION_JSON)
        return mvc.perform(if (mode != null) request.content("""{"mode":"$mode"}""") else request.content("{}"))
    }

    private fun job(result: ResultActions): JsonNode = mapper.readTree(result.andReturn().response.contentAsString)

    private fun students(): Map<String, Triple<String, String, String?>> = TenantRuntime.with(hanbit) {
        TransactionTemplate(transactions).execute {
            em.createQuery("select s from Student s", Student::class.java).resultList.associate { it.phone to Triple(it.name, it.email, it.course?.name) }
        }
    }

    private fun welcomes(): Long = jdbc.queryForObject("select count(*) from welcome_log", Long::class.javaObjectType)!!

    private val sample = arrayOf(
        listOf("가상 학생 1", "01000000001", "s1@example.com", "수학 1반"),
        listOf(null, "01000000002", null, null),
        listOf("가상 학생 3", "010-0000-0003", null, "없는 반"),
        listOf("가상 학생 4", "01000000004", null, null),
    )

    @Test
    fun `원장이 올리면 미리보기가 오류 줄을 알려 주고 valid_only 확정은 정상 줄만 저장한다`() {
        val before = welcomes()
        val preview = job(upload("manager", xlsx(*sample)).andExpect(status().isCreated).andExpect(jsonPath("$.status").value("validated")))
        assertEquals(listOf(4, 2, 2), listOf("total", "valid", "invalid").map { preview[it].asInt() })
        val errors = preview["errors"].toList().map { Triple(it["row"].asInt(), it["column"].asString(), it["code"].asString()) }.toSet()
        assertEquals(setOf(Triple(3, "이름", "required"), Triple(4, "수업", "not_found")), errors)
        assertEquals(emptyMap<String, Any>(), students())

        val id = preview["id"].asString()
        commit("manager", id).andExpect(status().isBadRequest).andExpect(jsonPath("$.error").value("import_invalid"))
        commit("manager", id, "valid_only").andExpect(status().isOk).andExpect(jsonPath("$.status").value("committed")).andExpect(jsonPath("$.commit_mode").value("valid_only"))
        assertEquals(mapOf("010-0000-0001" to Triple("가상 학생 1", "s1@example.com", "수학 1반"), "010-0000-0004" to Triple("가상 학생 4", "", null)), students())
        assertEquals(before + 1, welcomes()) // sheets.import.committed 를 구독자가 한 번 받았다
        commit("manager", id, "valid_only").andExpect(status().isConflict).andExpect(jsonPath("$.error").value("import_state"))
        // 줄 저장의 감사 기록은 via=import, meta.import_job
        val audits = jdbc.queryForList("select via, meta from kit_audit_event where target_type = 'student'")
        assertTrue(audits.isNotEmpty() && audits.all { it["via"] == "import" && (it["meta"] as String).contains(id) }, audits.toString())
    }

    @Test
    fun `내보낸 파일을 그대로 올리면 변경이 없다`() {
        upload("manager", xlsx(sample[0], sample[3])).andExpect(status().isCreated).let { r -> commit("manager", job(r)["id"].asString()).andExpect(status().isOk) }
        val before = students()
        val export = mvc.perform(get("/api/students/export").header("X-Demo-User", "manager").header("X-Tenant", "sheets-hanbit")).andExpect(status().isOk).andReturn().response.contentAsByteArray
        val again = job(upload("manager", export).andExpect(status().isCreated))
        assertEquals(listOf(2, 2, 0), listOf("total", "valid", "invalid").map { again[it].asInt() })
        commit("manager", again["id"].asString()).andExpect(status().isOk)
        assertEquals(before, students())
    }

    @Test
    fun `강사는 올릴 수 있지만 줄마다 forbidden 이고 원장이 올린 작업은 값도 오류 파일도 못 본다`() {
        val own = job(upload("teacher", xlsx(sample[0], sample[3])).andExpect(status().isCreated))
        assertEquals(setOf("forbidden"), own["errors"].toList().map { it["code"].asString() }.toSet())
        // 자기 오류 파일 — 읽을 수 없는 연락처·이메일 열은 빠진다
        val file = mvc.perform(get("/kit/sheets/imports/${own["id"].asString()}/errors.xlsx").header("X-Demo-User", "teacher").header("X-Tenant", "sheets-hanbit"))
            .andExpect(status().isOk).andReturn().response.contentAsByteArray
        WorkbookFactory.create(file.inputStream()).use { book -> assertEquals(listOf("이름", "수업", "오류"), book.getSheetAt(0).getRow(0).map { it.stringCellValue }) }
        assertEquals(emptyMap<String, Any>(), students())
        // 원장이 올린 작업을 강사가 보면 값이 비고 오류 파일은 403
        val directors = job(upload("manager", xlsx(*sample)).andExpect(status().isCreated))
        val seen = job(mvc.perform(get("/kit/sheets/imports/${directors["id"].asString()}").header("X-Demo-User", "teacher").header("X-Tenant", "sheets-hanbit")).andExpect(status().isOk))
        assertTrue(seen["errors"].toList().all { it["value"].asString().isEmpty() })
        mvc.perform(get("/kit/sheets/imports/${directors["id"].asString()}/errors.xlsx").header("X-Demo-User", "teacher").header("X-Tenant", "sheets-hanbit"))
            .andExpect(status().isForbidden).andExpect(jsonPath("$.error").value("insufficient_scope"))
        // 열람자는 올리기도 남의 작업도 못 본다
        upload("reader", xlsx(sample[0])).andExpect(status().isForbidden)
        mvc.perform(get("/kit/sheets/imports/${directors["id"].asString()}").header("X-Demo-User", "reader").header("X-Tenant", "sheets-hanbit")).andExpect(status().isForbidden)
    }

    @Test
    fun `다른 학원의 작업은 없는 것과 같고 큰 파일과 틀린 파일은 거부한다`() {
        val made = job(upload("manager", xlsx(sample[0])).andExpect(status().isCreated))
        mvc.perform(get("/kit/sheets/imports/${made["id"].asString()}").header("X-Demo-User", "outsider").header("X-Tenant", "sheets-byeol")).andExpect(status().isNotFound)
        upload("manager", ByteArray(10 * 1024 * 1024 + 1)).andExpect(status().isContentTooLarge).andExpect(jsonPath("$.error").value("file_too_large"))
        upload("manager", "xlsx 가 아니다".toByteArray()).andExpect(status().isBadRequest).andExpect(jsonPath("$.error").value("invalid_file"))
        mvc.perform(post("/kit/sheets/specs/students/imports").header("X-Demo-User", "manager").header("X-Tenant", "sheets-hanbit").contentType(MediaType.MULTIPART_FORM_DATA))
            .andExpect(status().isBadRequest).andExpect(jsonPath("$.error").value("invalid_args"))
        mvc.perform(multipart("/kit/sheets/specs/nope/imports").file(MockMultipartFile("file", "s.xlsx", xlsxType, xlsx())).header("X-Demo-User", "manager").header("X-Tenant", "sheets-hanbit"))
            .andExpect(status().isNotFound)
    }

    @Test
    fun `양식과 예약 내보내기는 권한을 따른다`() {
        val template = mvc.perform(get("/api/students/template.xlsx").header("X-Demo-User", "manager").header("X-Tenant", "sheets-hanbit")).andExpect(status().isOk).andReturn().response.contentAsByteArray
        WorkbookFactory.create(template.inputStream()).use { book ->
            assertEquals(listOf("이름", "연락처", "이메일", "수업"), book.getSheetAt(0).getRow(0).map { it.stringCellValue })
            assertEquals("가상 학생 1", book.getSheetAt(0).getRow(1).getCell(0).stringCellValue)
        }
        mvc.perform(get("/api/students/template.xlsx").header("X-Demo-User", "teacher").header("X-Tenant", "sheets-hanbit")).andExpect(status().isForbidden)
        mvc.perform(get("/api/bookings/export").header("X-Demo-User", "reader").header("X-Tenant", "sheets-hanbit").param("format", "csv")).andExpect(status().isOk)
        mvc.perform(get("/api/bookings/export").header("X-Demo-User", "reader").header("X-Tenant", "sheets-hanbit").param("format", "pdf")).andExpect(status().isBadRequest).andExpect(jsonPath("$.error").value("invalid_filter"))
    }
}
