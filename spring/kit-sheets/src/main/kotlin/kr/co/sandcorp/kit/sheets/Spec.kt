package kr.co.sandcorp.kit.sheets

import jakarta.persistence.Table
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.listing.ListSpec
import kr.co.sandcorp.kit.core.listing.camelOf
import kr.co.sandcorp.kit.core.tenancy.Principal
import java.time.ZoneId

/** 열 타입(`spec/modules/sheets.md` 「SheetSpec」). */
object ColumnType {
    const val TEXT = "text"
    const val INT = "int"
    const val DECIMAL = "decimal"
    const val DATE = "date"
    const val DATETIME = "datetime"
    const val BOOL = "bool"
    const val CHOICE = "choice"
    const val PHONE = "phone"
    const val EMAIL = "email"
    const val MONEY = "money"

    val ALL: Set<String> = setOf(TEXT, INT, DECIMAL, DATE, DATETIME, BOOL, CHOICE, PHONE, EMAIL, MONEY)
}

/** 가져오기 줄 오류 코드(계약표 `sheets-row` 의 동적 code). */
val ROW_CODES: Set<String> = setOf(
    "required", "invalid_type", "invalid_choice", "duplicate_in_file", "not_found", "exists",
    "forbidden", "invalid_phone", "masked_value",
)

/**
 * 칸 하나의 가져오기 오류 — `parse` 훅·`saveRow` 가 올리면 그 줄의 오류가 된다. 갈래 [Rejected](경계 `sheets-row`),
 * code 는 [ROW_CODES] 중 하나다.
 */
class CellError(code: String, message: String = "") : Rejected(message.ifEmpty { code }, code = code) {
    init {
        require(code in ROW_CODES) { "모르는 줄 오류 코드: '$code'" }
    }

    val text: String = message.ifEmpty { code }
}

/**
 * 열 하나. [field] 는 목록 정의(`ListSpec.fields`)의 경로여야 한다. [choices] 는 저장값 → 표시값, [format] 은 저장값 → 칸 값(기본 규칙 대신),
 * [parse] 는 가져오기에서 타입 규칙으로 읽은 값 → 저장값(참조 찾기 등 — 못 찾으면 `CellError("not_found")`).
 */
class Column(
    val header: String,
    val field: String,
    val type: String = ColumnType.TEXT,
    val required: Boolean = false,
    val choices: Map<String, String> = emptyMap(),
    val example: String = "",
    val format: ((Any?) -> Any?)? = null,
    val parse: ((Any?) -> Any?)? = null,
)

/** `upsert`·`create` — 가져오기 모드. */
object SheetMode {
    const val CREATE = "create"
    const val UPSERT = "upsert"
}

/**
 * 줄 저장 = 업무 서비스 함수. (주체(via=import), 열 field → 값, 기존 행 또는 null). 값에는 파일에 있는 열만 담긴다.
 * 모델을 직접 저장하는 기본값은 두지 않는다.
 */
fun interface SaveRow<T : Any> {
    fun save(principal: Principal, values: Map<String, Any?>, existing: T?)
}

/** 시트 정의 — 목록 정의의 필터·검색·정렬·필드 공개를 그대로 쓴다. */
class SheetSpec<T : Any>(
    val key: String,
    val listSpec: ListSpec<T>,
    val columns: List<Column>,
    val title: String = "",
    val maxColumns: Int = 100,
    val keyFields: List<String> = emptyList(),
    val mode: String = SheetMode.CREATE,
    val saveRow: SaveRow<T>? = null,
    /** 미리보기에서 줄마다 `check(주체, writeScope, 기존 행)` — 거부면 `forbidden`. */
    val writeScope: String = "",
    val maxRows: Int = 50_000,
    /** 날짜·시각 칸의 시간대(엑셀에는 시간대가 없어 벽시계로 쓴다). */
    val zone: ZoneId = ZoneId.of("Asia/Seoul"),
) {
    init {
        val name = "SheetSpec '$key'"
        if (columns.isEmpty() || columns.size > maxColumns) throw KitConfigError("$name: 열은 1~$maxColumns 개")
        if (columns.map { it.header }.toSet().size != columns.size) throw KitConfigError("$name: 제목이 겹친다")
        for (column in columns) {
            if (column.field !in listSpec.fields) throw KitConfigError("$name: 목록 정의 밖 필드 '${column.field}'")
            if (column.type !in ColumnType.ALL) throw KitConfigError("$name: 모르는 열 타입 '${column.type}'")
            if ((column.type == ColumnType.CHOICE) != column.choices.isNotEmpty()) throw KitConfigError("$name: choice 열만 choices 를 둔다 ${column.header}")
        }
        val fields = columns.map { it.field }.toSet()
        if (!fields.containsAll(keyFields) || keyFields.any { "__" in it }) throw KitConfigError("$name: keyFields 는 열의 모델 필드(경로 아님)")
        if (mode != SheetMode.CREATE && mode != SheetMode.UPSERT || mode == SheetMode.UPSERT && keyFields.isEmpty()) {
            throw KitConfigError("$name: upsert 는 keyFields 가 필요하다")
        }
    }

    val type: Class<T> get() = listSpec.type

    fun column(field: String): Column = columns.first { it.field == field }

    /** 읽을 수 있는 열만(필드 공개 — 경로의 모든 마디). */
    fun visibleColumns(scopes: Set<String>): List<Column> = columns.filter { listSpec.readable(it.field, scopes) }

    val sheetTitle: String get() = (title.ifEmpty { key }).take(31)
}

private fun snake(name: String): String = name.replace(Regex("([a-z0-9])([A-Z])"), "$1_$2").lowercase()

/** 가져오기 필수 검증 — `saveRow`, upsert 의 `UniqueConstraint(tenant_id, *keyFields)`(동시 가져오기 경합을 DB 가 막는다). */
private fun validateSheet(key: String, spec: SheetSpec<*>) {
    val name = "SheetSpec '${spec.key}'"
    if (key != spec.key) throw KitConfigError("$name: 등록 키 '$key' 와 다르다")
    if (spec.saveRow == null) throw KitConfigError("$name: 가져오기는 saveRow(업무 서비스 함수)가 필요하다")
    if (spec.mode == SheetMode.UPSERT) {
        val wanted = (spec.keyFields.map { snake(camelOf(it)) } + "tenant_id").toSet()
        val constraints = spec.type.getAnnotation(Table::class.java)?.uniqueConstraints.orEmpty()
        if (constraints.none { it.columnNames.toSet() == wanted }) throw KitConfigError("$name: upsert 는 UniqueConstraint${wanted.sorted()} 필요")
    }
}

/** 시트 키 → 시트. 같은 키·같은 모델이면 새 정의 반영(다시 등록), 모델이 다르면 겹침. */
class SheetRegistry {
    private val sheets = LinkedHashMap<String, SheetSpec<*>>()

    /** 가져오기 시트를 등록한다(앱 시작 때). */
    @Synchronized
    fun <T : Any> register(spec: SheetSpec<T>): SheetSpec<T> {
        validateSheet(spec.key, spec)
        val before = sheets[spec.key]
        if (before != null && before.type != spec.type) throw KitConfigError("SheetSpec '${spec.key}': 다른 모델이 이미 쓰는 키다")
        sheets[spec.key] = spec
        return spec
    }

    @Synchronized
    fun registered(key: String): SheetSpec<*>? = sheets[key]
}
