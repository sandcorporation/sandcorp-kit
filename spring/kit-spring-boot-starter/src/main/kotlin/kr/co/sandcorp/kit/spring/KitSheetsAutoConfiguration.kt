package kr.co.sandcorp.kit.spring

import jakarta.persistence.EntityManager
import jakarta.servlet.http.HttpServletRequest
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.core.errors.ErrorBoundary
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.tenancy.Tenant
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantService
import kr.co.sandcorp.kit.core.tenancy.TenantStatus
import kr.co.sandcorp.kit.perm.Perm
import kr.co.sandcorp.kit.perm.requirePrincipal
import kr.co.sandcorp.kit.sheets.COMMIT_MODES
import kr.co.sandcorp.kit.sheets.IMPORT
import org.springframework.beans.factory.SmartInitializingSingleton
import kr.co.sandcorp.kit.sheets.FileTooLarge
import kr.co.sandcorp.kit.sheets.ImportService
import kr.co.sandcorp.kit.sheets.MAX_BYTES
import kr.co.sandcorp.kit.sheets.SheetRegistry
import kr.co.sandcorp.kit.sheets.SheetsEvents
import kr.co.sandcorp.kit.sheets.XLSX_TYPE
import org.slf4j.LoggerFactory
import org.springframework.boot.autoconfigure.AutoConfiguration
import org.springframework.boot.autoconfigure.AutoConfigurationPackage
import org.springframework.boot.autoconfigure.condition.ConditionalOnMissingBean
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty
import org.springframework.boot.autoconfigure.condition.ConditionalOnWebApplication
import org.springframework.boot.context.properties.ConfigurationProperties
import org.springframework.boot.context.properties.EnableConfigurationProperties
import org.springframework.context.ApplicationEventPublisher
import org.springframework.context.SmartLifecycle
import org.springframework.context.annotation.Bean
import org.springframework.http.HttpHeaders
import org.springframework.http.MediaType
import org.springframework.http.ResponseEntity
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import org.springframework.web.bind.annotation.ExceptionHandler
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestBody
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import org.springframework.web.bind.annotation.RestControllerAdvice
import org.springframework.web.multipart.MaxUploadSizeExceededException
import org.springframework.web.multipart.MultipartFile
import java.time.Duration
import java.time.LocalDateTime
import java.time.ZoneId
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit

/** `sandcorp.kit.sheets.*` — 엑셀 가져오기·내보내기. `enabled=true` 가 있어야 켜진다. */
@ConfigurationProperties("sandcorp.kit.sheets")
class KitSheetsProperties {
    var enabled: Boolean = false

    /** 원본·오류 파일 보관 일수(기본 7일). */
    var importRetentionDays: Long = 7

    /** 보관 기간이 지난 파일을 매일 03:40(Asia/Seoul)에 지운다. */
    var purgeEnabled: Boolean = true
}

/** 가져오기 확정 사건(`sheets.import.committed`) — 확정과 같은 트랜잭션 안에서 나간다. 앱이 `@EventListener` 로 받는다. */
data class SheetsImportCommitted(val jobId: String, val specKey: String)

/** 시트 조립 — 시트 등록부·가져오기 서비스·사건·보관 삭제. */
@AutoConfiguration(after = [KitAutoConfiguration::class])
@ConditionalOnProperty(prefix = "sandcorp.kit.sheets", name = ["enabled"], havingValue = "true")
@AutoConfigurationPackage(basePackages = ["kr.co.sandcorp.kit.sheets"]) // 가져오기 작업 엔티티를 JPA 가 읽게 한다
@EnableConfigurationProperties(KitSheetsProperties::class)
class KitSheetsAutoConfiguration {
    /** 가져오기 전이표는 늦게 만들어진다 — 봉인(앱 준비 끝) 전에 만든다. */
    @Bean
    fun kitSheetsRegistries(): SmartInitializingSingleton = SmartInitializingSingleton { touchRegistries(IMPORT) }

    @Bean
    @ConditionalOnMissingBean
    fun sheetRegistry(): SheetRegistry = SheetRegistry()

    @Bean
    @ConditionalOnMissingBean
    fun sheetsEvents(publisher: ApplicationEventPublisher): SheetsEvents = SheetsEvents { _, job -> publisher.publishEvent(SheetsImportCommitted(job.id, job.specKey)) }

    @Bean
    @ConditionalOnMissingBean
    fun importService(em: EntityManager, transactions: PlatformTransactionManager, perm: Perm, recorder: AuditRecorder, events: SheetsEvents, props: KitSheetsProperties): ImportService =
        ImportService(em, transactions, perm, recorder, events, Duration.ofDays(props.importRetentionDays))

    @Bean
    @ConditionalOnProperty(prefix = "sandcorp.kit.sheets", name = ["purge-enabled"], havingValue = "true", matchIfMissing = true)
    fun sheetsPurgeLoop(service: ImportService, em: EntityManager, transactions: PlatformTransactionManager): KitSheetsPurgeLoop = KitSheetsPurgeLoop(service, em, transactions)
}

/** 매일 03:40 에 테넌트마다 보관 기간이 지난 가져오기 파일을 지운다(`spec/modules/sheets.md` 「보관」). */
class KitSheetsPurgeLoop(private val service: ImportService, private val em: EntityManager, transactions: PlatformTransactionManager) : SmartLifecycle {
    private val log = LoggerFactory.getLogger("sandcorp.kit.sheets")
    private val tx = TransactionTemplate(transactions)
    private var executor: ScheduledExecutorService? = null

    /** 한 바퀴 — 활성 테넌트마다 지운 수를 더해 돌려준다. */
    fun runOnce(): Int {
        val tenants = tx.execute { em.createQuery("select t from Tenant t where t.status = :s", Tenant::class.java).setParameter("s", TenantStatus.ACTIVE).resultList.map { it.ref() } }.orEmpty()
        return tenants.sumOf { ref ->
            runCatching { TenantRuntime.with(ref) { service.purgeExpired() } }.onFailure { log.error("가져오기 보관 삭제 실패(${ref.slug})", it) }.getOrDefault(0)
        }
    }

    override fun start() {
        val zone = ZoneId.of("Asia/Seoul")
        val now = LocalDateTime.now(zone)
        var next = now.toLocalDate().atTime(3, 40)
        if (!next.isAfter(now)) next = next.plusDays(1)
        val delay = Duration.between(now, next).toMinutes()
        executor = Executors.newSingleThreadScheduledExecutor { r -> Thread(r, "kit-sheets-purge").also { it.isDaemon = true } }.also {
            it.scheduleAtFixedRate({ runCatching { runOnce() }.onFailure { e -> log.error("가져오기 보관 삭제 실패", e) } }, delay, 24 * 60, TimeUnit.MINUTES)
        }
    }

    override fun stop() {
        executor?.shutdownNow()
        executor = null
    }

    override fun isRunning(): Boolean = executor != null
}

@AutoConfiguration(after = [KitSheetsAutoConfiguration::class], before = [KitWebAutoConfiguration::class])
@ConditionalOnProperty(prefix = "sandcorp.kit.sheets", name = ["enabled"], havingValue = "true")
@ConditionalOnWebApplication(type = ConditionalOnWebApplication.Type.SERVLET)
class KitSheetsWebAutoConfiguration {
    @Bean
    fun kitSheetsController(service: ImportService, registry: SheetRegistry): KitSheetsController = KitSheetsController(service, registry)

    @Bean
    fun kitSheetsErrorAdvice(boundary: ErrorBoundary): KitSheetsErrorAdvice = KitSheetsErrorAdvice(boundary)
}

/** 업로드가 컨테이너의 한도를 넘으면 `413 file_too_large` 로 답한다(규약의 올리기 한도 10MB). */
@RestControllerAdvice
class KitSheetsErrorAdvice(private val boundary: ErrorBoundary) {
    @ExceptionHandler(MaxUploadSizeExceededException::class)
    fun tooLarge(error: MaxUploadSizeExceededException): ResponseEntity<Map<String, Any>> {
        val answer = boundary.httpAnswer(FileTooLarge("파일은 ${MAX_BYTES / (1024 * 1024)}MB 까지").also { it.initCause(error) })
        return ResponseEntity.status(answer.status).body(answer.body)
    }
}

/**
 * 가져오기 HTTP(`spec/modules/sheets.md` 「가져오기」) — `/kit/sheets/`.
 * `POST specs/{key}/imports`(multipart `file`) → 201 · `GET imports/{id}` · `POST imports/{id}/commit` `{"mode"}` · `GET imports/{id}/errors.xlsx`.
 * 업로드 한도는 컨테이너 설정(`spring.servlet.multipart.max-file-size`, 10MB 보다 크게)에서 받고 10MB 초과는 읽기 전에 `file_too_large` 로 거부한다.
 */
@RestController
@RequestMapping("/kit/sheets")
class KitSheetsController(private val service: ImportService, private val registry: SheetRegistry) {
    private fun spec(key: String) = registry.registered(key) ?: throw NotFound("가져오기 시트가 없다")

    @PostMapping("/specs/{key}/imports")
    fun upload(@PathVariable key: String, @RequestParam("file", required = false) file: MultipartFile?, request: HttpServletRequest): ResponseEntity<Map<String, Any?>> {
        val spec = spec(key)
        val principal = requirePrincipal(request.kitPrincipal())
        if (file == null) throw InvalidArgs("file 이 필요하다", fields = mapOf("file" to listOf("required")))
        if (file.size > MAX_BYTES) throw FileTooLarge("파일은 ${MAX_BYTES / (1024 * 1024)}MB 까지") // 읽기 전에 거부
        val job = service.upload(principal, spec, file.originalFilename.orEmpty(), file.bytes)
        return ResponseEntity.status(201).body(service.jobJson(principal, spec, job))
    }

    @GetMapping("/imports/{id}")
    fun detail(@PathVariable id: String, request: HttpServletRequest): Map<String, Any?> {
        val principal = requirePrincipal(request.kitPrincipal())
        val job = service.getJob(principal, id)
        return service.jobJson(principal, spec(job.specKey), job)
    }

    @PostMapping("/imports/{id}/commit")
    fun commit(@PathVariable id: String, @RequestBody(required = false) body: Map<String, Any?>?, request: HttpServletRequest): Map<String, Any?> {
        val principal = requirePrincipal(request.kitPrincipal())
        val mode = (body ?: emptyMap())["mode"] ?: "all_or_nothing"
        if (mode !in COMMIT_MODES) throw InvalidArgs("mode 가 틀렸다", fields = mapOf("mode" to listOf("invalid_choice")))
        val job = service.getJob(principal, id)
        val spec = spec(job.specKey)
        return service.jobJson(principal, spec, service.commit(principal, spec, id, mode as String))
    }

    @GetMapping("/imports/{id}/errors.xlsx")
    fun errors(@PathVariable id: String, request: HttpServletRequest): ResponseEntity<ByteArray> {
        val principal = requirePrincipal(request.kitPrincipal())
        val job = service.getJob(principal, id)
        val content = service.errorFile(principal, spec(job.specKey), id)
        return ResponseEntity.ok()
            .contentType(MediaType.parseMediaType(XLSX_TYPE))
            .header(HttpHeaders.CONTENT_DISPOSITION, "attachment; filename=\"${job.specKey}-errors-${job.id}.xlsx\"")
            .body(content)
    }
}
