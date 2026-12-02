package kr.co.sandcorp.kit.sheets

import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.phone.InvalidPhone
import kr.co.sandcorp.kit.core.phone.parsePhone
import org.apache.poi.openxml4j.opc.OPCPackage
import org.apache.poi.openxml4j.opc.PackageAccess
import org.apache.poi.ss.usermodel.DateUtil
import org.apache.poi.xssf.eventusermodel.XSSFReader
import org.apache.poi.xssf.model.SharedStrings
import org.apache.poi.xssf.model.StylesTable
import java.io.InputStream
import java.math.BigDecimal
import java.nio.file.Files
import java.nio.file.Path
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.time.format.ResolverStyle
import java.util.zip.ZipFile
import javax.xml.stream.XMLInputFactory
import javax.xml.stream.XMLStreamConstants
import javax.xml.stream.XMLStreamReader

const val MAX_BYTES = 10 * 1024 * 1024
const val MAX_UNZIPPED = 100L * 1024 * 1024
const val MAX_ENTRIES = 10_000

/** 올린 파일·압축 해제 합계·항목 수가 한도를 넘었다(파싱 전 거부). */
class FileTooLarge(message: String = "") : Rejected(message) {
    override val defaultCode: String get() = "file_too_large"
    override val status: Int get() = 413
}

/** 행(제목 줄 빼고)·열 수가 시트 한도를 넘었다(값을 읽기 전 거부). */
class TooManyRows(message: String = "") : Rejected(message) {
    override val defaultCode: String get() = "too_many_rows"
    override val status: Int get() = 413
}

/** xlsx 가 아니거나 시트가 하나가 아니거나 필수 제목이 없다. */
class InvalidFile(message: String = "", fields: Map<String, List<String>> = emptyMap()) : Rejected(message, fields = fields) {
    override val defaultCode: String get() = "invalid_file"
}

/** 칸 값 — [value] 는 null·String·BigDecimal(수)·Boolean·LocalDateTime(날짜 서식 칸), [formula] 는 수식 칸. */
data class Raw(val value: Any?, val formula: Boolean = false)

/** 읽은 시트 — 값이 하나도 없는 줄은 뺀다. 줄 번호는 엑셀 표시 행(제목 줄 = 1). */
class Sheet(val headers: List<String>, val rows: List<Pair<Int, List<Raw>>>)

data class RowError(val row: Int, val column: String, val code: String, val message: String, val value: String) {
    fun asMap(): Map<String, Any?> = linkedMapOf("row" to row, "column" to column, "code" to code, "message" to message, "value" to value)
}

/** 줄 하나 — [values] 는 파일에 있는 열만(열 field → 저장값). */
class ParsedRow(val number: Int, val values: MutableMap<String, Any?> = LinkedHashMap(), val errors: MutableList<RowError> = mutableListOf())

/** 가져오기 읽기 — 자원 제한·칸 읽기·줄 오류(spec/modules/sheets.md 「가져오기」). DB 없음. */
object SheetReader {
    private val TRUE_WORDS = setOf(Cells.TRUE_TEXT, "Y", "y", "O", "true", "TRUE", "True", "1")
    private val FALSE_WORDS = setOf(Cells.FALSE_TEXT, "N", "n", "X", "false", "FALSE", "False", "0")
    private val INT = Regex("-?\\d{1,3}(,\\d{3})+|-?\\d+")
    private val DATETIME_FORMATS = listOf("uuuu-M-d H:mm", "uuuu-M-d H:mm:ss", "uuuu-M-d'T'H:mm:ss", "uuuu-M-d'T'H:mm").map { DateTimeFormatter.ofPattern(it).withResolverStyle(ResolverStyle.STRICT) }
    private val EMAIL = Regex("^[\\p{L}\\p{N}.!#$%&'*+/=?^_`{|}~-]+@[\\p{L}\\p{N}](?:[\\p{L}\\p{N}-]{0,61}[\\p{L}\\p{N}])?(?:\\.[\\p{L}\\p{N}](?:[\\p{L}\\p{N}-]{0,61}[\\p{L}\\p{N}])?)*$")
    private val DIMENSION = Regex("^([A-Z]+)(\\d+)(?::([A-Z]+)(\\d+))?$")
    private val DISPLAY = DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm")
    private val EXCEL_EPOCH: LocalDateTime = LocalDateTime.of(1899, 12, 30, 0, 0)

    // --- 파일 ---

    fun read(content: ByteArray, maxRows: Int, maxColumns: Int, maxBytes: Int = MAX_BYTES): Sheet {
        if (content.size > maxBytes) throw FileTooLarge("파일은 ${maxBytes / (1024 * 1024)}MB 까지")
        val temp = Files.createTempFile("kit-sheets-", ".xlsx")
        try {
            Files.write(temp, content)
            guardZip(temp)
            return open(temp, maxRows, maxColumns)
        } finally {
            Files.deleteIfExists(temp)
        }
    }

    /** zip 목차(풀기 전)로 항목 수·풀었을 때 크기를 거른다. */
    private fun guardZip(path: Path) {
        val archive = try {
            ZipFile(path.toFile())
        } catch (error: java.io.IOException) {
            throw InvalidFile("xlsx 파일이 아니다").also { it.initCause(error) }
        }
        archive.use {
            if (it.size() > MAX_ENTRIES || it.entries().asSequence().sumOf { entry -> maxOf(entry.size, 0L) } > MAX_UNZIPPED) throw FileTooLarge("압축을 풀면 한도를 넘는다")
        }
    }

    private fun open(path: Path, maxRows: Int, maxColumns: Int): Sheet {
        val pack = try {
            OPCPackage.open(path.toFile(), PackageAccess.READ)
        } catch (error: Exception) {
            throw InvalidFile("xlsx 파일을 읽을 수 없다").also { it.initCause(error) }
        }
        try {
            val reader = XSSFReader(pack)
            val sheets = reader.sheetsData as XSSFReader.SheetIterator
            var count = 0
            var first: InputStream? = null
            while (sheets.hasNext()) {
                val stream = sheets.next()
                if (count++ == 0) first = stream else stream.close()
            }
            if (count != 1) {
                first?.close()
                throw InvalidFile("시트는 하나여야 한다")
            }
            val sheet = checkNotNull(first)
            val context = Context(reader.sharedStringsTable, reader.stylesTable, date1904(reader))
            return sheet.use { parse(it, context, maxRows, maxColumns) }
        } catch (error: Rejected) {
            throw error
        } catch (error: Exception) { // POI·XML 은 깨진 파일마다 다른 오류를 낸다
            throw InvalidFile("xlsx 파일을 읽을 수 없다").also { it.initCause(error) }
        } finally {
            pack.close()
        }
    }

    private class Context(val strings: SharedStrings?, val styles: StylesTable?, val date1904: Boolean) {
        private val dateStyles = HashMap<Int, Boolean>()

        fun isDate(style: Int): Boolean = dateStyles.getOrPut(style) {
            val found = styles?.takeIf { style in 0 until it.numCellStyles }?.getStyleAt(style)
            found != null && DateUtil.isADateFormat(found.dataFormat.toInt(), found.dataFormatString)
        }
    }

    private fun factory(): XMLInputFactory = XMLInputFactory.newFactory().also {
        it.setProperty(XMLInputFactory.SUPPORT_DTD, false)
        it.setProperty(XMLInputFactory.IS_SUPPORTING_EXTERNAL_ENTITIES, false)
    }

    private fun date1904(reader: XSSFReader): Boolean = reader.workbookData.use { stream ->
        val xml = factory().createXMLStreamReader(stream)
        try {
            while (xml.hasNext()) {
                if (xml.next() == XMLStreamConstants.START_ELEMENT && xml.localName == "workbookPr") return@use xml.getAttributeValue(null, "date1904") in setOf("1", "true")
            }
            false
        } finally {
            xml.close()
        }
    }

    /** 열 글자 → 1 부터 센 번호. [ceiling] 을 넘으면 거기서 멈춘다(극단 좌표가 정수를 넘치지 않게). */
    private fun columnIndex(letters: String, ceiling: Int = Int.MAX_VALUE): Int {
        var acc = 0L
        for (c in letters) {
            acc = acc * 26 + (c - 'A' + 1)
            if (acc >= ceiling) return ceiling
        }
        return acc.toInt()
    }

    private fun parse(input: InputStream, context: Context, maxRows: Int, maxColumns: Int): Sheet {
        val xml = factory().createXMLStreamReader(input)
        try {
            val rows = ArrayList<Pair<Int, List<Raw>>>()
            var headers: List<String>? = null
            var rowNumber = 0
            var cells: MutableList<Raw>? = null
            while (xml.hasNext()) {
                when (xml.next()) {
                    XMLStreamConstants.START_ELEMENT -> when (xml.localName) {
                        "dimension" -> checkDimension(xml.getAttributeValue(null, "ref"), maxRows, maxColumns)
                        "row" -> {
                            rowNumber = xml.getAttributeValue(null, "r")?.toIntOrNull() ?: (rowNumber + 1)
                            cells = ArrayList()
                        }
                        "c" -> cell(xml, context, cells ?: ArrayList(), maxColumns)
                    }
                    XMLStreamConstants.END_ELEMENT -> if (xml.localName == "row") {
                        val row = cells ?: continue
                        cells = null
                        if (headers == null) {
                            if (rowNumber == 1) {
                                headers = headersOf(row, maxColumns)
                                continue
                            }
                            headers = emptyList() // 첫 줄이 비어 있다
                        }
                        if (row.all { blank(it) }) continue
                        if (rows.size >= maxRows) throw TooManyRows("행 ${"%,d".format(maxRows)} 까지")
                        rows += rowNumber to row
                    }
                }
            }
            return Sheet(headers ?: throw InvalidFile("제목 줄이 없다"), rows)
        } finally {
            xml.close()
        }
    }

    private fun blank(raw: Raw): Boolean = raw.value == null || raw.value is String && raw.value.isBlank()

    private fun headersOf(row: MutableList<Raw>, maxColumns: Int): List<String> {
        while (row.isNotEmpty() && (row.last().value == null || row.last().value == "")) row.removeAt(row.lastIndex)
        if (row.size > maxColumns) throw TooManyRows("열 $maxColumns 까지")
        return row.map { raw -> if (raw.value == null) "" else text(raw.value).trim() }
    }

    private fun checkDimension(ref: String?, maxRows: Int, maxColumns: Int) {
        val match = ref?.let { DIMENSION.matchEntire(it) } ?: return
        val endColumn = columnIndex(match.groupValues[3].ifEmpty { match.groupValues[1] })
        val endRow = (match.groupValues[4].ifEmpty { match.groupValues[2] }).toInt()
        if (endRow - 1 > maxRows || endColumn > maxColumns) throw TooManyRows("행 ${"%,d".format(maxRows)}·열 $maxColumns 까지")
    }

    private fun cell(xml: XMLStreamReader, context: Context, into: MutableList<Raw>, maxColumns: Int) {
        val ref = xml.getAttributeValue(null, "r")
        val type = xml.getAttributeValue(null, "t") ?: "n"
        val style = xml.getAttributeValue(null, "s")?.toIntOrNull() ?: 0
        val at = ref?.let { r -> columnIndex(r.takeWhile { it.isLetter() }, maxColumns + 1) - 1 } ?: into.size
        // 선언한 크기가 없거나 거짓이어도 실제 셀 좌표로 센다 — 한도 밖 열의 셀이 오면 그 자리에서 멈춘다(빈 칸 채우기로 큰 배열을 잡지 않는다).
        if (at >= maxColumns) throw TooManyRows("열 $maxColumns 까지")
        var value: String? = null
        val inline = StringBuilder()
        var formula = false
        var phonetic = 0
        var inInline = false
        var depth = 1
        while (depth > 0 && xml.hasNext()) {
            when (xml.next()) {
                XMLStreamConstants.START_ELEMENT -> {
                    depth++
                    when (xml.localName) {
                        "v" -> value = xml.elementText.also { depth-- }
                        "f" -> {
                            formula = true
                            xml.elementText
                            depth--
                        }
                        "is" -> inInline = true
                        "rPh" -> phonetic++
                        "t" -> if (inInline && phonetic == 0) inline.append(xml.elementText).also { depth-- }
                    }
                }
                XMLStreamConstants.END_ELEMENT -> {
                    depth--
                    when (xml.localName) {
                        "is" -> inInline = false
                        "rPh" -> phonetic--
                    }
                }
            }
        }
        while (into.size < at) into += Raw(null)
        into += Raw(typed(context, type, style, value, inline.toString()), formula)
    }

    private fun typed(context: Context, type: String, style: Int, value: String?, inline: String): Any? = when (type) {
        "inlineStr" -> inline
        "s" -> value?.toIntOrNull()?.let { context.strings?.getItemAt(it)?.string }
        "str", "e" -> value
        "b" -> value == "1" || value == "true"
        "d" -> value?.let { text -> runCatching { LocalDateTime.parse(text.removeSuffix("Z")) }.recoverCatching { LocalDate.parse(text).atStartOfDay() }.getOrNull() ?: text }
        else -> value?.takeIf { it.isNotEmpty() }?.let { number ->
            val parsed = runCatching { BigDecimal(number) }.getOrNull() ?: return@let number
            if (context.isDate(style)) serial(parsed.toDouble(), context.date1904) ?: parsed else parsed
        }
    }

    // --- 칸 ---

    /** 칸 하나 → 저장값. 빈 칸은 null(필수면 `required`). */
    fun parse(column: Column, raw: Raw, zone: ZoneId = ZoneId.of("Asia/Seoul")): Any? {
        if (raw.formula) throw CellError("invalid_type", "수식은 읽지 않는다")
        val value = (raw.value as? String)?.trim() ?: raw.value
        if (value == null || value == "") {
            if (column.required) throw CellError("required", "필수 칸이 비었다")
            return null
        }
        val typed = typed(column, value, zone)
        return if (column.parse != null) column.parse.invoke(typed) else typed
    }

    private fun typed(column: Column, value: Any, zone: ZoneId): Any? = when (column.type) {
        ColumnType.TEXT -> text(value)
        ColumnType.EMAIL -> text(value).also { if (it.length > 254 || !EMAIL.matches(it)) throw CellError("invalid_type", "메일 주소가 아니다") }
        ColumnType.INT -> {
            val number = number(value, money = false)
            if (number == null || number.stripTrailingZeros().scale() > 0) throw CellError("invalid_type", "정수가 아니다")
            number.toBigIntegerExact().let { if (it.bitLength() < 64) it.toLong() else throw CellError("invalid_type", "정수가 아니다") }
        }
        ColumnType.DECIMAL, ColumnType.MONEY -> number(value, money = column.type == ColumnType.MONEY) ?: throw CellError("invalid_type", "수가 아니다")
        ColumnType.DATE -> date(value)
        ColumnType.DATETIME -> datetime(value, zone)
        ColumnType.BOOL -> when {
            value is Boolean -> value
            text(value) in TRUE_WORDS -> true
            text(value) in FALSE_WORDS -> false
            else -> throw CellError("invalid_choice", "${Cells.TRUE_TEXT}·${Cells.FALSE_TEXT} 중 하나")
        }
        ColumnType.CHOICE -> {
            val text = text(value)
            column.choices.entries.firstOrNull { it.value == text }?.key ?: if (text in column.choices) text else throw CellError("invalid_choice", "선택지에 없다")
        }
        ColumnType.PHONE -> phone(value)
        else -> throw CellError("invalid_type", "모르는 열 타입 ${column.type}")
    }

    /** 칸 값의 글자 — 수 칸 `12.0` → `12`, 날짜 칸 → `yyyy-MM-dd HH:mm`. */
    fun text(value: Any): String = when (value) {
        is BigDecimal -> if (value.stripTrailingZeros().scale() <= 0) value.toBigInteger().toString() else value.stripTrailingZeros().toPlainString()
        is LocalDateTime -> value.format(DISPLAY)
        else -> value.toString().trim()
    }

    private fun number(value: Any, money: Boolean): BigDecimal? {
        if (value is Boolean) return null
        if (value is BigDecimal) return value
        if (value !is String) return null
        var text = value.replace(" ", "")
        if (money) text = text.removeSuffix("원").removePrefix("₩")
        if (!INT.matches(text.substringBefore('.').ifEmpty { "0" })) return null
        return runCatching { BigDecimal(text.replace(",", "")) }.getOrNull()
    }

    /** 엑셀 일련번호 → 벽시계(1900 윤년 오류 보정, 마이크로초로 반올림 뒤 초로 버린다). */
    private fun serial(value: Double, date1904: Boolean = false): LocalDateTime? {
        if (!(value > 0 && value < 2958466)) return null
        if (value < 1) return null
        var days = value
        if (!date1904 && days > 1 && days < 60) days += 1
        val whole = Math.floor(days).toLong()
        val micros = Math.round((days - whole) * 86_400_000_000.0)
        val epoch = if (date1904) EXCEL_EPOCH.plusDays(1462) else EXCEL_EPOCH // 1904 체계: 값 0 = 1904-01-01
        return epoch.plusDays(whole).plusNanos(micros * 1000).withNano(0)
    }

    private fun excelSerial(value: Any): LocalDateTime? = (value as? BigDecimal)?.let { serial(it.toDouble()) }

    private fun date(value: Any): LocalDate {
        if (value is LocalDateTime) return value.toLocalDate()
        excelSerial(value)?.let { return it.toLocalDate() }
        return try {
            LocalDate.parse(text(value).replace('.', '-').replace('/', '-'))
        } catch (error: java.time.DateTimeException) {
            throw CellError("invalid_type", "날짜가 아니다(2026-03-05)").also { it.initCause(error) }
        }
    }

    /** 시간대 없는 벽시계 → [zone] 의 시각. */
    private fun datetime(value: Any, zone: ZoneId): Instant {
        var naive: LocalDateTime? = value as? LocalDateTime ?: excelSerial(value)
        if (naive == null) {
            val text = text(value)
            naive = DATETIME_FORMATS.firstNotNullOfOrNull { runCatching { LocalDateTime.parse(text, it) }.getOrNull() }
        }
        return (naive ?: throw CellError("invalid_type", "일시가 아니다(2026-03-05 18:00)")).withNano(0).atZone(zone).toInstant()
    }

    /** 전화 칸 — `parsePhone` 으로 읽어 `formatted()`(지금 저장 모양). */
    private fun phone(value: Any): String = try {
        parsePhone(phoneText(value)).formatted()
    } catch (error: InvalidPhone) {
        throw CellError("invalid_phone", error.message.orEmpty()).also { it.initCause(error) }
    }

    /** 엑셀 숫자 보정 — 정수 칸 9–10자리이고 앞이 1·2–6·70 이면 빠진 앞 0 을 붙인다. */
    private fun phoneText(value: Any): String {
        if (value !is BigDecimal) return text(value)
        if (value.stripTrailingZeros().scale() > 0) return value.toPlainString()
        val digits = value.toBigInteger().toString()
        return if (digits.length in 9..10 && (digits[0] in "123456" || digits.startsWith("70"))) "0$digits" else digits
    }

    // --- 줄 ---

    /** 열 field → 칸 위치. 필수 열의 제목이 없거나 제목이 겹치면 `invalid_file`. */
    fun headersOf(columns: List<Column>, headers: List<String>): Map<String, Int> {
        val known = headers.filter { it.isNotEmpty() }
        if (known.toSet().size != known.size) throw InvalidFile("제목이 겹친다")
        val where = headers.withIndex().filter { it.value.isNotEmpty() }.associate { it.value to it.index }
        val missing = columns.filter { it.required && it.header !in where }.map { it.header }
        if (missing.isNotEmpty()) throw InvalidFile("필수 열이 없다", fields = missing.associateWith { listOf("required") })
        return columns.filter { it.header in where }.associate { it.field to where.getValue(it.header) }
    }

    /** 줄마다 값과 칸 오류. key 열이 빠졌거나 비면 `required`, 같은 key 의 뒤 줄은 `duplicate_in_file`(첫 key 열). */
    fun parseRows(columns: List<Column>, keyFields: List<String>, sheet: Sheet, zone: ZoneId = ZoneId.of("Asia/Seoul")): List<ParsedRow> {
        for (key in keyFields) {
            val header = columns.first { it.field == key }.header
            if (header !in sheet.headers) throw InvalidFile("key 열이 없다", fields = mapOf(header to listOf("required")))
        }
        val where = headersOf(columns, sheet.headers)
        val byField = columns.associateBy { it.field }
        val seen = HashSet<List<Any?>>()
        return sheet.rows.map { (number, cells) ->
            val row = ParsedRow(number)
            for ((name, index) in where) {
                val column = byField.getValue(name)
                val raw = cells.getOrNull(index) ?: Raw(null)
                try {
                    val value = parse(column, raw, zone)
                    if (value == null && name in keyFields) throw CellError("required", "key 칸이 비었다")
                    row.values[name] = value
                } catch (error: CellError) {
                    row.errors += rowError(number, column, error, raw.value)
                }
            }
            if (keyFields.isNotEmpty() && row.errors.isEmpty()) {
                val ident = keyFields.map { row.values[it] }
                if (ident in seen) {
                    val first = byField.getValue(keyFields.first())
                    row.errors += rowError(number, first, CellError("duplicate_in_file", "파일 안에서 겹친다"), row.values[keyFields.first()])
                }
                seen += ident
            }
            row
        }
    }

    fun rowError(number: Int, column: Column, error: CellError, value: Any?): RowError {
        val shown = when (value) {
            null -> ""
            is BigDecimal, is LocalDateTime -> text(value)
            else -> value.toString()
        }
        return RowError(number, column.header, error.code, error.text, shown.take(200))
    }
}
