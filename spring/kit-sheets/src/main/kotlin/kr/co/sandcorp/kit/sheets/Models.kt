package kr.co.sandcorp.kit.sheets

import jakarta.persistence.AttributeConverter
import jakarta.persistence.Column
import jakarta.persistence.Convert
import jakarta.persistence.Converter
import jakarta.persistence.Entity
import jakarta.persistence.Id
import jakarta.persistence.Index
import jakarta.persistence.Table
import jakarta.persistence.UniqueConstraint
import kr.co.sandcorp.kit.core.errors.Conflict
import kr.co.sandcorp.kit.core.errors.Rejected
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.tenancy.TenantScoped
import kr.co.sandcorp.kit.core.transitions.Condition
import kr.co.sandcorp.kit.core.transitions.Edge
import kr.co.sandcorp.kit.core.transitions.Kind
import kr.co.sandcorp.kit.core.transitions.StateMachine
import kr.co.sandcorp.kit.core.transitions.wire
import org.hibernate.annotations.JdbcTypeCode
import org.hibernate.type.SqlTypes
import tools.jackson.databind.json.JsonMapper
import java.time.Duration
import java.time.Instant

/** 가져오기 작업 상태. DB 값은 소문자(Django 판과 같은 표). */
enum class ImportStatus { UPLOADED, VALIDATED, COMMITTING, COMMITTED, FAILED, EXPIRED }

@Converter
class ImportStatusConverter : AttributeConverter<ImportStatus, String> {
    override fun convertToDatabaseColumn(attribute: ImportStatus?): String? = attribute?.wire()

    override fun convertToEntityAttribute(dbData: String?): ImportStatus? = dbData?.let { ImportStatus.valueOf(it.uppercase()) }
}

private val MAPPER: JsonMapper = JsonMapper.builder().build()

/** 줄 오류 목록(JSON 글) — `[{row, column, code, message, value}]`. */
@Converter
class RowErrorsConverter : AttributeConverter<List<Map<String, Any?>>, String> {
    override fun convertToDatabaseColumn(attribute: List<Map<String, Any?>>?): String = MAPPER.writeValueAsString(attribute ?: emptyList<Map<String, Any?>>())

    @Suppress("UNCHECKED_CAST")
    override fun convertToEntityAttribute(dbData: String?): List<Map<String, Any?>> =
        if (dbData.isNullOrEmpty()) emptyList() else MAPPER.readValue(dbData, List::class.java) as List<Map<String, Any?>>
}

/**
 * 올린 파일(원본 바이트 — storage 모듈 전까지 DB 에 둔다)과 미리보기·확정 결과(spec/modules/sheets.md 「ImportJob」).
 * 상태 전이는 [IMPORT] 표가 한다 — 이 행의 `status` 를 직접 쓰지 않는다(처음 만들 때만 [ImportStatus.VALIDATED]).
 */
@Entity
@Table(
    name = "kit_sheets_importjob",
    uniqueConstraints = [UniqueConstraint(name = "kit_sheets_import_once", columnNames = ["tenant_id", "committed_hash"])],
    indexes = [Index(name = "kit_sheets_import_created", columnList = "created_at")],
)
class ImportJob(
    @Id @Column(length = 26) var id: String = Ulid.next(),
    @Column(name = "spec_key", length = 100, nullable = false) var specKey: String = "",
    @Column(name = "file_name", length = 255, nullable = false) var fileName: String = "",
    @Column(name = "file_hash", length = 64, nullable = false) var fileHash: String = "",
    @Column(nullable = false) @JdbcTypeCode(SqlTypes.VARBINARY) var content: ByteArray = ByteArray(0),
    @Column(length = 16, nullable = false) @Convert(converter = ImportStatusConverter::class) var status: ImportStatus = ImportStatus.UPLOADED,
    @Column(name = "commit_mode", length = 16, nullable = false) var commitMode: String = "",
    @Column(nullable = false) var total: Int = 0,
    @Column(name = "valid", nullable = false) var valid: Int = 0,
    @Column(nullable = false) var invalid: Int = 0,
    @Column(nullable = false, columnDefinition = "text") @Convert(converter = RowErrorsConverter::class) var errors: List<Map<String, Any?>> = emptyList(),
    /** 올린 사람 — 내부 사용자 id, 없으면 `iss sub`. */
    @Column(name = "created_by", length = 300, nullable = false) var createdBy: String = "",
    @Column(name = "created_at", nullable = false) var createdAt: Instant = Instant.EPOCH,
    @Column(name = "locked_until") var lockedUntil: Instant? = null,
    /** 확정 주인 표지 — 잡을 때마다 1 올린다. 끝 쓰기·되돌림은 이 값과 마감을 함께 본다(E3 #82). */
    @Column(nullable = false) var claims: Int = 0,
    @Column(name = "committed_at") var committedAt: Instant? = null,
    /** 확정된 작업만 `fileHash` 를 여기 둔다 — (테넌트, 파일 해시) 재확정 금지(NULL 은 겹쳐도 됨). */
    @Column(name = "committed_hash", length = 64) var committedHash: String? = null,
    @Column(name = "purged_at") var purgedAt: Instant? = null,
    @Column(nullable = false, columnDefinition = "text") var error: String = "",
) : TenantScoped()

/** 확정할 수 없는 상태(다른 확정이 진행 중·이미 확정·만료). */
class ImportState(message: String = "", extra: Map<String, String> = emptyMap()) : Conflict(message, extra = extra) {
    override val defaultCode: String get() = "import_state"
}

/** 같은 테넌트에서 같은 파일(해시)이 이미 확정됐다. */
class AlreadyImported(message: String = "") : Conflict(message) {
    override val defaultCode: String get() = "already_imported"
}

/** 확정 때 다시 검증한 결과가 미리보기와 다르고 all_or_nothing 이라 거부했다. */
class RevalidationFailed(message: String = "") : Conflict(message) {
    override val defaultCode: String get() = "revalidation_failed"
}

/** 미리보기 그대로 오류 줄이 있어 all_or_nothing 확정을 거부했다. */
class ImportInvalid(message: String = "") : Rejected(message) {
    override val defaultCode: String get() = "import_invalid"
}

/** 확정 임대 길이. */
val COMMIT_LEASE: Duration = Duration.ofMinutes(10)

/** 임대가 끝난 행인가(다시 잡기·만료 가능) — committing 이 아니면 참, committing 은 마감이 없거나 지났을 때. */
private val LEASE_OVER = Condition(
    "(e.status <> :kit_committing OR e.lockedUntil IS NULL OR e.lockedUntil <= :now)",
    mapOf("kit_committing" to ImportStatus.COMMITTING),
)

/** 전이표 `sheets.importing.IMPORT`(벡터 `sheets/transitions.json`). 임대(`lockedUntil`·[COMMIT_LEASE]·주인 표지 `claims`)는 서비스가 소유한다. */
val IMPORT: StateMachine<ImportStatus> by lazy {
    StateMachine(
        entity = ImportJob::class.java,
        label = "kit_sheets.ImportJob",
        states = ImportStatus::class.java,
        kinds = mapOf(
            ImportStatus.UPLOADED to Kind.OPEN,
            ImportStatus.VALIDATED to Kind.OPEN,
            ImportStatus.COMMITTING to Kind.LEASED,
            ImportStatus.COMMITTED to Kind.DONE,
            ImportStatus.FAILED to Kind.FAILED,
            ImportStatus.EXPIRED to Kind.FAILED,
        ),
        initial = setOf(ImportStatus.VALIDATED),
        edges = mapOf(
            // 확정 잡기 — committing 은 임대가 끝났을 때만.
            "commit" to Edge(setOf(ImportStatus.UPLOADED, ImportStatus.VALIDATED, ImportStatus.COMMITTING), ImportStatus.COMMITTING, where = LEASE_OVER),
            "finish" to Edge(setOf(ImportStatus.COMMITTING), ImportStatus.COMMITTED),
            "revert" to Edge(setOf(ImportStatus.COMMITTING), ImportStatus.VALIDATED),
            "fail" to Edge(setOf(ImportStatus.COMMITTING), ImportStatus.FAILED),
            // 보관 기간이 지났다 — 임대가 살아 있는 committing 은 `where` 가 막는다.
            "expire" to Edge(setOf(ImportStatus.UPLOADED, ImportStatus.VALIDATED, ImportStatus.COMMITTING), ImportStatus.EXPIRED, where = LEASE_OVER),
        ),
        error = { message, extra -> ImportState(message, extra) },
        register = false, // 봉인 뒤에 처음 쓰여도 되도록 전역 등록부에 올리지 않는다
    )
}
