package kr.co.sandcorp.kit.sheets

import jakarta.persistence.EntityManager
import jakarta.persistence.LockModeType
import jakarta.persistence.Tuple
import kr.co.sandcorp.kit.audit.AuditContext
import kr.co.sandcorp.kit.audit.AuditContexts
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.InsufficientScope
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.listing.camelOf
import kr.co.sandcorp.kit.core.scopes.Scopes
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.Via
import kr.co.sandcorp.kit.core.transitions.Condition
import kr.co.sandcorp.kit.perm.Decision
import kr.co.sandcorp.kit.perm.Perm
import org.apache.poi.ss.usermodel.CellStyle
import org.apache.poi.xssf.streaming.SXSSFWorkbook
import org.hibernate.Session
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.io.ByteArrayOutputStream
import java.sql.Connection
import java.sql.Savepoint
import java.math.BigDecimal
import java.security.MessageDigest
import java.time.Duration
import java.time.LocalDateTime

const val IMPORT_SCOPE = "sheets.import"
const val ERROR_HEADER = "오류"
val COMMIT_MODES: List<String> = listOf("all_or_nothing", "valid_only")
const val DEFAULT_RETENTION_DAYS = 7L

/** 가져오기 사건 — 확정과 같은 트랜잭션 안에서 나간다(`sheets.import.committed`). */
fun interface SheetsEvents {
    fun emit(name: String, job: ImportJob)
}

/** 미리보기·확정 때 줄 하나의 검사 결과. */
private class Checked<T : Any>(val row: ParsedRow, var existing: T? = null)

/** 확정 한 번의 끝 — 안쪽 savepoint 를 닫고 밖에서 상태를 놓는다. */
private sealed interface Outcome {
    class Done(val job: ImportJob) : Outcome

    /** 끝 쓰기가 0행 — 임대가 끝났거나 다른 확정이 다시 잡았다. */
    data object Lost : Outcome

    class Refused(val checked: List<Checked<*>>, val changed: Boolean) : Outcome

    data object Already : Outcome

    /** 줄 저장이 DB 제약에 걸렸다(동시 가져오기) — 이 트랜잭션은 못 쓴다. 새 트랜잭션에서 한 번 더. */
    data object Constraint : Outcome

    class Failed(val error: Throwable) : Outcome
}

private class RefusedSignal(val checked: List<Checked<*>>, val changed: Boolean) : RuntimeException(null, null, false, false)

private class LostSignal : RuntimeException(null, null, false, false)

private class ConstraintSignal : RuntimeException(null, null, false, false)

private fun constraint(error: Throwable): Boolean = generateSequence(error) { it.cause }.take(12).any {
    it is org.hibernate.exception.ConstraintViolationException || it is java.sql.SQLIntegrityConstraintViolationException ||
        it is org.springframework.dao.DataIntegrityViolationException
}

private fun interface SavepointWork : org.hibernate.jdbc.ReturningWork<Savepoint>

private fun interface PlainWork : org.hibernate.jdbc.Work

/** JDBC savepoint — JPA 트랜잭션 관리자의 중첩 지원과 무관하게 한 덩이 쓰기를 되돌린다. 되돌린 뒤 영속성 문맥을 비운다. */
private fun <R> EntityManager.savepoint(block: () -> R): R {
    flush()
    val session = unwrap(Session::class.java)
    val point: Savepoint = session.doReturningWork(SavepointWork { connection: Connection -> connection.setSavepoint() })
    try {
        return block().also {
            flush()
            session.doWork(PlainWork { connection: Connection -> connection.releaseSavepoint(point) })
        }
    } catch (error: Throwable) {
        runCatching { session.doWork(PlainWork { connection: Connection -> connection.rollback(point) }) }
        runCatching { clear() }
        throw error
    }
}

/**
 * 가져오기 서비스 — 올리기·미리보기·확정·오류 파일·보관(spec/modules/sheets.md 「가져오기」). 호출한 쪽이 테넌트 문맥 안에서 부른다.
 *
 * 확정은 `ImportJob` 행을 잠가 uploaded·validated(또는 임대가 끝난 committing) → committing 으로 바꿔 커밋한 뒤, 한 트랜잭션 안에서
 * **전부 다시 검증**하고 `saveRow` 로 줄을 저장한다. 줄 저장은 주체 `via=import`, 감사 `meta.import_job`.
 * 같은 (테넌트, 파일 해시) 는 한 번만 확정된다(`committed_hash` 유일 제약).
 */
class ImportService(
    private val em: EntityManager,
    transactions: PlatformTransactionManager,
    private val perm: Perm,
    private val recorder: AuditRecorder,
    private val events: SheetsEvents = SheetsEvents { _, _ -> },
    private val retention: Duration = Duration.ofDays(DEFAULT_RETENTION_DAYS),
) {
    private val tx = TransactionTemplate(transactions)

    private fun who(principal: Principal): String = principal.userId ?: "${principal.iss} ${principal.sub}"

    // --- 검증 ---

    private fun <T : Any> find(spec: SheetSpec<T>, values: Map<String, Any?>, lock: Boolean): T? {
        val cb = em.criteriaBuilder
        val query = cb.createQuery(spec.type)
        val root = query.from(spec.type)
        query.select(root).where(*spec.keyFields.map { cb.equal(root.get<Any?>(camelOf(it)), values[it]) }.toTypedArray())
        val typed = em.createQuery(query).setMaxResults(1)
        if (lock) typed.setLockMode(LockModeType.PESSIMISTIC_WRITE)
        return typed.resultList.firstOrNull()
    }

    private fun <T : Any> validate(spec: SheetSpec<T>, principal: Principal, sheet: Sheet, lock: Boolean): List<Checked<T>> {
        val checked = SheetReader.parseRows(spec.columns, spec.keyFields, sheet, spec.zone).map { Checked<T>(it) }
        for (item in checked) {
            val row = item.row
            if (row.errors.isNotEmpty()) continue
            val first = if (spec.keyFields.isNotEmpty()) spec.column(spec.keyFields.first()) else spec.columns.first()
            if (spec.keyFields.isNotEmpty()) {
                item.existing = find(spec, row.values, lock)
                if (item.existing != null && spec.mode == SheetMode.CREATE) {
                    row.errors += rowError(row, first, CellError("exists", "이미 있다"))
                    continue
                }
            }
            if (spec.writeScope.isNotEmpty() && perm.check(principal, spec.writeScope, item.existing) !is Decision.Allowed) {
                row.errors += rowError(row, first, CellError("forbidden", "권한이 없다"))
            }
        }
        return checked
    }

    private fun rowError(row: ParsedRow, column: Column, error: CellError): RowError = SheetReader.rowError(row.number, column, error, row.values[column.field])

    private fun count(job: ImportJob, checked: List<Checked<*>>) {
        job.total = checked.size
        job.invalid = checked.count { it.row.errors.isNotEmpty() }
        job.valid = job.total - job.invalid
        job.errors = checked.flatMap { c -> c.row.errors.map { it.asMap() } }
    }

    // --- 올리기·미리보기 ---

    /** 파일을 받아 미리보기까지 한다(→ validated). 한도 위반은 작업을 만들지 않고 거부. */
    fun <T : Any> upload(principal: Principal, spec: SheetSpec<T>, fileName: String, content: ByteArray): ImportJob {
        perm.require(principal, IMPORT_SCOPE)
        val sheet = SheetReader.read(content, spec.maxRows, spec.maxColumns)
        return tx.execute {
            val job = ImportJob(
                specKey = spec.key, fileName = fileName.take(255), fileHash = sha256(content), content = content,
                createdBy = who(principal), createdAt = KitClock.now(),
            )
            count(job, validate(spec, principal, sheet, lock = false)) // 제목 오류면 작업을 만들지 않는다
            IMPORT.checkInitial(ImportStatus.VALIDATED)
            job.status = ImportStatus.VALIDATED
            em.persist(job)
            em.flush()
            job
        }
    }

    private fun sha256(bytes: ByteArray): String = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }

    private fun load(id: String, lock: Boolean = false): ImportJob? {
        val query = em.createQuery("select j from ImportJob j where j.id = :id", ImportJob::class.java).setParameter("id", id)
        if (lock) query.setLockMode(LockModeType.PESSIMISTIC_WRITE)
        return query.resultList.firstOrNull()
    }

    /** 올린 사람 또는 `sheets.import` 보유자만. 다른 테넌트의 작업은 없는 것과 같다. */
    fun getJob(principal: Principal, jobId: String): ImportJob = tx.execute {
        val job = load(jobId) ?: throw NotFound("가져오기 작업이 없다")
        if (job.createdBy != who(principal) && !Scopes.has(principal.scopes, IMPORT_SCOPE)) throw recorder.deny(IMPORT_SCOPE, "ImportJob", job.id)
        em.detach(job)
        job
    }

    // --- 확정 ---

    private fun guardStatus(status: ImportStatus) = Condition("e.status = :kit_status", mapOf("kit_status" to status))

    internal fun claim(jobId: String): ImportJob = tx.execute {
        val job = load(jobId, lock = true) ?: throw NotFound("가져오기 작업이 없다")
        em.detach(job)
        val at = KitClock.now()
        val leaseOver = job.status == ImportStatus.COMMITTING && (job.lockedUntil == null || !job.lockedUntil!!.isAfter(at))
        if (job.status !in setOf(ImportStatus.UPLOADED, ImportStatus.VALIDATED) && !leaseOver) throw ImportState("확정할 수 없는 상태다: ${job.status.name.lowercase()}")
        val other = em.createQuery("select count(j) from ImportJob j where j.fileHash = :hash and j.committedHash is not null and j.id <> :id", Long::class.javaObjectType)
            .setParameter("hash", job.fileHash).setParameter("id", job.id).singleResult
        if (other > 0) throw AlreadyImported("같은 파일을 이미 확정했다")
        val lease = at.plus(COMMIT_LEASE)
        val claims = job.claims + 1
        // 행 잠금 아래라 guard(읽은 상태)는 늘 참이다. 잡을 때마다 주인 표지를 올린다.
        IMPORT.transition(em, job.id, "commit", guard = guardStatus(job.status), fields = mapOf("lockedUntil" to lease, "claims" to claims))
        job.status = ImportStatus.COMMITTING
        job.lockedUntil = lease
        job.claims = claims
        job
    }

    /** 확정 주인 조건 — 잡을 때의 표지 AND 임대가 살아 있음(다시 잡기가 `<= now` 라 그 여집합 `> now`). `now` 는 쓰는 순간이다. */
    private fun mine(job: ImportJob) = Condition("e.claims = :kit_claims AND e.lockedUntil > :now", mapOf("kit_claims" to job.claims, "now" to KitClock.now()))

    private fun leaseLost() = ImportState("확정 임대가 끝났다 — 다른 확정이 이어받는다")

    private fun saved(job: ImportJob): Map<String, Any?> = linkedMapOf(
        "specKey" to job.specKey, "fileName" to job.fileName, "fileHash" to job.fileHash, "commitMode" to job.commitMode, "total" to job.total, "valid" to job.valid,
        "invalid" to job.invalid, "errors" to job.errors, "createdBy" to job.createdBy, "createdAt" to job.createdAt, "lockedUntil" to job.lockedUntil, "claims" to job.claims,
        "committedAt" to job.committedAt, "committedHash" to job.committedHash, "purgedAt" to job.purgedAt, "error" to job.error,
    )

    fun <T : Any> commit(principal: Principal, spec: SheetSpec<T>, jobId: String, mode: String = "all_or_nothing"): ImportJob {
        perm.require(principal, IMPORT_SCOPE)
        val job = claim(jobId)
        val preview = Triple(job.total, job.valid, job.invalid)
        var outcome = attempt(principal, spec, job, mode, preview)
        if (outcome is Outcome.Constraint) outcome = attempt(principal, spec, job, mode, preview) // 동시 가져오기가 먼저 만들었다 — 새 검증이 `exists` 로 읽는다
        when (outcome) {
            is Outcome.Done -> return outcome.job
            Outcome.Lost -> throw leaseLost()
            is Outcome.Refused -> {
                count(job, outcome.checked)
                release(job, "revert")
                throw if (outcome.changed) RevalidationFailed("다시 검증한 결과가 미리보기와 다르다(정상 ${job.valid}·오류 ${job.invalid})") else ImportInvalid("오류 줄이 ${job.invalid}개 있다")
            }
            Outcome.Already -> {
                job.total = preview.first
                job.valid = preview.second
                job.invalid = preview.third
                release(job, "revert")
                throw AlreadyImported("같은 파일을 이미 확정했다")
            }
            Outcome.Constraint -> {
                job.error = "ConstraintViolation: 동시 가져오기와 겹쳤다"
                release(job, "fail")
                throw AlreadyImported("동시 가져오기와 겹쳤다")
            }
            is Outcome.Failed -> {
                job.total = preview.first
                job.valid = preview.second
                job.invalid = preview.third
                job.error = "${outcome.error.javaClass.simpleName}: ${outcome.error.message}".take(2000)
                release(job, "fail")
                throw outcome.error
            }
        }
    }

    private fun <T : Any> attempt(principal: Principal, spec: SheetSpec<T>, job: ImportJob, mode: String, preview: Triple<Int, Int, Int>): Outcome = tx.execute { status ->
        val importer = principal.copy(via = Via.IMPORT)
        val inherited = AuditContexts.current()
        val context = AuditContext(
            inherited?.requestId ?: Ulid.next(), inherited?.ip.orEmpty(), { importer }, inherited?.anonymousVia.orEmpty(),
            (inherited?.meta ?: emptyMap()) + ("import_job" to job.id),
        )
        try {
            em.savepoint {
                AuditContexts.with(context) {
                    val sheet = SheetReader.read(job.content, spec.maxRows, spec.maxColumns)
                    val checked = validate(spec, principal, sheet, lock = true)
                    val invalid = checked.count { it.row.errors.isNotEmpty() }
                    val changed = Triple(checked.size, checked.size - invalid, invalid) != preview
                    if (mode == "all_or_nothing" && invalid > 0) throw RefusedSignal(checked, changed)
                    for (item in checked) {
                        if (item.row.errors.isNotEmpty()) continue
                        save(spec, importer, item)
                        if (item.row.errors.isNotEmpty() && mode == "all_or_nothing") throw RefusedSignal(checked, true)
                    }
                    count(job, checked)
                    job.commitMode = mode
                    job.committedAt = KitClock.now()
                    job.committedHash = job.fileHash
                    job.lockedUntil = null
                    val done = try {
                        IMPORT.transition(em, job.id, "finish", guard = mine(job), fields = saved(job))
                    } catch (error: RuntimeException) {
                        if (constraint(error)) throw AlreadyImported("같은 파일을 이미 확정했다") else throw error
                    }
                    if (done == 0) throw LostSignal()
                    job.status = ImportStatus.COMMITTED
                    events.emit("sheets.import.committed", job)
                }
            }
            Outcome.Done(job)
        } catch (signal: RefusedSignal) {
            Outcome.Refused(signal.checked, signal.changed)
        } catch (signal: LostSignal) {
            Outcome.Lost
        } catch (signal: ConstraintSignal) {
            if (tainted()) status.setRollbackOnly() // Hibernate 가 이 트랜잭션을 롤백 전용으로 표시했다
            Outcome.Constraint
        } catch (error: AlreadyImported) {
            Outcome.Already
        } catch (error: Exception) {
            if (tainted()) status.setRollbackOnly()
            Outcome.Failed(error)
        }
    }

    private fun tainted(): Boolean = runCatching { em.unwrap(Session::class.java).transaction.rollbackOnly }.getOrDefault(false)

    /** 줄 하나를 savepoint 안에서 저장한다. 실패는 그 줄의 오류로 바꾼다. */
    private fun <T : Any> save(spec: SheetSpec<T>, importer: Principal, item: Checked<T>) {
        val row = item.row
        val first = if (spec.keyFields.isNotEmpty()) spec.column(spec.keyFields.first()) else spec.columns.first()
        val existing = item.existing?.let { attached(spec, it) }
        try {
            em.savepoint { checkNotNull(spec.saveRow).save(importer, row.values, existing) }
        } catch (error: CellError) {
            row.errors += rowError(row, first, error)
        } catch (error: InsufficientScope) {
            row.errors += rowError(row, first, CellError("forbidden", "권한이 없다"))
        } catch (error: NotFound) {
            row.errors += rowError(row, first, CellError("not_found", "참조 대상이 없다"))
        } catch (error: RuntimeException) {
            if (constraint(error)) throw ConstraintSignal()
            throw error
        }
    }

    /** 앞 줄이 실패해 영속성 문맥을 비웠으면 기존 행을 다시 잡는다(이미 잠겨 있다). */
    private fun <T : Any> attached(spec: SheetSpec<T>, entity: T): T {
        if (em.contains(entity)) return entity
        val id = em.entityManagerFactory.persistenceUnitUtil.getIdentifier(entity)
        return em.find(spec.type, id, LockModeType.PESSIMISTIC_WRITE) ?: entity
    }

    /** 확정을 놓는다 — 주인일 때만. 아니면(임대 만료·다시 잡힘) 아무것도 쓰지 않고 `import_state`. */
    private fun release(job: ImportJob, edge: String) {
        val changed = tx.execute {
            IMPORT.transition(
                em, job.id, edge, guard = mine(job),
                fields = mapOf("lockedUntil" to null, "total" to job.total, "valid" to job.valid, "invalid" to job.invalid, "errors" to job.errors, "error" to job.error, "committedHash" to null),
            )
        }
        if (changed == 0) throw leaseLost()
        job.status = if (edge == "revert") ImportStatus.VALIDATED else ImportStatus.FAILED
        job.lockedUntil = null
        job.committedHash = null
    }

    // --- 출구(작업 JSON·오류 파일)의 필드 공개 ---

    /** 줄 값을 볼 수 있나 — 올린 사람, 또는 대상 쓰기 권한(`writeScope`) 보유자. */
    private fun sees(principal: Principal, spec: SheetSpec<*>, job: ImportJob): Boolean =
        job.createdBy == who(principal) || spec.writeScope.isEmpty() || perm.check(principal, spec.writeScope, null) is Decision.Allowed

    /** 보는 사람 몫의 `errors` — 읽을 수 없는 열(내보내기 `visibleColumns` 와 같은 필드 공개)과 줄 값을 볼 수 없는 사람에게는 `value` 를 비운다. */
    fun jobErrors(principal: Principal, spec: SheetSpec<*>, job: ImportJob): List<Map<String, Any?>> {
        val visible = spec.visibleColumns(principal.scopes).map { it.header }.toSet()
        val values = sees(principal, spec, job)
        return job.errors.map { error -> if (!values || error["column"] !in visible) error + ("value" to "") else error }
    }

    /** 작업 JSON(`GET imports/<id>` 의 본문). */
    fun jobJson(principal: Principal, spec: SheetSpec<*>, job: ImportJob): Map<String, Any?> = linkedMapOf(
        "id" to job.id, "spec" to job.specKey, "file_name" to job.fileName, "status" to job.status.wire(), "total" to job.total, "valid" to job.valid,
        "invalid" to job.invalid, "errors" to jobErrors(principal, spec, job), "commit_mode" to job.commitMode.ifEmpty { null },
        "created_at" to job.createdAt.toString(), "committed_at" to job.committedAt?.toString(),
    )

    private fun ImportStatus.wire(): String = name.lowercase()

    // --- 오류 파일·보관 ---

    /**
     * 원본 + 「오류」 열 xlsx. 올린 사람, 또는 `sheets.import` 와 대상 쓰기 권한을 함께 가진 사람만(그 밖 403). 보는 사람이 읽을 수 없는 열(필드 공개)과
     * 시트 밖 열은 뺀다.
     */
    fun errorFile(principal: Principal, spec: SheetSpec<*>, jobId: String): ByteArray {
        val job = getJob(principal, jobId)
        if (!sees(principal, spec, job)) throw recorder.deny(spec.writeScope, "ImportJob", job.id)
        if (job.purgedAt != null) throw NotFound("보관 기간이 지나 파일을 지웠다")
        val sheet = SheetReader.read(job.content, spec.maxRows, spec.maxColumns)
        val visible = spec.visibleColumns(principal.scopes).map { it.header }.toSet()
        val keep = sheet.headers.withIndex().filter { it.value in visible }.map { it.index }
        val byRow = HashMap<Int, MutableList<String>>()
        for (error in job.errors) byRow.getOrPut((error["row"] as Number).toInt()) { mutableListOf() } += "${error["column"]}: ${error["message"]}"
        val width = sheet.headers.size
        val book = SXSSFWorkbook(100)
        book.isCompressTempFiles = true
        try {
            val out = book.createSheet(spec.sheetTitle)
            val dateStyle: CellStyle = book.createCellStyle().also { it.dataFormat = book.createDataFormat().getFormat(Cells.DATETIME_FORMAT) }
            out.createRow(0).let { head -> (keep.map { sheet.headers[it] } + ERROR_HEADER).forEachIndexed { i, h -> head.createCell(i).setCellValue(Cells.clean(h)) } }
            var line = 1
            for ((number, raws) in sheet.rows) {
                val made = out.createRow(line++)
                val values = (0 until width).map { raws.getOrNull(it) }
                (keep.map { values[it] } + Raw(byRow[number]?.joinToString("; ").orEmpty())).forEachIndexed { i, raw ->
                    val cell = made.createCell(i)
                    when (val v = raw?.value) {
                        null -> Unit
                        is BigDecimal -> if (raw.formula) cell.setCellValue(Cells.clean(SheetReader.text(v))) else cell.setCellValue(v.toDouble())
                        is LocalDateTime -> if (raw.formula) cell.setCellValue(Cells.clean(SheetReader.text(v))) else {
                            cell.setCellValue(v)
                            cell.cellStyle = dateStyle
                        }
                        is Boolean -> if (raw.formula) cell.setCellValue(v.toString()) else cell.setCellValue(v)
                        else -> cell.setCellValue(Cells.clean(v.toString())) // 원본의 `=…` 도 글자 칸으로(수식 방지)
                    }
                }
            }
            return ByteArrayOutputStream().also { book.write(it) }.toByteArray()
        } finally {
            book.close()
        }
    }

    /**
     * 문맥 테넌트에서 보관 기간이 지난 작업의 파일을 지운다. 확정 전 작업·임대가 끝난 committing 은 expired(임대가 살아 있는 committing 은 건너뜀).
     * 끝 상태 행은 상태를 바꾸지 않고 내용만 지운다.
     */
    fun purgeExpired(): Int = tx.execute {
        val at = KitClock.now()
        val old = em.createQuery(
            "select j.id as id, j.status as status, j.claims as claims from ImportJob j where j.createdAt < :before and j.purgedAt is null", Tuple::class.java,
        ).setParameter("before", at.minus(retention)).resultList
        var purged = 0
        for (row in old) {
            val id = row.get("id", String::class.java)
            val status = row.get("status", ImportStatus::class.java)
            val claims = row.get("claims", Int::class.javaObjectType)
            val wiped = mapOf<String, Any?>("content" to ByteArray(0), "purgedAt" to at)
            if (status in setOf(ImportStatus.UPLOADED, ImportStatus.VALIDATED, ImportStatus.COMMITTING)) {
                // guard 는 읽은 상태·표지 — 그사이 확정이 잡았으면 0행, 임대가 살아 있는 committing 도 `where` 로 0행이라 건너뛴다.
                val guard = Condition("e.status = :kit_status AND e.claims = :kit_claims", mapOf("kit_status" to status, "kit_claims" to claims))
                if (IMPORT.transition(em, id, "expire", guard = guard, fields = wiped) == 0) continue
            } else {
                em.createQuery("UPDATE ImportJob e SET e.content = :content, e.purgedAt = :purgedAt WHERE e.id = :id")
                    .setParameter("content", ByteArray(0)).setParameter("purgedAt", at).setParameter("id", id).executeUpdate()
            }
            purged++
        }
        em.clear()
        purged
    }
}
