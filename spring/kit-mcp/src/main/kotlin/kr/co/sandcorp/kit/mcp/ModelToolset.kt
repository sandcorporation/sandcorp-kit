package kr.co.sandcorp.kit.mcp

import jakarta.persistence.Column
import jakarta.persistence.EntityManager
import jakarta.persistence.EntityNotFoundException
import kr.co.sandcorp.kit.core.errors.InvalidArgs
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.listing.CursorSigner
import kr.co.sandcorp.kit.core.listing.ListSpec
import kr.co.sandcorp.kit.core.listing.Secret
import kr.co.sandcorp.kit.core.listing.camelOf
import kr.co.sandcorp.kit.core.scopes.Scopes
import kr.co.sandcorp.kit.core.tenancy.Principal
import org.springframework.transaction.PlatformTransactionManager
import org.springframework.transaction.support.TransactionTemplate
import java.math.BigDecimal
import java.time.Instant
import java.time.LocalDate
import java.time.LocalTime
import java.util.UUID
import kotlin.reflect.KProperty1
import kotlin.reflect.full.findAnnotation
import kotlin.reflect.full.memberProperties
import kotlin.reflect.jvm.javaField

const val DEFAULT_PAGE_SIZE = 20
const val MAX_TOOL_PAGE_SIZE = 50

/** 전용 동작 하나(상태 전이 등). [run] 은 업무 서비스 함수 — `(주체, 행 번호, 동작 인자)` 를 받아 바뀐 엔티티를 돌려준다. */
class ModelAction<T : Any>(
    val name: String,
    val scope: String,
    val args: List<ArgSpec> = emptyList(),
    val description: String = "",
    val confirm: Boolean = false,
    val destructive: Boolean = false,
    val run: (Principal, Any, ToolArgs) -> T,
)

/**
 * 모델 도구 묶음(spec/modules/mcp.md 「모델 도구」) — 엔티티 하나와 목록 정의([ListSpec])에서 `list_<복수>`·`get_<단수>`·`update_<단수>`·
 * `create_<단수>`·`<동작>_<단수>` 를 만든다. 목록 정의의 허용 목록·필드 공개를 그대로 쓰고, 쪽 넘김은 keyset([signer]).
 * 쓰기 필드는 구체 컬럼만(연관·기본 키·갱신 불가·`@Secret` 은 등록 오류). 상태·금액은 [actions] 로.
 *
 * [update]·[create] 는 업무 서비스 함수다 — 바뀐 값은 쓰기 필드 이름(`starts_at`)의 사전으로 받고, 서비스가 없는 행에 [NotFound] 를 던진다.
 * `create` 는 보낸 값만 받는다(필수 여부는 서비스가 정한다).
 */
class ModelToolset<T : Any>(
    private val em: EntityManager,
    private val type: Class<T>,
    private val spec: ListSpec<T>,
    private val scopes: Map<String, String>,
    private val signer: CursorSigner,
    transactions: PlatformTransactionManager,
    private val writeFields: List<String> = emptyList(),
    private val update: ((Principal, Any, Map<String, Any?>) -> T)? = null,
    private val create: ((Principal, Map<String, Any?>) -> T)? = null,
    private val actions: List<ModelAction<T>> = emptyList(),
    private val confirm: Set<String> = emptySet(),
    singular: String = "",
    plural: String = "",
    private val label: String = type.simpleName.lowercase(),
) : McpTools {
    private val singular = singular.ifEmpty { type.simpleName.lowercase() }
    private val plural = plural.ifEmpty { this.singular + "s" }
    private val idType: Class<*> = em.metamodel.entity(type).idType.javaType.let(::wrap)
    private val columns: Map<String, Column> = writeFields.associateWith(::writable)
    private val reading = TransactionTemplate(transactions).apply { isReadOnly = true }

    /** 읽기는 읽기 전용 트랜잭션 안에서 — 엔티티 필터(테넌트)가 세션에 걸린다. 쓰기는 서비스 함수가 자기 트랜잭션을 연다. */
    private fun <R> read(block: () -> R): R = reading.execute { block() }

    private class Column(val type: ArgType, val nullable: Boolean, val enumType: Class<*>?)

    init {
        for (key in listOf("read") + if (writeFields.isNotEmpty()) listOf("write") else emptyList()) {
            if (!Scopes.isScope(scopes[key].orEmpty())) throw KitConfigError("ModelToolset: scopes['$key'] 가 구체 스코프가 아니다")
        }
        for (confirmed in confirm) require(confirmed == "create" || confirmed == "update") { "ModelToolset: confirm 은 create·update 만 둔다 ('$confirmed')" }
    }

    private fun wrap(javaType: Class<*>): Class<*> = when (javaType) {
        java.lang.Integer.TYPE -> Int::class.javaObjectType
        java.lang.Long.TYPE -> Long::class.javaObjectType
        java.lang.Boolean.TYPE -> Boolean::class.javaObjectType
        java.lang.Double.TYPE -> Double::class.javaObjectType
        java.lang.Float.TYPE -> Float::class.javaObjectType
        else -> javaType
    }

    private fun property(name: String): KProperty1<T, *>? = type.kotlin.memberProperties.firstOrNull { it.name == camelOf(name) }

    private fun writable(name: String): Column {
        fun fail(text: String): Nothing = throw KitConfigError("ModelToolset: $text '$name'")
        val attribute = runCatching { em.metamodel.entity(type).getAttribute(camelOf(name)) }.getOrNull() ?: fail("없는 쓰기 필드")
        val property = property(name) ?: fail("없는 쓰기 필드")
        if (attribute.isAssociation || attribute.isCollection || (attribute as? jakarta.persistence.metamodel.SingularAttribute<*, *>)?.isId == true) {
            fail("쓸 수 없는 필드(FK·기본 키는 actions 로)")
        }
        val column = property.javaField?.getAnnotation(jakarta.persistence.Column::class.java)
        if (column != null && !column.updatable) fail("쓸 수 없는 필드(편집 불가는 actions 로)")
        if (property.findAnnotation<Secret>() != null || property.javaField?.getAnnotation(Secret::class.java) != null) fail("secret 필드는 쓰기 필드가 될 수 없다")
        val javaType = wrap(attribute.javaType)
        val argType: ArgType = when {
            javaType == String::class.java -> ArgType.Text(max = column?.length)
            javaType == Int::class.javaObjectType || javaType == Long::class.javaObjectType -> ArgType.Whole()
            javaType == Double::class.javaObjectType || javaType == Float::class.javaObjectType -> ArgType.Real
            javaType == BigDecimal::class.java -> ArgType.Decimal
            javaType == Boolean::class.javaObjectType -> ArgType.Flag
            javaType == Instant::class.java -> ArgType.Moment
            javaType == LocalDate::class.java -> ArgType.Day
            javaType == LocalTime::class.java -> ArgType.TimeOfDay
            javaType == UUID::class.java -> ArgType.Uid
            javaType.isEnum -> ArgType.Choice(javaType.enumConstants.map { (it as Enum<*>).name })
            else -> fail("쓰기 필드 형을 모른다")
        }
        return Column(argType, property.returnType.isMarkedNullable, javaType.takeIf { it.isEnum })
    }

    private fun idArg() = ArgSpec(
        "id",
        when (idType) {
            Long::class.javaObjectType, Int::class.javaObjectType -> ArgType.Whole()
            UUID::class.java -> ArgType.Uid
            else -> ArgType.Text()
        },
        required = true,
    )

    override fun tools(): List<Tool> {
        val built = mutableListOf(listTool(), getTool())
        if (writeFields.isNotEmpty() && update != null) built += updateTool(update)
        if (writeFields.isNotEmpty() && create != null) built += createTool(create)
        built += actions.map(::actionTool)
        return built
    }

    /** 목록과 같은 필드 공개로 한 행 — 없거나 다른 테넌트면 `not_found`. */
    private fun row(principal: Principal, id: Any): Map<String, Any?> = read { spec.row(principal.scopes, id) } ?: throw NotFound("없다")

    private fun listTool(): Tool = Tool(
        name = "list_$plural",
        description = "$label 목록을 검색한다",
        scope = scopes.getValue("read"),
        readOnly = true,
        idempotent = true,
        args = listOf(
            ArgSpec("q", ArgType.Text(max = 200), default = "", description = "검색어"),
            ArgSpec("filter", ArgType.TextMap, default = emptyMap<String, String>(), description = "필드 → 값(`<필드>__in` 은 쉼표 목록). 허용: " + spec.filterKeys.sorted().joinToString(", ")),
            ArgSpec("sort", ArgType.Text(), default = "", description = "쉼표 목록, `-` 는 내림차순. 허용: " + spec.sortKeys.joinToString(", ")),
            ArgSpec("page_size", ArgType.Whole(1, MAX_TOOL_PAGE_SIZE.toLong()), default = DEFAULT_PAGE_SIZE.toLong()),
            ArgSpec("cursor", ArgType.Text(), nullable = true, default = null, description = "앞 결과의 next_cursor"),
        ),
    ) { ctx, args ->
        @Suppress("UNCHECKED_CAST")
        val filter = args["filter"] as Map<String, String>
        val params = LinkedHashMap<String, String>()
        filter.forEach { (key, value) -> params["filter[$key]"] = value }
        args.string("q")?.takeIf { it.isNotEmpty() }?.let { params["q"] = it }
        args.string("sort")?.takeIf { it.isNotEmpty() }?.let { params["sort"] = it }
        val page = read { spec.runKeyset(ctx.principal.scopes, params, args.string("cursor"), (args["page_size"] as Long).toInt(), signer) }
        linkedMapOf("items" to page.items, "total" to page.total, "next_cursor" to page.nextCursor)
    }

    private fun getTool(): Tool = Tool(
        name = "get_$singular", description = "$label 한 건을 본다", scope = scopes.getValue("read"), readOnly = true, idempotent = true, args = listOf(idArg()),
    ) { ctx, args -> row(ctx.principal, args["id"]!!) }

    private fun writeArgs(withId: Boolean): List<ArgSpec> =
        (if (withId) listOf(idArg()) else emptyList()) + writeFields.map { ArgSpec(it, columns.getValue(it).type, nullable = columns.getValue(it).nullable) }

    private fun changes(args: ToolArgs): Map<String, Any?> {
        val given = LinkedHashMap<String, Any?>()
        for (name in writeFields) {
            if (!args.has(name)) continue
            val column = columns.getValue(name)
            val value = args[name]
            given[name] = if (value != null && column.enumType != null) java.lang.Enum.valueOf(column.enumType.asSubclass(Enum::class.java), value as String) else value
        }
        if (given.isEmpty()) throw InvalidArgs("바꿀 값이 없다", fields = mapOf("arguments" to listOf("required")))
        return given
    }

    private fun savedId(saved: T): Any = em.entityManagerFactory.persistenceUnitUtil.getIdentifier(saved)

    private fun <R> notFoundAs(block: () -> R): R = try {
        block()
    } catch (_: EntityNotFoundException) {
        throw NotFound("없다")
    } catch (_: NoSuchElementException) {
        throw NotFound("없다")
    }

    private fun updateTool(service: (Principal, Any, Map<String, Any?>) -> T): Tool = Tool(
        name = "update_$singular",
        description = "$label 의 ${writeFields.joinToString(", ")} 을 고친다(보낸 필드만)",
        scope = scopes.getValue("write"),
        idempotent = true,
        confirm = if ("update" in confirm) Confirm.KIT else Confirm.NONE,
        args = writeArgs(withId = true),
        preview = { ctx, args ->
            val wanted = changes(args)
            val current = row(ctx.principal, args["id"]!!)
            // 지금 값은 `get_`·목록과 같은 공개(ListSpec 출력 필드 ∩ 읽기 스코프)로만 낸다 — 기본 거부. 바꿀 값(to)은 주체가 보낸 것이다.
            val readable = spec.outputFields(ctx.principal.scopes).toSet()
            linkedMapOf(
                "id" to args["id"],
                "changes" to wanted.mapValues { (name, value) -> if (name in readable) linkedMapOf("from" to current[name], "to" to value) else linkedMapOf("to" to value) },
            )
        },
    ) { ctx, args ->
        val given = changes(args)
        val saved = notFoundAs { service(ctx.principal, args["id"]!!, given) }
        row(ctx.principal, savedId(saved))
    }

    private fun createTool(service: (Principal, Map<String, Any?>) -> T): Tool = Tool(
        name = "create_$singular",
        description = "$label 를 만든다",
        scope = scopes.getValue("write"),
        confirm = if ("create" in confirm) Confirm.KIT else Confirm.NONE,
        args = writeArgs(withId = false),
    ) { ctx, args ->
        val saved = service(ctx.principal, changesOrEmpty(args))
        row(ctx.principal, savedId(saved))
    }

    private fun changesOrEmpty(args: ToolArgs): Map<String, Any?> = if (writeFields.any { args.has(it) }) changes(args) else emptyMap()

    private fun actionTool(action: ModelAction<T>): Tool = Tool(
        name = "${action.name}_$singular",
        description = action.description.ifEmpty { "$singular ${action.name}" },
        scope = action.scope,
        destructive = action.destructive,
        confirm = if (action.confirm) Confirm.KIT else Confirm.NONE,
        args = listOf(idArg()) + action.args,
    ) { ctx, args ->
        val extra = ToolArgs(args.values - "id", args.given - "id")
        val saved = notFoundAs { action.run(ctx.principal, args["id"]!!, extra) }
        row(ctx.principal, savedId(saved))
    }
}
