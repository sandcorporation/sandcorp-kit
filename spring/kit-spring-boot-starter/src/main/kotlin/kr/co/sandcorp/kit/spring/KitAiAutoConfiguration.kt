package kr.co.sandcorp.kit.spring

import jakarta.persistence.EntityManager
import jakarta.servlet.http.HttpServletRequest
import kr.co.sandcorp.kit.ai.ActionRegistry
import kr.co.sandcorp.kit.ai.AI_RUNS
import kr.co.sandcorp.kit.ai.AiSlots
import org.springframework.beans.factory.SmartInitializingSingleton
import kr.co.sandcorp.kit.ai.AiBudget
import kr.co.sandcorp.kit.ai.AiEvents
import kr.co.sandcorp.kit.ai.AiJson
import kr.co.sandcorp.kit.ai.AiLedger
import kr.co.sandcorp.kit.ai.AiRun
import kr.co.sandcorp.kit.ai.AiRuntime
import kr.co.sandcorp.kit.ai.AiService
import kr.co.sandcorp.kit.ai.AiSettings
import kr.co.sandcorp.kit.ai.Authored
import kr.co.sandcorp.kit.ai.Connection
import kr.co.sandcorp.kit.ai.DECIDE_SCOPE
import kr.co.sandcorp.kit.ai.Labels
import kr.co.sandcorp.kit.ai.McpProposals
import kr.co.sandcorp.kit.ai.Price
import kr.co.sandcorp.kit.ai.Proposal
import kr.co.sandcorp.kit.ai.ProposalStatus
import kr.co.sandcorp.kit.ai.Proposals
import kr.co.sandcorp.kit.ai.Prompts
import kr.co.sandcorp.kit.ai.Rule
import kr.co.sandcorp.kit.ai.RuleMode
import kr.co.sandcorp.kit.ai.RuleRun
import kr.co.sandcorp.kit.ai.Rules
import kr.co.sandcorp.kit.ai.TargetStore
import kr.co.sandcorp.kit.ai.aiConnections
import kr.co.sandcorp.kit.ai.shownConnection
import kr.co.sandcorp.kit.audit.AuditRecorder
import kr.co.sandcorp.kit.auth.SessionLogin
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.tenancy.Principal
import kr.co.sandcorp.kit.core.tenancy.SESSION_ISSUER
import kr.co.sandcorp.kit.core.tenancy.Tenant
import kr.co.sandcorp.kit.core.tenancy.TenantRuntime
import kr.co.sandcorp.kit.core.tenancy.TenantStatus
import kr.co.sandcorp.kit.core.outbound.allowedOrigins
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.mcp.ProposalQueue
import kr.co.sandcorp.kit.mcp.ToolRegistry
import kr.co.sandcorp.kit.perm.EffectiveScopes
import kr.co.sandcorp.kit.perm.Perm
import kr.co.sandcorp.kit.perm.requirePrincipal
import kr.co.sandcorp.kit.notify.NotifySlots
import org.slf4j.LoggerFactory
import org.springframework.beans.factory.ObjectProvider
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
import org.springframework.jdbc.core.JdbcTemplate
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import org.springframework.web.bind.annotation.GetMapping
import org.springframework.web.bind.annotation.PatchMapping
import org.springframework.web.bind.annotation.PathVariable
import org.springframework.web.bind.annotation.PostMapping
import org.springframework.web.bind.annotation.RequestBody
import org.springframework.web.bind.annotation.RequestMapping
import org.springframework.web.bind.annotation.RequestParam
import org.springframework.web.bind.annotation.RestController
import java.math.BigDecimal
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.TimeUnit

/** 모델 단가(USD / 100만 토큰) — `sandcorp.kit.ai.prices."<제공자:모델>".input` 따위. */
/** 설정을 매번 읽는 창구 — 시험이 속성을 바꾸면 바로 보인다. */
class AiSettingsHolder(private val props: KitAiProperties) {
    fun get(): AiSettings = props.settings()
}

class KitAiPrice {
    var input: BigDecimal = BigDecimal.ZERO
    var output: BigDecimal = BigDecimal.ZERO
    var cached: BigDecimal? = null
}

/** `sandcorp.kit.ai.*` — AI 실행·승인 큐·규칙. `enabled=true` 가 있어야 켜진다. */
@ConfigurationProperties("sandcorp.kit.ai")
class KitAiProperties {
    var enabled: Boolean = false

    /** 용도 → `제공자:모델` 목록(앞이 기본, 뒤는 대체). 용도 `a.b` 의 경로가 없으면 `a` 를 찾는다. */
    var routes: Map<String, List<String>> = emptyMap()
    var prices: Map<String, KitAiPrice> = emptyMap()
    var krwPerUsd: BigDecimal = BigDecimal(1400)
    var monthlyLimitKrw: BigDecimal = BigDecimal(50000)
    var budgetTz: String = "Asia/Seoul"
    var maxTokens: Int = 1024
    var storeInput: Boolean = false
    var ruleMaxDepth: Int = 3
    var proposalTtlHours: Long = 72
    var executeLeaseSeconds: Long = 300
    var labels: Map<String, String> = emptyMap()

    /** 규칙 처리·제안 실행·시한 지난 예약 확정 반복(매분). */
    var workersEnabled: Boolean = true

    fun settings(): AiSettings = AiSettings(
        routes = routes,
        prices = prices.mapValues { (_, p) -> Price(p.input, p.output, p.cached ?: p.input) },
        krwPerUsd = krwPerUsd,
        monthlyLimitKrw = monthlyLimitKrw,
        budgetTz = budgetTz,
        maxTokens = maxTokens,
        storeInput = storeInput,
        ruleMaxDepth = ruleMaxDepth,
        proposalTtlHours = proposalTtlHours,
        executeLeaseSeconds = executeLeaseSeconds,
        labels = labels,
    )
}

/** AI 사건(`ai.run.completed`·`ai.proposal.created|decided|executed`·`ai.rule.toggled`) — 앱이 `@EventListener` 로 받는다. */
data class KitAiEvent(val name: String, val id: String)

/** AI 조립 — 설정·장부·서비스·승인 큐·규칙·워커. */
@AutoConfiguration(after = [KitAutoConfiguration::class, KitMcpAutoConfiguration::class])
@ConditionalOnProperty(prefix = "sandcorp.kit.ai", name = ["enabled"], havingValue = "true")
@AutoConfigurationPackage(basePackages = ["kr.co.sandcorp.kit.ai"]) // AI 엔티티를 JPA 가 읽게 한다
@EnableConfigurationProperties(KitAiProperties::class)
class KitAiAutoConfiguration {
    /** 제공자 슬롯·실행 전이표는 늦게 만들어진다 — 봉인(앱 준비 끝) 전에 만든다. */
    @Bean
    fun kitAiRegistries(): SmartInitializingSingleton = SmartInitializingSingleton { touchRegistries(AiSlots.PROVIDER, AI_RUNS) }

    @Bean
    @ConditionalOnMissingBean
    fun aiSettings(props: KitAiProperties): AiSettingsHolder = AiSettingsHolder(props)

    @Bean
    @ConditionalOnMissingBean
    fun aiEvents(publisher: ApplicationEventPublisher): AiEvents = AiEvents { name, id -> publisher.publishEvent(KitAiEvent(name, id)) }

    @Bean
    @ConditionalOnMissingBean
    fun actionRegistry(): ActionRegistry = ActionRegistry()

    @Bean
    @ConditionalOnMissingBean
    fun targetStore(em: EntityManager): TargetStore = TargetStore(em)

    @Bean
    @ConditionalOnMissingBean
    fun authored(em: EntityManager, targets: TargetStore): Authored = Authored(em, targets)

    @Bean
    @ConditionalOnMissingBean
    fun prompts(em: EntityManager, transactions: PlatformTransactionManager): Prompts = Prompts(em, transactions)

    @Bean
    @ConditionalOnMissingBean
    fun aiLedger(em: EntityManager, transactions: PlatformTransactionManager, holder: AiSettingsHolder, events: AiEvents): AiLedger = AiLedger(em, transactions, holder::get, events)

    @Bean
    @ConditionalOnMissingBean
    fun aiService(ledger: AiLedger, prompts: Prompts, resolver: KitSlotResolver, holder: AiSettingsHolder, kit: KitProperties): AiService {
        AiRuntime.routeProviders = { holder.get().routeProviders() }
        AiRuntime.allow = { allowedOrigins(kit.outbound.allow) }
        return AiService(ledger, prompts, resolver, holder::get)
    }

    @Bean
    @ConditionalOnMissingBean
    fun proposals(
        em: EntityManager, transactions: PlatformTransactionManager, perm: Perm, recorder: AuditRecorder, effective: EffectiveScopes,
        actions: ActionRegistry, targets: TargetStore, holder: AiSettingsHolder, events: AiEvents,
    ): Proposals = Proposals(em, transactions, perm, recorder, effective, actions, targets, holder::get, events)

    @Bean
    @ConditionalOnMissingBean
    fun rules(
        em: EntityManager, transactions: PlatformTransactionManager, perm: Perm, recorder: AuditRecorder, proposals: Proposals, service: AiService,
        actions: ActionRegistry, holder: AiSettingsHolder, events: AiEvents,
    ): Rules = Rules(em, transactions, perm, recorder, proposals, service, actions, holder::get, events)

    /** MCP 사람 승인 도구가 제안을 만드는 길(origin=mcp). */
    @Bean
    @ConditionalOnMissingBean(ProposalQueue::class)
    fun mcpProposals(proposals: Proposals): ProposalQueue = McpProposals(proposals)

    @Bean
    @ConditionalOnMissingBean
    fun aiJson(actions: ActionRegistry, holder: AiSettingsHolder): AiJson = AiJson(actions, Labels(holder::get))

    @Bean
    @ConditionalOnProperty(prefix = "sandcorp.kit.ai", name = ["workers-enabled"], havingValue = "true", matchIfMissing = true)
    fun aiWorkerLoop(em: EntityManager, transactions: PlatformTransactionManager, rules: Rules, proposals: Proposals, ledger: AiLedger): KitAiWorkerLoop =
        KitAiWorkerLoop(em, transactions, rules, proposals, ledger)
}

/** 매분 테넌트마다: 규칙 걸림 처리(`ai.rules`)·제안 만료와 실행 이어 하기(`ai.proposals`), 5분마다 시한 지난 예약 확정(`ai.settle_stale`). */
class KitAiWorkerLoop(
    private val em: EntityManager,
    transactions: PlatformTransactionManager,
    private val rules: Rules,
    private val proposals: Proposals,
    private val ledger: AiLedger,
) : SmartLifecycle {
    private val log = LoggerFactory.getLogger("sandcorp.kit.ai")
    private val tx = TransactionTemplate(transactions)
    private var executor: ScheduledExecutorService? = null
    private var ticks = 0

    /** 한 바퀴 — 활성 테넌트마다 처리한 건수를 돌려준다. */
    fun runOnce(settle: Boolean = false): Map<String, Int> {
        val tenants = tx.execute { em.createQuery("select t from Tenant t where t.status = :s", Tenant::class.java).setParameter("s", TenantStatus.ACTIVE).resultList.map { it.ref() } }.orEmpty()
        var processed = 0
        var executed = 0
        var settled = 0
        for (ref in tenants) {
            runCatching {
                TenantRuntime.with(ref) {
                    processed += rules.processDue()["processed"] ?: 0
                    executed += proposals.sweep()["executed"] ?: 0
                    if (settle) settled += ledger.settleStale()
                }
            }.onFailure { log.error("AI 워커 실패(${ref.slug})", it) }
        }
        return mapOf("processed" to processed, "executed" to executed, "settled" to settled)
    }

    override fun start() {
        executor = Executors.newSingleThreadScheduledExecutor { r -> Thread(r, "kit-ai-worker").also { it.isDaemon = true } }.also {
            it.scheduleWithFixedDelay({ runCatching { runOnce(settle = ticks++ % 5 == 0) }.onFailure { e -> log.error("AI 워커 실패", e) } }, 60, 60, TimeUnit.SECONDS)
        }
    }

    override fun stop() {
        executor?.shutdownNow()
        executor = null
    }

    override fun isRunning(): Boolean = executor != null
}

@AutoConfiguration(after = [KitAiAutoConfiguration::class], before = [KitWebAutoConfiguration::class])
@ConditionalOnProperty(prefix = "sandcorp.kit.ai", name = ["enabled"], havingValue = "true")
@ConditionalOnWebApplication(type = ConditionalOnWebApplication.Type.SERVLET)
class KitAiWebAutoConfiguration {
    @Bean
    fun kitAiController(
        em: EntityManager, perm: Perm, proposals: Proposals, rules: Rules, json: AiJson, holder: AiSettingsHolder, resolver: KitSlotResolver, jdbc: ObjectProvider<JdbcTemplate>, login: ObjectProvider<SessionLogin>,
    ): KitAiController = KitAiController(em, perm, proposals, rules, json, holder::get, resolver, jdbc.ifAvailable, login.ifAvailable)
}

/**
 * AI HTTP(`spec/modules/ai.md` 「HTTP」) — `/kit/ai/`. 결정(approve·reject)은 키트 웹 세션 + 최근 인증(10분)만 — 토큰은 403 `session_required`.
 * `GET runs`·`budget`·`proposals`·`rules`·`rules/{id}/runs`·`connections`, `POST proposals/{id}/approve|reject`, `PATCH rules/{id}`.
 */
@RestController
@RequestMapping("/kit/ai")
class KitAiController(
    private val em: EntityManager,
    private val perm: Perm,
    private val proposals: Proposals,
    private val rules: Rules,
    private val json: AiJson,
    private val settings: () -> AiSettings,
    private val resolver: KitSlotResolver,
    private val jdbc: JdbcTemplate?,
    private val login: SessionLogin?,
) {
    private fun principal(request: HttpServletRequest): Principal = requirePrincipal(request.kitPrincipal())

    private fun read(request: HttpServletRequest): Principal = principal(request).also { perm.require(it, "ai.read") }

    /** 세션 주체면 최근 인증을 요구한다. 토큰 주체는 서비스가 `session_required` 로 거부한다. */
    private fun decider(request: HttpServletRequest): Principal = principal(request).also { recent(it, request) }

    private fun recent(principal: Principal, request: HttpServletRequest) {
        if (principal.iss == SESSION_ISSUER) login?.requireRecentAuth(HttpAuthSession(request))
    }

    private fun text(body: Map<String, Any?>, key: String, required: Boolean = false): String? {
        val value = body[key]
        if (value == null && !required) return null
        return value as? String ?: throw InvalidArgs("$key 는 문자열이다", fields = mapOf(key to listOf(if (value == null) "required" else "invalid")))
    }

    private fun version(body: Map<String, Any?>): Int? {
        val value = body["version"] ?: return null
        if (value !is Int) throw InvalidArgs("version 은 정수다", fields = mapOf("version" to listOf("invalid")))
        return value
    }

    private fun only(body: Map<String, Any?>, allowed: Set<String>): Map<String, Any?> {
        val unknown = body.keys - allowed
        if (unknown.isNotEmpty()) throw InvalidArgs("모르는 키가 있다", fields = unknown.associateWith { listOf("not_allowed") })
        return body
    }

    @GetMapping("/runs")
    fun runs(@RequestParam(required = false) purpose: String?, @RequestParam(required = false) status: String?, request: HttpServletRequest): Map<String, Any?> {
        read(request)
        val query = em.createQuery(
            "select r from AiRun r where (:purpose is null or r.purpose = :purpose) order by r.createdAt desc, r.id desc", AiRun::class.java,
        ).setParameter("purpose", purpose).setMaxResults(200)
        val found = query.resultList.filter { status == null || it.status.name.lowercase() == status }.take(50)
        return mapOf("data" to found.map(json::run))
    }

    @GetMapping("/budget")
    fun budget(request: HttpServletRequest): Map<String, Any?> {
        read(request)
        val month = settings().monthOf(KitClock.now())
        val row = em.createQuery("select b from AiBudget b where b.month = :m", AiBudget::class.java).setParameter("m", month).resultList.firstOrNull()
        return linkedMapOf("month" to month, "limit_krw" to settings().monthlyLimitKrw.toPlainString(), "spent_krw" to (row?.spent?.toPlainString() ?: "0"), "reserved_krw" to (row?.reserved?.toPlainString() ?: "0"))
    }

    @GetMapping("/proposals")
    fun proposalList(@RequestParam("filter[status]", required = false) status: String?, request: HttpServletRequest): Map<String, Any?> {
        perm.require(principal(request), DECIDE_SCOPE)
        if (status != null && status !in setOf("pending", "approved", "rejected", "expired", "executing", "executed", "failed")) throw InvalidArgs("모르는 상태", fields = mapOf("filter[status]" to listOf("invalid")))
        val found = em.createQuery("select p from Proposal p where (:s is null or p.status = :s) order by p.createdAt desc, p.id desc", Proposal::class.java).setParameter("s", status).setMaxResults(50).resultList
        return mapOf("data" to found.map(json::proposal))
    }

    @PostMapping("/proposals/{id}/approve")
    fun approve(@PathVariable id: String, @RequestBody(required = false) raw: Map<String, Any?>?, request: HttpServletRequest): Map<String, Any?> {
        val principal = decider(request)
        val body = only(raw ?: emptyMap(), setOf("draft_text", "version", "note"))
        return json.proposal(proposals.approve(principal, id, text(body, "draft_text"), version(body), text(body, "note") ?: ""))
    }

    @PostMapping("/proposals/{id}/reject")
    fun reject(@PathVariable id: String, @RequestBody(required = false) raw: Map<String, Any?>?, request: HttpServletRequest): Map<String, Any?> {
        val principal = decider(request)
        val body = only(raw ?: emptyMap(), setOf("note", "version"))
        return json.proposal(proposals.reject(principal, id, text(body, "note", required = true).orEmpty(), version(body)))
    }

    @GetMapping("/rules")
    fun ruleList(request: HttpServletRequest): Map<String, Any?> {
        read(request)
        val found = em.createQuery("select r from Rule r order by r.name, r.id", Rule::class.java).resultList
        return mapOf("data" to found.map { json.rule(it, rules.stats(it)) })
    }

    @PatchMapping("/rules/{id}")
    fun ruleUpdate(@PathVariable id: Long, @RequestBody(required = false) raw: Map<String, Any?>?, request: HttpServletRequest): Map<String, Any?> {
        val principal = principal(request)
        val body = only(raw ?: emptyMap(), setOf("enabled", "mode", "version"))
        val enabled = body["enabled"]
        if (enabled != null && enabled !is Boolean) throw InvalidArgs("enabled 는 참/거짓", fields = mapOf("enabled" to listOf("invalid")))
        val mode = text(body, "mode")
        if (mode == RuleMode.AUTO) recent(principal, request)
        val rule = rules.setRule(principal, id, enabled, mode, version(body))
        return json.rule(rule, rules.stats(rule))
    }

    @GetMapping("/rules/{id}/runs")
    fun ruleRuns(@PathVariable id: Long, request: HttpServletRequest): Map<String, Any?> {
        read(request)
        val rule = rules.load(id)
        val found = em.createQuery("select r from RuleRun r where r.rule.id = :r order by r.createdAt desc, r.id desc", RuleRun::class.java).setParameter("r", rule.id).setMaxResults(50).resultList
        return mapOf("data" to found.map(json::ruleRun))
    }

    /** 연결 목록 — MCP(동의가 살아 있는 클라이언트)·알림 채널 어댑터·AI 제공자. 비밀은 싣지 않는다. */
    @GetMapping("/connections")
    fun connections(request: HttpServletRequest): Map<String, Any?> {
        read(request)
        val labels = Labels(settings)
        return mapOf("data" to (mcpConnections() + notifyConnections() + aiConnections(settings(), resolver)).map { shownConnection(it, labels) })
    }

    private fun mcpConnections(): List<Connection> {
        val db = jdbc ?: return emptyList()
        data class Row(val clientId: Long, val publicId: String, val name: String, val firstParty: Boolean, val active: Boolean, val scopes: String, val user: String)
        val rows = db.query(
            "select c.id, c.client_id, c.name, c.first_party, c.active, k.scopes, k.user_id from kit_auth_consent k join kit_auth_oauthclient c on c.id = k.client_id " +
                "where k.tenant_id = ? and k.revoked_at is null order by c.id, k.id",
            { rs, _ -> Row(rs.getLong(1), rs.getString(2), rs.getString(3), rs.getBoolean(4), rs.getBoolean(5), rs.getString(6), rs.getString(7)) },
            TenantRuntime.current().id,
        )
        val mapper = tools.jackson.databind.json.JsonMapper.builder().build()
        return rows.groupBy { it.clientId }.values.map { group ->
            val first = group.first()
            val scopes = group.flatMap { row -> mapper.readValue(row.scopes, List::class.java).map { it.toString() } }.toSortedSet().toList()
            Connection("mcp", first.name.ifEmpty { first.publicId }, if (first.active) "active" else "disabled", scopes, mapOf("client_id" to first.publicId, "first_party" to first.firstParty, "users" to group.map { it.user }.toSet().size))
        }
    }

    private fun notifyConnections(): List<Connection> = NotifySlots.CHANNEL.keys.orEmpty().sorted().map { kind ->
        val binding = resolver.describe(NotifySlots.CHANNEL, kind)
        Connection("notify", kind, if (binding.fake) "fake" else "configured", emptyList(), mapOf("adapter" to binding.adapter))
    }
}

/** 시스템 점검 도구 — `kit_ai.E001·E002·E003`. 기동 때 앱이 부른다. */
class KitAiChecks(private val settings: () -> AiSettings, private val resolver: KitSlotResolver, private val tools: ToolRegistry?, private val actions: ActionRegistry) {
    fun problems(): List<String> = kr.co.sandcorp.kit.ai.AiChecks.routes(settings(), resolver) + (tools?.let { kr.co.sandcorp.kit.ai.AiChecks.approvalTools(it.all(), actions) } ?: emptyList())
}
