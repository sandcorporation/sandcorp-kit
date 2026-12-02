package kr.co.sandcorp.kit.sheets

import kr.co.sandcorp.kit.core.errors.FeatureUnavailable
import kr.co.sandcorp.kit.core.errors.InvalidFilter
import kr.co.sandcorp.kit.core.listing.INVALID_QUERY_MESSAGE
import org.apache.poi.ss.usermodel.CellStyle
import org.apache.poi.ss.util.CellRangeAddressList
import org.apache.poi.xssf.streaming.SXSSFWorkbook
import org.apache.poi.xssf.usermodel.XSSFWorkbook
import java.io.ByteArrayOutputStream
import java.io.OutputStream
import java.math.BigDecimal
import java.nio.charset.Charset
import java.nio.charset.CodingErrorAction
import java.time.LocalDate
import java.time.LocalDateTime

const val XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

/** 내려줄 파일 하나. */
class FileAnswer(val contentType: String, val fileName: String, val bytes: ByteArray)

/**
 * 내보내기·양식(spec/modules/sheets.md 「내보내기」·「양식」) — 목록 규약의 쿼리(`q`·`filter[…]`·`sort`) 그대로 xlsx(SXSSF, 임시 파일로 흘려 쓴다)
 * 또는 CSV(UTF-8 BOM·CP949). 열은 필드 공개로 거른다. 호출한 쪽이 DB 문맥(트랜잭션·테넌트) 안에서 부른다.
 */
object SheetExport {
    /** 이보다 많으면 jobs 작업 + storage 서명 주소로 돌린다(storage 가 아직 없으므로 501). */
    const val EXPORT_MAX_ROWS = 100_000

    private val ENCODINGS = mapOf("utf-8" to "UTF-8", "cp949" to "x-windows-949")
    private val ZONE_DEFAULT = java.time.ZoneId.of("Asia/Seoul")

    private fun invalid(param: String): InvalidFilter = InvalidFilter(INVALID_QUERY_MESSAGE, fields = mapOf(param to listOf("invalid_filter")))

    /** `?format=xlsx|csv`(기본 xlsx), CSV 는 `&encoding=utf-8|cp949`(기본 utf-8 BOM). 나머지 쿼리는 목록 규약 그대로(`page`·`group_by` 는 `invalid_filter`). */
    fun <T : Any> export(spec: SheetSpec<T>, scopes: Set<String>, query: Map<String, String>): FileAnswer {
        val params = LinkedHashMap(query)
        val format = params.remove("format") ?: "xlsx"
        val encoding = ENCODINGS[params.remove("encoding") ?: "utf-8"]
        if (format != "xlsx" && format != "csv") throw invalid("format")
        if (encoding == null) throw invalid("format")
        params.remove("reveal")
        params.remove("reason")
        val columns = spec.visibleColumns(scopes)
        val rows = spec.listSpec.export(scopes, params, columns.map { it.field })
        if (rows.total > EXPORT_MAX_ROWS) throw FeatureUnavailable("storage", "${"%,d".format(EXPORT_MAX_ROWS)}줄 넘는 내보내기는 jobs·storage 가 필요하다")
        val out = ByteArrayOutputStream()
        return if (format == "csv") {
            writeCsv(columns, rows.rows, encoding, out, spec.zone)
            FileAnswer("text/csv; charset=" + (if (encoding == "UTF-8") "utf-8" else "cp949"), "${spec.key}.csv", out.toByteArray())
        } else {
            writeXlsx(spec.sheetTitle, spec.zone, columns, rows.rows, out)
            FileAnswer(XLSX_TYPE, "${spec.key}.xlsx", out.toByteArray())
        }
    }

    fun writeXlsx(title: String, zone: java.time.ZoneId, columns: List<Column>, rows: Sequence<List<Any?>>, out: OutputStream) {
        val book = SXSSFWorkbook(100)
        book.isCompressTempFiles = true
        try {
            val sheet = book.createSheet(title)
            val styles = styles(book)
            sheet.createRow(0).let { head -> columns.forEachIndexed { i, c -> head.createCell(i).setCellValue(Cells.clean(c.header)) } }
            var line = 1
            for (row in rows) {
                val made = sheet.createRow(line++)
                columns.forEachIndexed { i, column -> put(made.createCell(i), Cells.value(column, row[i], zone), styles[column.type]) }
            }
            book.write(out)
        } finally {
            book.close()
        }
    }

    private fun styles(book: org.apache.poi.ss.usermodel.Workbook): Map<String, CellStyle> {
        val format = book.createDataFormat()
        return Cells.NUMBER_FORMATS.mapValues { (_, pattern) -> book.createCellStyle().also { it.dataFormat = format.getFormat(pattern) } }
    }

    /** 칸 하나. 글자는 언제나 문자열 칸 — `=…` 이어도 수식이 되지 않는다. */
    private fun put(cell: org.apache.poi.ss.usermodel.Cell, shown: Any?, style: CellStyle?) {
        when (shown) {
            null -> return
            is String -> cell.setCellValue(Cells.clean(shown))
            is Long -> cell.setCellValue(shown.toDouble())
            is BigDecimal -> cell.setCellValue(shown.toDouble())
            is LocalDate -> cell.setCellValue(shown)
            is LocalDateTime -> cell.setCellValue(shown)
            else -> cell.setCellValue(shown.toString())
        }
        if (style != null && shown !is String) cell.cellStyle = style
    }

    /** CSV 를 한 줄씩 인코딩해 쓴다. CP949 로 못 쓰는 글자는 `?`. UTF-8 은 BOM 을 붙인다. */
    fun writeCsv(columns: List<Column>, rows: Sequence<List<Any?>>, charsetName: String, out: OutputStream, zone: java.time.ZoneId = ZONE_DEFAULT) {
        val charset = Charset.forName(charsetName)
        val encoder = charset.newEncoder().onMalformedInput(CodingErrorAction.REPLACE).onUnmappableCharacter(CodingErrorAction.REPLACE).replaceWith(byteArrayOf('?'.code.toByte()))
        fun emit(fields: List<String>) {
            val line = fields.joinToString(",") { csvField(it) } + "\r\n"
            val bytes = encoder.encode(java.nio.CharBuffer.wrap(line))
            out.write(bytes.array(), bytes.arrayOffset(), bytes.remaining())
        }
        if (charsetName == "UTF-8") out.write(byteArrayOf(0xEF.toByte(), 0xBB.toByte(), 0xBF.toByte()))
        emit(columns.map { Cells.guardCsv(it.header) })
        for (row in rows) emit(columns.mapIndexed { i, column -> Cells.csvText(column, row[i], zone) })
    }

    private fun csvField(value: String): String =
        if (value.any { it == ',' || it == '"' || it == '\r' || it == '\n' }) "\"" + value.replace("\"", "\"\"") + "\"" else value

    /** 양식: 제목 줄 + 예시 줄 + choice·bool 열의 드롭다운(데이터 유효성, 2행~끝). 모든 열을 담는다(필드 공개와 무관 — 값이 없다). */
    fun template(spec: SheetSpec<*>): FileAnswer {
        val book = XSSFWorkbook()
        try {
            val sheet = book.createSheet(spec.sheetTitle)
            val head = sheet.createRow(0)
            val example = sheet.createRow(1)
            val helper = sheet.dataValidationHelper
            spec.columns.forEachIndexed { index, column ->
                head.createCell(index).setCellValue(Cells.clean(column.header))
                example.createCell(index).setCellValue(Cells.clean(column.example))
                val options = when (column.type) {
                    ColumnType.CHOICE -> column.choices.values.toList()
                    ColumnType.BOOL -> listOf(Cells.TRUE_TEXT, Cells.FALSE_TEXT)
                    else -> emptyList()
                }
                if (options.isNotEmpty()) {
                    val rule = helper.createValidation(helper.createExplicitListConstraint(options.toTypedArray()), CellRangeAddressList(1, 1_048_575, index, index))
                    rule.emptyCellAllowed = true
                    rule.showErrorBox = true
                    sheet.addValidationData(rule)
                }
            }
            val out = ByteArrayOutputStream()
            book.write(out)
            return FileAnswer(XLSX_TYPE, "${spec.key}-template.xlsx", out.toByteArray())
        } finally {
            book.close()
        }
    }
}
