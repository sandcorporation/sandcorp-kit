package kr.co.sandcorp.kit.sheets

import kr.co.sandcorp.kit.core.errors.InvalidFilter
import org.apache.poi.ss.usermodel.WorkbookFactory
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import org.springframework.boot.data.jpa.test.autoconfigure.DataJpaTest

/** 내보내기·양식(`spec/modules/sheets.md` 「내보내기」·「양식」). */
@DataJpaTest
class SheetExportTest : SheetsHarness() {
    private fun World.seed() {
        val math = course("수학 1반")
        person("나 학생", "01000000002", "b@example.com", math)
        person("가 학생", "01000000001", "=1+1")
        person("다 학생", "02-1234-5678")
        flush()
    }

    private fun text(bytes: ByteArray): List<List<String>> = WorkbookFactory.create(bytes.inputStream()).use { book ->
        book.getSheetAt(0).map { row -> (0 until row.lastCellNum).map { row.getCell(it)?.stringCellValue.orEmpty() } }
    }

    @Test
    fun `xlsx 는 목록 정렬 그대로 제목 줄 뒤에 쓰고 수식 같은 글자도 문자열 칸이다`() = world {
        seed()
        val file = SheetExport.export(spec, director.scopes, emptyMap())
        assertEquals("people.xlsx", file.fileName)
        assertEquals(
            listOf(
                listOf("이름", "연락처", "이메일", "수업"),
                listOf("가 학생", "010-0000-0001", "=1+1", ""),
                listOf("나 학생", "010-0000-0002", "b@example.com", "수학 1반"),
                listOf("다 학생", "02-1234-5678", "", ""),
            ),
            text(file.bytes),
        )
        assertEquals("수강생", WorkbookFactory.create(file.bytes.inputStream()).use { it.getSheetAt(0).sheetName })
    }

    @Test
    fun `csv 는 UTF-8 BOM 이고 수식 시작 글자 앞에 작은따옴표를 붙인다`() = world {
        seed()
        val file = SheetExport.export(spec, director.scopes, mapOf("format" to "csv", "sort" to "-name"))
        assertEquals("text/csv; charset=utf-8", file.contentType)
        val body = String(file.bytes, Charsets.UTF_8)
        assertTrue(body.startsWith("﻿이름,연락처,이메일,수업\r\n"))
        val lines = body.removePrefix("﻿").split("\r\n").filter { it.isNotEmpty() }
        assertEquals(listOf("다 학생,02-1234-5678,,", "나 학생,010-0000-0002,b@example.com,수학 1반", "가 학생,010-0000-0001,'=1+1,"), lines.drop(1))
    }

    @Test
    fun `cp949 로 못 쓰는 글자는 물음표가 된다`() = world {
        person("가 😀", "01000000001")
        flush()
        val file = SheetExport.export(spec, director.scopes, mapOf("format" to "csv", "encoding" to "cp949"))
        val body = String(file.bytes, java.nio.charset.Charset.forName("x-windows-949"))
        assertTrue(body.startsWith("이름,"))
        assertTrue(body.contains("가 ?,"))
    }

    @Test
    fun `읽을 수 없는 필드의 열은 빠진다`() = world {
        seed()
        val file = SheetExport.export(spec, setOf("sheets.import"), emptyMap())
        assertEquals(listOf("이름", "연락처", "수업"), text(file.bytes).first())
    }

    @Test
    fun `쪽·집계·모르는 인자와 모르는 형식은 invalid_filter`() = world {
        for (params in listOf(mapOf("page" to "1"), mapOf("group_by" to "name"), mapOf("format" to "pdf"), mapOf("encoding" to "ebcdic"), mapOf("zzz" to "1"))) {
            assertThrows<InvalidFilter>(params.toString()) { SheetExport.export(spec, director.scopes, params) }
        }
    }

    @Test
    fun `검색·필터를 걸러낸 줄만 내보낸다`() = world {
        seed()
        assertEquals(2, text(SheetExport.export(spec, director.scopes, mapOf("filter[name]" to "가 학생")).bytes).size)
        assertEquals(2, text(SheetExport.export(spec, director.scopes, mapOf("q" to "나")).bytes).size)
    }

    @Test
    fun `양식은 제목 줄과 예시 줄을 담는다`() = world {
        val rows = text(SheetExport.template(spec).bytes)
        assertEquals(listOf("이름", "연락처", "이메일", "수업"), rows[0])
        assertEquals(listOf("가상 학생 1", "010-0000-0001", "a@example.com", "수학 1반"), rows[1])
    }
}
