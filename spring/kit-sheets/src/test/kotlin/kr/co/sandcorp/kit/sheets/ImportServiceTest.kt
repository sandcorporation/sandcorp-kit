package kr.co.sandcorp.kit.sheets

import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.errors.InsufficientScope
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import org.apache.poi.ss.usermodel.WorkbookFactory
import org.apache.poi.xssf.usermodel.XSSFWorkbook
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.TestFactory
import org.junit.jupiter.api.assertThrows
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest
import org.springframework.dao.DataIntegrityViolationException
import tools.jackson.databind.JsonNode
import java.io.ByteArrayOutputStream
import java.time.Duration
import java.time.Instant

/** 엑셀 가져오기 — 미리보기·확정·재검증·오류 파일·권한·보관(`spec/modules/sheets.md` 「가져오기」). */
@DataJpaTest
class ImportServiceTest : SheetsHarness() {
    private val phone1 = "010-0000-0001"
    private val phone2 = "010-0000-0002"
    private val phone3 = "010-0000-0003"

    private fun coords(job: ImportJob): Set<Triple<Int, String, String>> = job.errors.map { Triple((it["row"] as Number).toInt(), it["column"] as String, it["code"] as String) }.toSet()

    @Test
    fun `미리보기는 줄 오류를 내고 valid_only 확정은 정상 줄만 저장한다`() = world {
        course("수학 1반")
        flush()
        val content = xlsx(
            listOf(
                listOf("가상 1", "01000000001", "a@example.com", "수학 1반"),
                listOf(null, "01000000002", null, null), // 이름 빠짐
                listOf("가상 3", "010-abcd-0003", null, null), // 전화 오류
                listOf("가상 4", "01000000004", null, "없는 반"), // 참조 없음
                listOf("가상 5", "010-0000-0001", null, null), // 파일 안 중복
            ),
        )
        val job = service.upload(director, spec, "people.xlsx", content)
        assertEquals(ImportStatus.VALIDATED, job.status)
        assertEquals(Triple(5, 1, 4), Triple(job.total, job.valid, job.invalid))
        assertEquals(
            setOf(Triple(3, "이름", "required"), Triple(4, "연락처", "invalid_phone"), Triple(5, "수업", "not_found"), Triple(6, "연락처", "duplicate_in_file")),
            coords(job),
        )
        flush()
        assertEquals(emptyMap<String, Any>(), people())

        val done = service.commit(director, spec, job.id, "valid_only")
        assertEquals(ImportStatus.COMMITTED, done.status)
        flush()
        assertEquals(mapOf(phone1 to Triple("가상 1", "a@example.com", "수학 1반")), people())
        assertEquals(listOf("sheets.import.committed:${job.id}"), events)
        val stored = service.getJob(director, job.id)
        assertEquals("valid_only", stored.commitMode)
        assertEquals(null, stored.lockedUntil)
        assertEquals(job.fileHash, stored.committedHash)
    }

    @Test
    fun `all_or_nothing 은 오류 줄이 하나라도 있으면 0줄이고 작업은 validated 로 돌아온다`() = world {
        val content = xlsx(listOf(listOf("가상 1", "01000000001", null, null), listOf("가상 2", "123", null, null)))
        val job = service.upload(director, spec, "people.xlsx", content)
        val error = assertThrows<KitException> { service.commit(director, spec, job.id) }
        assertEquals("import_invalid", error.code)
        flush()
        assertEquals(emptyMap<String, Any>(), people())
        val again = service.getJob(director, job.id)
        assertEquals(ImportStatus.VALIDATED, again.status)
        assertEquals(null, again.lockedUntil)
        assertEquals(emptyList<String>(), events)
    }

    @Test
    fun `정상 파일은 all_or_nothing 으로 모두 저장하고 기존 행은 바뀐 값으로 갱신한다`() = world {
        person("옛 이름", phone1, email = "old@example.com")
        flush()
        val content = xlsx(listOf(listOf("새 이름", "01000000001", "new@example.com", null), listOf("가상 2", "01000000002", null, null)))
        val job = service.upload(director, spec, "people.xlsx", content)
        assertEquals(0, job.invalid)
        service.commit(director, spec, job.id)
        flush()
        assertEquals(mapOf(phone1 to Triple("새 이름", "new@example.com", null), phone2 to Triple("가상 2", "", null)), people())
    }

    @Test
    fun `미리보기 뒤 참조 대상이 지워지면 revalidation_failed 이고 되돌려 놓으면 다시 확정된다`() = world {
        val math = course("수학 1반")
        flush()
        val job = service.upload(director, spec, "people.xlsx", xlsx(listOf(listOf("가상 1", "01000000001", null, "수학 1반"))))
        assertEquals(0, job.invalid)
        em.createQuery("delete from TestCourse c where c.id = :id").setParameter("id", math.id).executeUpdate()
        em.clear()
        val error = assertThrows<KitException> { service.commit(director, spec, job.id) }
        assertEquals("revalidation_failed", error.code)
        val back = service.getJob(director, job.id)
        assertEquals(ImportStatus.VALIDATED, back.status)
        assertEquals(Triple(1, 0, 1), Triple(back.total, back.valid, back.invalid))
        assertEquals(setOf(Triple(2, "수업", "not_found")), coords(back))
        course("수학 1반")
        flush()
        service.commit(director, spec, job.id)
        flush()
        assertEquals(setOf(phone1), people().keys)
        assertEquals(ImportStatus.COMMITTED, service.getJob(director, job.id).status)
    }

    @Test
    fun `내보낸 파일을 그대로 가져오면 변경이 없다`() = world {
        val math = course("수학 1반")
        person("가상 1", phone1, "a@example.com", math)
        person("가상 2", phone2)
        flush()
        val file = SheetExport.export(spec, director.scopes, emptyMap())
        val job = service.upload(director, spec, "export.xlsx", file.bytes)
        assertEquals(Triple(2, 2, 0), Triple(job.total, job.valid, job.invalid))
        val before = people()
        service.commit(director, spec, job.id)
        flush()
        assertEquals(before, people())
    }

    @Test
    fun `쓰기 권한이 없는 올리기는 줄마다 forbidden 이고 남의 값·오류 파일은 보지 못한다`() = world {
        person("가상 1", phone1)
        flush()
        val content = xlsx(listOf(listOf("가상 1", "01000000001", "a@example.com", null), listOf("가상 2", "01000000002", null, null)))
        val teacher = principal("sheets.import", user = "teacher")
        val job = service.upload(teacher, spec, "people.xlsx", content)
        assertEquals(setOf(Triple(2, "연락처", "forbidden"), Triple(3, "연락처", "forbidden")), coords(job))
        // 올린 사람은 자기 값을 본다 — 단, 읽을 수 없는 이메일 열은 뺀다
        assertEquals("01000000001".let { "010-0000-0001" }, service.jobErrors(teacher, spec, job).first()["value"])
        val own = service.errorFile(teacher, spec, job.id)
        assertEquals(listOf("이름", "연락처", "수업", ERROR_HEADER), headers(own))
        // 원장은 읽을 수 있다
        val directorErrors = service.jobErrors(director, spec, job)
        assertTrue(directorErrors.all { it["value"] != "" })
        // 열람자(올리기 권한 없음)는 작업을 못 본다
        assertThrows<InsufficientScope> { service.getJob(principal("booking.read", user = "viewer"), job.id) }
        // 쓰기 권한 없는 다른 `sheets.import` 보유자는 값도 오류 파일도 못 본다
        val other = principal("sheets.import", user = "other")
        assertTrue(service.jobErrors(other, spec, service.getJob(other, job.id)).all { it["value"] == "" })
        assertThrows<InsufficientScope> { service.errorFile(other, spec, job.id) }
    }

    private fun headers(file: ByteArray): List<String> = WorkbookFactory.create(file.inputStream()).use { book ->
        book.getSheetAt(0).getRow(0).map { it.stringCellValue }
    }

    @Test
    fun `올리기 권한이 없으면 거부한다`() = world {
        assertThrows<InsufficientScope> { service.upload(principal("booking.read"), spec, "p.xlsx", xlsx(emptyList())) }
    }

    @Test
    fun `오류 파일은 원본에 오류 열을 더하고 수식은 글자로 둔다`() = world {
        val book = XSSFWorkbook()
        val sheet = book.createSheet("s")
        sheet.createRow(0).let { listOf("이름", "연락처", "이메일", "수업").forEachIndexed { i, h -> it.createCell(i).setCellValue(h) } }
        sheet.createRow(1).let {
            it.createCell(0).setCellValue("=1+1")
            it.createCell(1).setCellValue("01000000001")
        }
        sheet.createRow(2).let {
            it.createCell(0).setCellFormula("1+1") // 수식 칸은 읽지 않는다
            it.createCell(1).setCellValue("01000000002")
        }
        val content = ByteArrayOutputStream().also { book.write(it) }.toByteArray()
        val job = service.upload(director, spec, "f.xlsx", content)
        assertEquals(setOf(Triple(3, "이름", "invalid_type")), coords(job))
        val file = service.errorFile(director, spec, job.id)
        WorkbookFactory.create(file.inputStream()).use { out ->
            val rows = out.getSheetAt(0)
            assertEquals("=1+1", rows.getRow(1).getCell(0).stringCellValue)
            assertEquals(org.apache.poi.ss.usermodel.CellType.STRING, rows.getRow(1).getCell(0).cellType)
            assertEquals("이름: 수식은 읽지 않는다", rows.getRow(2).getCell(4).stringCellValue)
        }
    }

    @Test
    fun `다른 테넌트의 작업은 없는 것과 같다`() = world {
        val job = service.upload(director, spec, "p.xlsx", xlsx(listOf(listOf("가상 1", "01000000001", null, null))))
        flush()
        val other = tenants.create("other-${System.nanoTime()}", "다른").ref()
        TenantRuntime.with(other) {
            assertThrows<NotFound> { service.getJob(principal("sheets.import", user = "u1"), job.id) }
        }
    }

    @Test
    fun `보관 기간이 지난 작업은 원본을 지우고 확정 전이면 만료한다`() = world {
        val job = service.upload(director, spec, "p.xlsx", xlsx(listOf(listOf("가상 1", "01000000001", null, null))))
        flush()
        advanceMs(Duration.ofDays(8).toMillis())
        assertEquals(1, service.purgeExpired())
        val after = service.getJob(director, job.id)
        assertEquals(ImportStatus.EXPIRED, after.status)
        assertEquals(0, after.content.size)
        assertThrows<NotFound> { service.errorFile(director, spec, job.id) }
        assertThrows<KitException> { service.commit(director, spec, job.id) }.also { assertEquals("import_state", it.code) }
    }

    // --- 벡터: core/compat/transitions/importjob.json ---

    private val vector: JsonNode = Vectors.load("core/compat/transitions/importjob.json").root

    private fun World.ms(at: Instant?): Long? = at?.let { it.toEpochMilli() - start.toEpochMilli() }

    private fun World.at(ms: Long?): Instant? = ms?.let { start.plusMillis(it) }

    private fun World.seed(status: String, lockedMs: Long? = null, createdAt: Instant = start, fields: ImportJob.() -> Unit = {}): ImportJob =
        ImportJob(
            specKey = "people", content = "x".toByteArray(), createdBy = "u1", createdAt = createdAt, fileHash = "hash-$status-$lockedMs-${System.nanoTime()}",
            status = ImportStatus.valueOf(status.uppercase()), lockedUntil = at(lockedMs),
        ).also { it.fields(); em.persist(it); flush() }

    private fun <T> cases(key: String, run: World.(JsonNode) -> T): List<DynamicTest> =
        vector[key]!!.toList().map { case -> DynamicTest.dynamicTest(case["name"].asString()) { world { run(case) } } }

    @TestFactory
    fun `확정 잡기 임대`(): List<DynamicTest> = cases("claim") { case ->
        val job = seed(case["status"].asString(), case["locked_ms"]?.takeIf { !it.isNull }?.asLong())
        val got = linkedMapOf<String, Any?>()
        try {
            service.claim(job.id)
            got["claimed"] = true
        } catch (error: ImportState) {
            got["claimed"] = false
            got["error"] = error.code
        }
        val now = service.getJob(director, job.id)
        got["status"] = now.status.name.lowercase()
        got["locked_ms"] = ms(now.lockedUntil)
        val expect = Vectors.plain(case["expect"]) as Map<*, *>
        assertEquals(expect.mapValues { (_, v) -> (v as? Number)?.toLong() ?: v }, got.mapValues { (_, v) -> (v as? Number)?.toLong() ?: v })
        assertEquals(vector["commit_lease_ms"].asLong(), COMMIT_LEASE.toMillis())
    }

    @TestFactory
    fun `보관 만료`(): List<DynamicTest> = cases("purge") { case ->
        val old = start.minus(Duration.ofDays(DEFAULT_RETENTION_DAYS)).minusSeconds(1)
        val job = seed(case["status"].asString(), case["locked_ms"]?.takeIf { !it.isNull }?.asLong(), createdAt = old)
        val fresh = seed("validated", createdAt = start)
        val expect = case["expect"]
        assertEquals(if (expect["content_cleared"].asBoolean()) 1 else 0, service.purgeExpired())
        val after = service.getJob(director, job.id)
        assertEquals(expect["status"].asString(), after.status.name.lowercase())
        assertEquals(expect["content_cleared"].asBoolean(), after.content.isEmpty())
        assertEquals(expect["content_cleared"].asBoolean(), after.purgedAt != null)
        val kept = service.getJob(director, fresh.id)
        assertEquals(ImportStatus.VALIDATED, kept.status)
        assertEquals(1, kept.content.size)
    }

    private fun World.commitCode(spec: SheetSpec<TestPerson>, jobId: String): String? = try {
        service.commit(director, spec, jobId)
        null
    } catch (error: KitException) {
        error.code
    }

    private fun World.createSpec(): SheetSpec<TestPerson> = SheetSpec(
        spec.key, spec.listSpec, spec.columns, spec.title, keyFields = spec.keyFields, mode = SheetMode.CREATE, saveRow = spec.saveRow, writeScope = "",
    )

    private val one: List<List<Any?>> = listOf(listOf("가상 학생 21", "010-0000-0021", null, null))

    @TestFactory
    fun `확정 한 번의 끝`(): List<DynamicTest> = cases("commit") { case ->
        val create = createSpec()
        val job = service.upload(director, create, "s.xlsx", xlsx(one))
        assertEquals(ImportStatus.VALIDATED, job.status)
        when (case["before"].asString()) {
            "same_key_created" -> person("먼저 온 학생", "010-0000-0021")
            "save_raises" -> beforeSave = { error("저장 실패") }
            "same_file_committed" -> seed("committed", fields = { fileHash = job.fileHash; committedHash = job.fileHash })
        }
        flush()
        val code = try {
            service.commit(director, create, job.id)
            null
        } catch (error: KitException) {
            error.code
        } catch (error: IllegalStateException) {
            "RuntimeError"
        }
        val after = service.getJob(director, job.id)
        val expect = case["expect"]
        assertEquals(expect["error"].let { if (it == null || it.isNull) null else it.asString() }, code)
        assertEquals(expect["status"].asString(), after.status.name.lowercase())
        assertEquals(expect["committed"].asBoolean(), after.committedHash != null)
        assertEquals(expect["signals"].asInt(), events.size)
        assertEquals(expect["rows"].asInt(), saves)
        assertEquals(expect["locked"].asBoolean(), after.lockedUntil != null)
        assertEquals(expect["counts"].toList().map { it.asInt() }, listOf(after.total, after.valid, after.invalid))
    }

    @Test
    fun `재검증이 거부한 확정은 원인을 없애면 다시 확정된다`() = world {
        val create = createSpec()
        val job = service.upload(director, create, "s.xlsx", xlsx(one))
        person("먼저 온 학생", "010-0000-0021")
        flush()
        assertEquals("revalidation_failed", commitCode(create, job.id))
        em.createQuery("delete from TestPerson p where p.phone = :p").setParameter("p", "010-0000-0021").executeUpdate()
        em.clear()
        assertEquals(null, runCatching { service.commit(director, create, job.id) }.exceptionOrNull()?.let { (it as KitException).code })
        flush()
        assertEquals(1, events.size)
        assertEquals(setOf("010-0000-0021"), people().keys)
    }

    @TestFactory
    fun `늦은 확정은 임대가 끝나면 줄 저장까지 되돌린다`(): List<DynamicTest> = cases("late_commit") { case ->
        val create = createSpec()
        val job = service.upload(director, create, "s.xlsx", xlsx(one))
        val fault = case["fault"].asString()
        beforeSave = {
            advanceMs(case["advance_ms"].asLong())
            if (fault == "conflict") throw DataIntegrityViolationException("유일 제약")
            if (fault == "raises") error("저장 실패")
        }
        flush()
        val code = try {
            service.commit(director, create, job.id)
            null
        } catch (error: KitException) {
            error.code
        } catch (error: IllegalStateException) {
            "RuntimeError"
        }
        val after = service.getJob(director, job.id)
        val expect = case["expect"]
        assertEquals(expect["error"].let { if (it == null || it.isNull) null else it.asString() }, code, case["name"].asString())
        assertEquals(expect["status"].asString(), after.status.name.lowercase())
        assertEquals(expect["students"].asInt(), people().size)
        assertEquals(expect["signals"].asInt(), events.size)
        assertEquals(expect["locked_ms"]?.takeIf { !it.isNull }?.asLong(), ms(after.lockedUntil))
        if (code != null) { // 늦은 확정은 수·오류도 쓰지 않는다 — 다음 주인이 다시 잰다
            assertEquals(Triple(1, 1, 0), Triple(after.total, after.valid, after.invalid))
            assertEquals("", after.error)
            assertEquals(null, after.committedHash)
        }
    }

    @Test
    fun `보관 만료는 읽은 뒤 확정이 잡은 행을 덮지 않는다`() = world {
        val old = start.minus(Duration.ofDays(DEFAULT_RETENTION_DAYS)).minusSeconds(1)
        val job = seed("validated", createdAt = old)
        // purge 가 읽은 뒤 확정이 잡은 것과 같다 — 읽은 상태(validated)·표지(0)와 지금 행이 다르다
        em.createQuery("update ImportJob e set e.status = :s, e.lockedUntil = :l where e.id = :id")
            .setParameter("s", ImportStatus.COMMITTING).setParameter("l", start.plus(COMMIT_LEASE)).setParameter("id", job.id).executeUpdate()
        em.clear()
        assertEquals(0, service.purgeExpired())
        val after = service.getJob(director, job.id)
        val expect = vector["purge_race"]["expect"]
        assertEquals(expect["status"].asString(), after.status.name.lowercase())
        assertEquals(!expect["content_cleared"].asBoolean(), after.content.isNotEmpty())
        assertFalse(after.purgedAt != null)
    }
}
