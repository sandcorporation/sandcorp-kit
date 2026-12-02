package kr.co.sandcorp.kit.sheets

import org.apache.poi.xssf.usermodel.XSSFWorkbook
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.assertThrows
import java.io.ByteArrayOutputStream
import java.util.Random
import java.util.zip.Deflater
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/** 가져오기 자원 제한 — 파싱 전 거부(spec/modules/sheets.md 「자원 제한」). */
class SheetReaderLimitsTest {
    private val types = "<?xml version=\"1.0\" encoding=\"UTF-8\"?><Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\">" +
        "<Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/><Default Extension=\"xml\" ContentType=\"application/xml\"/>" +
        "<Override PartName=\"/xl/workbook.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml\"/>" +
        "<Override PartName=\"/xl/worksheets/sheet1.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml\"/></Types>"
    private val rels = "<?xml version=\"1.0\" encoding=\"UTF-8\"?><Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">" +
        "<Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" Target=\"xl/workbook.xml\"/></Relationships>"
    private val book = "<?xml version=\"1.0\" encoding=\"UTF-8\"?><workbook xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\" " +
        "xmlns:r=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships\"><sheets><sheet name=\"s\" sheetId=\"1\" r:id=\"rId1\"/></sheets></workbook>"
    private val bookRels = "<?xml version=\"1.0\" encoding=\"UTF-8\"?><Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">" +
        "<Relationship Id=\"rId1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet\" Target=\"worksheets/sheet1.xml\"/></Relationships>"

    /** 제목 줄 + [rows] 줄짜리 xlsx 를 손으로 짠다(POI 로 쓰면 5만 줄이 느리다). */
    private fun xlsx(rows: Int, dimension: Boolean = true): ByteArray {
        val body = (1..rows + 1).joinToString("") { n -> "<row r=\"$n\"><c r=\"A$n\" t=\"inlineStr\"><is><t>x$n</t></is></c></row>" }
        val dim = if (dimension) "<dimension ref=\"A1:A${rows + 1}\"/>" else ""
        val sheet = "<?xml version=\"1.0\" encoding=\"UTF-8\"?><worksheet xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\">$dim<sheetData>$body</sheetData></worksheet>"
        return zip(mapOf("[Content_Types].xml" to types, "_rels/.rels" to rels, "xl/workbook.xml" to book, "xl/_rels/workbook.xml.rels" to bookRels, "xl/worksheets/sheet1.xml" to sheet))
    }

    private fun zip(entries: Map<String, String>): ByteArray = ByteArrayOutputStream().also { out ->
        ZipOutputStream(out).use { zip -> entries.forEach { (name, text) -> zip.putNextEntry(ZipEntry(name)); zip.write(text.toByteArray()); zip.closeEntry() } }
    }.toByteArray()

    @Test
    fun `손으로 짠 파일도 읽는다`() {
        val sheet = SheetReader.read(xlsx(3), maxRows = 10, maxColumns = 5)
        assertEquals(listOf("x1"), sheet.headers)
        assertEquals(listOf(2, 3, 4), sheet.rows.map { it.first })
    }

    @Test
    fun `11MB 는 열기 전에 거부한다`() {
        assertThrows<FileTooLarge> { SheetReader.read(ByteArray(11 * 1024 * 1024).also { Random(1).nextBytes(it) }, maxRows = 10, maxColumns = 5) }
    }

    @Test
    fun `항목이 만 개를 넘는 압축 폭탄은 거부한다`() {
        val out = ByteArrayOutputStream()
        ZipOutputStream(out).use { zip -> for (n in 0..10_000) { zip.putNextEntry(ZipEntry("e/$n")); zip.closeEntry() } }
        assertThrows<FileTooLarge> { SheetReader.read(out.toByteArray(), maxRows = 10, maxColumns = 5) }
    }

    @Test
    fun `압축은 작지만 풀면 100MB 를 넘는 파일은 풀기 전에 거부한다`() {
        val out = ByteArrayOutputStream()
        ZipOutputStream(out).use { zip ->
            zip.setLevel(Deflater.BEST_SPEED)
            zip.putNextEntry(ZipEntry("xl/worksheets/sheet1.xml"))
            val chunk = ByteArray(1024 * 1024)
            repeat(101) { zip.write(chunk) }
            zip.closeEntry()
        }
        assertEquals(true, out.size() < 1024 * 1024)
        assertThrows<FileTooLarge> { SheetReader.read(out.toByteArray(), maxRows = 10, maxColumns = 5) }
    }

    @Test
    fun `5만 1줄은 선언된 크기로 거부한다`() {
        assertThrows<TooManyRows> { SheetReader.read(xlsx(50_001), maxRows = 50_000, maxColumns = 100) }
    }

    @Test
    fun `선언이 없어도 세다가 한도에서 끊는다`() {
        assertThrows<TooManyRows> { SheetReader.read(xlsx(11, dimension = false), maxRows = 10, maxColumns = 5) }
        assertEquals(10, SheetReader.read(xlsx(10, dimension = false), maxRows = 10, maxColumns = 5).rows.size)
    }

    @Test
    fun `열이 한도를 넘으면 거부한다`() {
        val out = ByteArrayOutputStream()
        XSSFWorkbook().use { wb ->
            wb.createSheet("s").createRow(0).let { row -> repeat(6) { row.createCell(it).setCellValue("c$it") } }
            wb.write(out)
        }
        assertThrows<TooManyRows> { SheetReader.read(out.toByteArray(), maxRows = 10, maxColumns = 5) }
    }

    @Test
    fun `시트가 둘이거나 xlsx 가 아니면 invalid_file`() {
        val out = ByteArrayOutputStream()
        XSSFWorkbook().use { wb ->
            wb.createSheet("하나")
            wb.createSheet("둘")
            wb.write(out)
        }
        assertEquals("invalid_file", assertThrows<InvalidFile> { SheetReader.read(out.toByteArray(), maxRows = 10, maxColumns = 5) }.code)
        assertEquals("invalid_file", assertThrows<InvalidFile> { SheetReader.read("not a zip".toByteArray(), maxRows = 10, maxColumns = 5) }.code)
        assertEquals("invalid_file", assertThrows<InvalidFile> { SheetReader.read(zip(mapOf("a.txt" to "x")), maxRows = 10, maxColumns = 5) }.code)
    }

    @Test
    fun `필수 열 제목이 없거나 겹치면 invalid_file 이고 fields 에 제목이 든다`() {
        val columns = listOf(Column("이름", "name", required = true), Column("연락처", "phone", ColumnType.PHONE))
        val error = assertThrows<InvalidFile> { SheetReader.headersOf(columns, listOf("연락처")) }
        assertEquals(mapOf("이름" to listOf("required")), error.fields)
        assertThrows<InvalidFile> { SheetReader.headersOf(columns, listOf("이름", "이름")) }
    }

    /** 데이터 줄에 셀 좌표 하나만 있는 파일(선언 크기 없음) — 좌표가 열 한도를 넘는다. */
    private fun xlsxCellAt(ref: String): ByteArray {
        val body = "<row r=\"1\"><c r=\"A1\" t=\"inlineStr\"><is><t>h</t></is></c></row><row r=\"2\"><c r=\"$ref\" t=\"inlineStr\"><is><t>x</t></is></c></row>"
        val sheet = "<?xml version=\"1.0\" encoding=\"UTF-8\"?><worksheet xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\"><sheetData>$body</sheetData></worksheet>"
        return zip(mapOf("[Content_Types].xml" to types, "_rels/.rels" to rels, "xl/workbook.xml" to book, "xl/_rels/workbook.xml.rels" to bookRels, "xl/worksheets/sheet1.xml" to sheet))
    }

    @Test
    fun `데이터 줄의 셀 좌표가 열 한도를 넘으면 선언이 없어도 그 자리에서 멈춘다`() {
        assertThrows<TooManyRows> { SheetReader.read(xlsxCellAt("F2"), maxRows = 10, maxColumns = 5) }
        assertEquals(1, SheetReader.read(xlsxCellAt("E2"), maxRows = 10, maxColumns = 5).rows.size)
    }

    @Test
    fun `극단 좌표도 큰 배열을 잡지 않고 거부한다`() {
        assertThrows<TooManyRows> { SheetReader.read(xlsxCellAt("ZZZZZZZ2"), maxRows = 10, maxColumns = 100) }
    }

    @Test
    fun `1904 날짜 체계에서 값 1 은 1904년 1월 2일이다`() {
        val book = XSSFWorkbook()
        book.ctWorkbook.workbookPr.date1904 = true
        val sheet = book.createSheet("s")
        sheet.createRow(0).createCell(0).setCellValue("날짜")
        val date = book.createCellStyle().also { it.dataFormat = book.creationHelper.createDataFormat().getFormat("yyyy-mm-dd") }
        sheet.createRow(1).createCell(0).also { it.setCellValue(1.0); it.cellStyle = date }
        val bytes = ByteArrayOutputStream().also { book.write(it) }.toByteArray()
        val value = SheetReader.read(bytes, maxRows = 10, maxColumns = 5).rows.single().second.single().value
        assertEquals(java.time.LocalDateTime.of(1904, 1, 2, 0, 0), value)
    }
}
