package kr.co.sandcorp.kit.sheets

import kr.co.sandcorp.kit.conformance.Vectors
import org.apache.poi.ss.usermodel.CellType
import org.apache.poi.ss.usermodel.DateUtil
import org.apache.poi.ss.usermodel.WorkbookFactory
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.DynamicTest
import org.junit.jupiter.api.TestFactory
import tools.jackson.databind.JsonNode
import java.io.ByteArrayOutputStream
import java.math.BigDecimal
import java.nio.file.Files
import java.time.Instant
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter

/** `sheets/export-cells`·`import-cells`·`import-files` — 칸 규칙·수식 방지·오류 좌표(Django 판과 같은 벡터). */
class SheetVectorsTest {
    private val seoul = ZoneId.of("Asia/Seoul")

    private fun column(case: tools.jackson.databind.JsonNode, required: Boolean = false): Column = Column(
        "x", "x", case["type"]!!.asString(), required = required,
        choices = case["choices"]?.properties()?.associate { it.key to it.value.asString() }.orEmpty(),
    )

    private fun storedOf(type: String, value: Any?): Any? = when {
        value == null -> null
        type == "datetime" -> Instant.parse(value as String)
        value is Long -> value.toInt()
        else -> value
    }

    @TestFactory
    fun `내보내기 칸`(): List<DynamicTest> = Vectors.load("sheets/export-cells.json").tests(setOf("type", "value", "choices")) { case ->
        val column = column(case.node)
        val stored = storedOf(column.type, Vectors.plain(case["value"]))
        val expect = case.expect
        assertEquals(expect["csv"].asString(), Cells.csvText(column, stored, seoul))
        val out = ByteArrayOutputStream()
        SheetExport.writeXlsx("t", seoul, listOf(column), sequenceOf(listOf(stored)), out)
        val cell = WorkbookFactory.create(out.toByteArray().inputStream()).use { book -> book.getSheetAt(0).getRow(1)?.getCell(0)?.let { read(it) } }
        val kind = expect["xlsx"]["kind"].asString()
        assertEquals(kind, cell?.first ?: "empty", case.name)
        assertEquals(expect["xlsx"]["text"].asString(), cell?.second ?: "", case.name)
    }

    private fun read(cell: org.apache.poi.ss.usermodel.Cell): Pair<String, String> = when (cell.cellType) {
        CellType.STRING -> "string" to cell.stringCellValue
        CellType.NUMERIC ->
            if (DateUtil.isCellDateFormatted(cell)) "datetime" to cell.localDateTimeCellValue.format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm"))
            else "number" to BigDecimal.valueOf(cell.numericCellValue).stripTrailingZeros().toPlainString()
        CellType.FORMULA -> "formula" to cell.cellFormula
        else -> "empty" to ""
    }

    private fun rawOf(node: JsonNode): Any? = when {
        node.isString -> node.asString()
        node.isIntegralNumber -> BigDecimal.valueOf(node.asLong())
        node.isNumber -> BigDecimal(node.asDouble().toString())
        else -> null
    }

    @TestFactory
    fun `가져오기 칸`(): List<DynamicTest> = Vectors.load("sheets/import-cells.json").tests(setOf("type", "raw", "choices", "formula", "required")) { case ->
        val column = column(case.node, required = case["required"]?.asBoolean() == true)
        val raw = Raw(rawOf(case["raw"]!!), formula = case["formula"]?.asBoolean() == true)
        val expect = case.expect
        val failure = runCatching { SheetReader.parse(column, raw, seoul) }
        val error = expect["error"]?.asString()
        if (error != null) {
            val thrown = failure.exceptionOrNull()
            assertTrue(thrown is CellError, "${case.name}: 오류가 나야 한다 — ${failure.getOrNull()}")
            assertEquals(error, (thrown as CellError).code, case.name)
            return@tests
        }
        val got = failure.getOrThrow()
        val want = expect["value"]
        when {
            want == null || want.isNull -> assertEquals(null, got, case.name)
            column.type == "datetime" -> assertEquals(OffsetDateTime.parse(want.asString()).toInstant(), got, case.name)
            column.type == "date" -> assertEquals(want.asString(), got.toString(), case.name)
            column.type == "int" -> assertEquals(want.asLong(), got, case.name)
            column.type == "bool" -> assertEquals(want.asBoolean(), got, case.name)
            column.type in setOf("decimal", "money") -> assertEquals(0, BigDecimal(want.asString()).compareTo(got as BigDecimal), case.name)
            else -> assertEquals(want.asString(), got, case.name)
        }
    }

    @TestFactory
    fun `오류 좌표`(): List<DynamicTest> = Vectors.load("sheets/import-files.json").tests(setOf("file", "columns", "key_fields")) { case ->
        val columns = case["columns"]!!.toList().map { c ->
            Column(
                c["header"].asString(), c["field"].asString(), c["type"]?.asString() ?: "text", required = c["required"]?.asBoolean() == true,
                choices = c["choices"]?.properties()?.associate { it.key to it.value.asString() }.orEmpty(),
            )
        }
        val keys = case["key_fields"]!!.toList().map { it.asString() }
        val content = Files.readAllBytes(Vectors.path("sheets/" + case["file"]!!.asString()))
        val parsed = SheetReader.parseRows(columns, keys, SheetReader.read(content, maxRows = 50_000, maxColumns = 100), seoul)
        val expect = case.expect
        assertEquals(expect["total"].asInt(), parsed.size)
        assertEquals(expect["valid"].asInt(), parsed.count { it.errors.isEmpty() })
        assertEquals(expect["invalid"].asInt(), parsed.count { it.errors.isNotEmpty() })
        val got = parsed.flatMap { it.errors }.map { Triple(it.row, it.column, it.code) }.toSet()
        val want = expect["errors"].toList().map { Triple(it["row"].asInt(), it["column"].asString(), it["code"].asString()) }.toSet()
        assertEquals(want, got)
        assertEquals(want.size, parsed.sumOf { it.errors.size })
    }

    @TestFactory
    fun `줄 오류 모양`(): List<DynamicTest> = Vectors.load("core/compat/errors/sheets-row.json").tests(setOf("cell", "column", "row", "value")) { case ->
        val cell = case["cell"]!!
        val error = CellError(cell["code"].asString(), cell["message"]?.asString().orEmpty())
        val column = case["column"]!!
        val made = SheetReader.rowError(case["row"]!!.asInt(), Column(column["header"].asString(), column["field"].asString(), column["type"].asString()), error, case["value"]?.takeIf { !it.isNull }?.asString())
        assertEquals(case.expect["code"].asString(), error.code)
        val want = case.expect["row_error"]
        assertEquals(Vectors.plain(want), made.asMap().mapValues { (_, v) -> (v as? Int)?.toLong() ?: v })
        assertEquals("rejected", branchName(error))
    }

    private fun branchName(error: CellError): String = kr.co.sandcorp.kit.core.errors.branchOf(error.javaClass)?.simpleName?.lowercase().orEmpty()

    @org.junit.jupiter.api.Test
    fun `전이표가 벡터와 같다`() {
        assertEquals(Vectors.plain(Vectors.load("sheets/transitions.json").root), Vectors.plain(Vectors.MAPPER.valueToTree(IMPORT.asTable())))
        assertEquals(emptyList<String>(), IMPORT.problems())
    }
}
