package kr.co.sandcorp.kit.core.listing

import jakarta.persistence.EntityManager
import jakarta.persistence.Tuple
import jakarta.persistence.criteria.CriteriaBuilder
import jakarta.persistence.criteria.From
import jakarta.persistence.criteria.JoinType
import jakarta.persistence.criteria.Nulls
import jakarta.persistence.criteria.Order
import jakarta.persistence.criteria.Path
import jakarta.persistence.criteria.Predicate
import jakarta.persistence.criteria.Root
import jakarta.persistence.metamodel.Attribute
import jakarta.persistence.metamodel.SingularAttribute
import kr.co.sandcorp.kit.core.errors.InvalidCursor
import kr.co.sandcorp.kit.core.errors.InvalidFilter
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.ids.Ulid
import kr.co.sandcorp.kit.core.scopes.Scopes
import tools.jackson.databind.json.JsonMapper
import java.math.BigDecimal
import java.security.MessageDigest
import java.time.Instant
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import kotlin.reflect.full.findAnnotation
import kotlin.reflect.full.memberProperties

const val DEFAULT_PAGE_SIZE = 50
const val MAX_PAGE_SIZE = 200
const val EXPORT_CHUNK = 2_000
const val INVALID_QUERY_MESSAGE = "목록 쿼리가 올바르지 않다"

private val FILTER_KEY = Regex("^filter\\[([a-z0-9_]+)]$")
private val LOOKUPS = setOf("exact", "in", "gte", "lte")

class ListPage(val items: List<Map<String, Any?>>, val total: Long, val page: Int, val pageSize: Int)

/** keyset 쪽 넘김의 한 쪽 — [nextCursor] 가 `null` 이면 마지막 쪽이다. */
class CursorPage(val items: List<Map<String, Any?>>, val total: Long, val nextCursor: String?)

class Group(val key: Map<String, Any?>, val count: Long)

class GroupPage(val groups: List<Group>, val total: Long)

/** 목록 쿼리의 결과 — 목록 또는 집계. */
sealed interface ListResult {
    class Items(val page: ListPage) : ListResult

    class Groups(val page: GroupPage) : ListResult
}

/**
 * 목록 정의(spec/modules/core.md 「목록 쿼리」·「필드 공개」). 허용 목록 밖은 모두 거부(기본 거부)하고, 읽을 수 없는 필드
 * (`@ReadScope` 스코프 없음·`@Secret`)는 출력·검색·필터·정렬·집계 어디서도 없는 필드와 똑같이 `invalid_filter` 다.
 * 경로는 `course__name` 처럼 `__` 로 연관을 따라간다. 출력은 언제나 `id` 를 포함한다. 문맥 테넌트 거르기는 엔티티 필터가 한다.
 */
class ListSpec<T : Any>(
    private val em: EntityManager,
    val type: Class<T>,
    fields: List<String>,
    private val search: List<String> = emptyList(),
    private val filters: Map<String, List<String>> = emptyMap(),
    private val sorts: List<String> = emptyList(),
    private val groupBy: List<String> = emptyList(),
    private val defaultSort: List<String> = emptyList(),
    private val zone: ZoneId = ZoneId.of("Asia/Seoul"),
) {
    class Segment(val owner: Class<*>, val name: String, val attribute: Attribute<*, *>)

    private val idName: String = idOf(type)
    val fields: List<String> = listOf(idName) + fields.filter { it != idName }

    /** 필터로 쓸 수 있는 키(`filter[<키>]`)와 정렬 키 — 도구 설명용. */
    val filterKeys: Set<String> get() = filters.keys
    val sortKeys: List<String> get() = sorts

    init {
        val declared = this.fields + search + filters.keys + sorts + groupBy + defaultSort.map { it.removePrefix("-") }
        for (path in declared) {
            val segments = resolve(path)
            if (segments.any { isSecret(it) }) throw KitConfigError("${type.simpleName}: secret 필드는 목록에 둘 수 없다 '$path'")
        }
        for (path in search) {
            if (finalType(path) != String::class.java) throw KitConfigError("${type.simpleName}: 글자 필드만 검색한다 '$path'")
        }
        for ((path, lookups) in filters) {
            if (lookups.isEmpty() || !LOOKUPS.containsAll(lookups)) throw KitConfigError("${type.simpleName}: 모르는 조회 '$path' $lookups")
        }
        for (sort in defaultSort) {
            if (sort.removePrefix("-") !in sorts) throw KitConfigError("${type.simpleName}: sorts 밖 기본 정렬 '$sort'")
        }
    }

    // --- 경로·필드 권한 ---

    internal fun camel(name: String): String = camelOf(name)

    internal fun idOf(entity: Class<*>): String = em.metamodel.entity(entity).getId(em.metamodel.entity(entity).idType.javaType).name

    internal fun resolve(path: String): List<Segment> {
        var owner: Class<*> = type
        val names = path.split("__").map(::camel)
        return names.mapIndexed { i, name ->
            val attribute = runCatching { em.metamodel.entity(owner).getAttribute(name) }.getOrNull()
                ?: throw KitConfigError("${type.simpleName}: 없는 필드 '$path'")
            if (i < names.lastIndex) {
                if (!attribute.isAssociation || attribute.isCollection) throw KitConfigError("${type.simpleName}: 연관이 아니다 '$path'")
            }
            Segment(owner, name, attribute).also { owner = attribute.javaType }
        }
    }

    private fun finalType(path: String): Class<*> {
        val last = resolve(path).last()
        return if (last.attribute.isAssociation) last.attribute.javaType else wrap(last.attribute.javaType)
    }

    private fun wrap(type: Class<*>): Class<*> = when (type) {
        java.lang.Integer.TYPE -> Int::class.javaObjectType
        java.lang.Long.TYPE -> Long::class.javaObjectType
        java.lang.Boolean.TYPE -> Boolean::class.javaObjectType
        else -> type
    }

    private fun isSecret(segment: Segment): Boolean = property(segment)?.findAnnotation<Secret>() != null

    private fun readScope(segment: Segment): String? = property(segment)?.findAnnotation<ReadScope>()?.value

    private fun property(segment: Segment) = segment.owner.kotlin.memberProperties.firstOrNull { it.name == segment.name }

    /** 경로의 모든 마디를 읽을 수 있나(`@Secret` 은 어떤 스코프로도 못 읽는다). */
    fun readable(path: String, scopes: Set<String>): Boolean = resolve(path).all { segment ->
        !isSecret(segment) && (readScope(segment)?.let { Scopes.has(scopes, it) } ?: true)
    }

    fun outputFields(scopes: Set<String>): List<String> = fields.filter { readable(it, scopes) }

    private fun defaultSorts(scopes: Set<String>): List<String> = defaultSort.filter { readable(it.removePrefix("-"), scopes) }

    // --- 실행 ---

    fun run(scopes: Set<String>, params: Map<String, String>): ListResult {
        val query = parse(scopes, params)
        return if (query.groupKeys.isNotEmpty()) ListResult.Groups(groups(scopes, query)) else ListResult.Items(page(scopes, query))
    }

    private class Query {
        var search = ""
        var sortKeys: List<String> = emptyList()
        var groupKeys: List<String> = emptyList()
        var page = 1
        var pageSize = DEFAULT_PAGE_SIZE
        val conditions = mutableListOf<(Ctx) -> Predicate>()
    }

    private fun parse(scopes: Set<String>, params: Map<String, String>): Query {
        val errors = LinkedHashMap<String, List<String>>()
        fun reject(param: String) {
            errors[param] = listOf("invalid_filter")
        }
        val query = Query()
        for ((param, value) in params) {
            val match = FILTER_KEY.matchEntire(param)
            when {
                param == "q" -> query.search = value.trim()
                param == "page" -> positive(value)?.also { query.page = it } ?: reject(param)
                param == "page_size" -> positive(value)?.takeIf { it <= MAX_PAGE_SIZE }?.also { query.pageSize = it } ?: reject(param)
                param == "sort" -> {
                    query.sortKeys = value.split(",").map { it.trim() }
                    if (!query.sortKeys.all { mayUse(it.removePrefix("-"), sorts, scopes) }) reject(param)
                }
                param == "group_by" -> {
                    query.groupKeys = value.split(",").map { it.trim() }
                    if (!query.groupKeys.all { mayUse(it, groupBy, scopes) } || query.groupKeys.toSet().size != query.groupKeys.size) reject(param)
                }
                match != null -> filter(match.groupValues[1], value, scopes)?.also { query.conditions += it } ?: reject(param)
                else -> reject(param)
            }
        }
        if (query.groupKeys.isNotEmpty() && "sort" in params) reject("sort")
        if (errors.isNotEmpty()) throw InvalidFilter(INVALID_QUERY_MESSAGE, fields = errors)
        return query
    }

    private fun mayUse(path: String, allowed: List<String>, scopes: Set<String>): Boolean = path in allowed && readable(path, scopes)

    private fun positive(value: String): Int? = value.takeIf { it.isNotEmpty() && it.all(Char::isDigit) }?.toIntOrNull()?.takeIf { it > 0 }

    /** `filter[<key>]` 하나의 조건. 허용 밖·읽을 수 없음·값 오류는 모두 `null`. */
    private fun filter(key: String, raw: String, scopes: Set<String>): ((Ctx) -> Predicate)? {
        var path = key
        var lookup = "exact"
        for (suffix in listOf("in", "gte", "lte")) {
            if (key.endsWith("__$suffix")) {
                path = key.removeSuffix("__$suffix")
                lookup = suffix
                break
            }
        }
        if (lookup !in filters[path].orEmpty() || !readable(path, scopes)) return null
        val target = resolve(path).last().attribute
        val read: (String) -> Any? = reader(path, target) ?: return null
        when (lookup) {
            "in" -> {
                val values = raw.split(",").map { read(it) ?: return null }
                return predicate { ctx -> ctx.path(path).`in`(values) }
            }
            "gte", "lte" -> {
                val bound = read(raw) as? Comparable<*> ?: return null
                return predicate { ctx -> compare(ctx, path, bound, lookup == "gte") }
            }
            else -> {
                val value = read(raw) ?: return null
                return predicate { ctx -> ctx.cb.equal(ctx.path(path), value) }
            }
        }
    }

    private fun predicate(build: (Ctx) -> Predicate): (Ctx) -> Predicate = build

    @Suppress("UNCHECKED_CAST")
    private fun compare(ctx: Ctx, path: String, bound: Comparable<*>, atLeast: Boolean): Predicate {
        val value = ctx.path(path) as Path<Comparable<Any>>
        return if (atLeast) ctx.cb.greaterThanOrEqualTo(value, bound as Comparable<Any>) else ctx.cb.lessThanOrEqualTo(value, bound as Comparable<Any>)
    }

    /** 칸의 종류대로 글을 값으로 — 틀리면 `null`. */
    private fun reader(path: String, attribute: Attribute<*, *>): ((String) -> Any?)? {
        if (attribute.isAssociation) {
            val idType = idTypeOf(attribute.javaType)
            return when (wrap(idType)) {
                String::class.java -> { s -> s.takeIf(Ulid::isValid) }
                Long::class.javaObjectType -> { s -> s.toLongOrNull() }
                Int::class.javaObjectType -> { s -> s.toIntOrNull() }
                else -> null
            }
        }
        return when (wrap(attribute.javaType)) {
            String::class.java -> { s -> s }
            Int::class.javaObjectType -> { s -> s.toIntOrNull() }
            Long::class.javaObjectType -> { s -> s.toLongOrNull() }
            Boolean::class.javaObjectType -> { s -> when (s.lowercase()) { "true", "1" -> true; "false", "0" -> false; else -> null } }
            BigDecimal::class.java -> { s -> s.toBigDecimalOrNull() }
            Instant::class.java -> ::parseInstant
            else -> throw KitConfigError("${type.simpleName}: 목록에서 읽을 수 없는 종류 '$path'")
        }
    }

    private fun idTypeOf(entity: Class<*>): Class<*> = em.metamodel.entity(entity).idType.javaType

    private fun parseInstant(raw: String): Instant? {
        val text = raw.trim().replace(' ', 'T')
        return runCatching { OffsetDateTime.parse(text).toInstant() }.getOrNull()
            ?: runCatching { LocalDateTime.parse(text).atZone(zone).toInstant() }.getOrNull()
            ?: runCatching { LocalDate.parse(text).atStartOfDay(zone).toInstant() }.getOrNull()
    }

    // --- 쿼리 만들기 ---

    private class Ctx(val cb: CriteriaBuilder, val root: Root<*>, private val spec: ListSpec<*>) {
        private val joins = mutableMapOf<String, From<*, *>>()

        /** 경로의 값 자리 — 마지막이 연관이면 그 대상의 id. 중간 연관은 바깥 조인(없는 연관 행도 남긴다). */
        fun path(path: String): Path<Any?> {
            val names = path.split("__").map { spec.camel(it) }
            var from: From<*, *> = root
            var prefix = ""
            for (name in names.dropLast(1)) {
                prefix = if (prefix.isEmpty()) name else "${prefix}__$name"
                from = joins.getOrPut(prefix) { from.join<Any, Any>(name, JoinType.LEFT) }
            }
            val last = from.get<Any?>(names.last())
            val attribute = spec.resolve(path).last().attribute
            return if (attribute.isAssociation) last.get(spec.idOf(attribute.javaType)) else last
        }
    }

    private fun conditions(ctx: Ctx, scopes: Set<String>, query: Query): List<Predicate> {
        val out = query.conditions.map { it(ctx) }.toMutableList()
        if (query.search.isNotEmpty()) {
            val paths = search.filter { readable(it, scopes) }
            val term = "%" + query.search.lowercase().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            out += if (paths.isEmpty()) ctx.cb.disjunction() else ctx.cb.or(*paths.map { ctx.cb.like(ctx.cb.lower(ctx.path(it).`as`(String::class.java)), term, '\\') }.toTypedArray())
        }
        return out
    }

    private fun page(scopes: Set<String>, query: Query): ListPage {
        val cb = em.criteriaBuilder
        val shown = outputFields(scopes)
        val total = run {
            val count = cb.createQuery(Long::class.javaObjectType)
            val root = count.from(type)
            val ctx = Ctx(cb, root, this)
            count.select(cb.count(root)).where(*conditions(ctx, scopes, query).toTypedArray())
            em.createQuery(count).singleResult
        }
        val cq = cb.createTupleQuery()
        val root = cq.from(type)
        val ctx = Ctx(cb, root, this)
        cq.select(cb.tuple(shown.map { ctx.path(it).alias(it) }))
        cq.where(*conditions(ctx, scopes, query).toTypedArray())
        val sortKeys = (query.sortKeys.ifEmpty { defaultSorts(scopes) }).let { keys -> if (keys.any { it.removePrefix("-") == idName }) keys else keys + idName }
        cq.orderBy(sortKeys.map { order(ctx, it) })
        val rows = em.createQuery(cq).setFirstResult((query.page - 1) * query.pageSize).setMaxResults(query.pageSize).resultList
        return ListPage(rows.map { row -> shown.associateWith { row.get(it) } }, total, query.page, query.pageSize)
    }

    // --- 내보내기(sheets) ---

    /** 내보내기 한 건 — [total] 은 걸러낸 전체 줄 수, [rows] 는 [export] 에 준 경로 순서대로의 값(조각씩 읽어 흘린다). */
    class ExportRows(val total: Long, val rows: Sequence<List<Any?>>)

    /**
     * 쪽 없이 걸러낸 모든 행(spec/modules/sheets.md 「내보내기」). [params] 는 `q`·`filter[…]`·`sort` 만 받는다(`page`·`group_by` 등은
     * `invalid_filter`). 정렬은 `sort` 또는 목록의 기본 정렬, 끝에 늘 id. [paths] 는 읽을 수 있는 필드만 — 호출한 쪽이 거른다.
     */
    fun export(scopes: Set<String>, params: Map<String, String>, paths: List<String>, chunk: Int = EXPORT_CHUNK): ExportRows {
        val stray = params.keys.filter { it != "q" && it != "sort" && !FILTER_KEY.matches(it) }
        if (stray.isNotEmpty()) throw InvalidFilter(INVALID_QUERY_MESSAGE, fields = stray.associateWith { listOf("invalid_filter") })
        val query = parse(scopes, params)
        val cb = em.criteriaBuilder
        val total = run {
            val count = cb.createQuery(Long::class.javaObjectType)
            val root = count.from(type)
            count.select(cb.count(root)).where(*conditions(Ctx(cb, root, this), scopes, query).toTypedArray())
            em.createQuery(count).singleResult
        }
        val sortKeys = query.sortKeys.ifEmpty { defaultSorts(scopes) }.let { keys -> if (keys.any { it.removePrefix("-") == idName }) keys else keys + idName }
        val rows = sequence {
            var offset = 0
            while (offset < total) {
                val cq = cb.createTupleQuery()
                val root = cq.from(type)
                val ctx = Ctx(cb, root, this@ListSpec)
                cq.select(cb.tuple(paths.mapIndexed { i, path -> ctx.path(path).alias("c$i") }))
                cq.where(*conditions(ctx, scopes, query).toTypedArray())
                cq.orderBy(sortKeys.map { order(ctx, it) })
                val batch = em.createQuery(cq).setFirstResult(offset).setMaxResults(chunk).resultList
                if (batch.isEmpty()) break
                for (row in batch) yield(paths.indices.map { row.get("c$it") })
                offset += batch.size
            }
        }
        return ExportRows(total, rows)
    }

    // --- keyset 쪽 넘김(MCP) ---

    /**
     * keyset 쪽 넘김(spec/modules/core.md 「keyset cursor」). [params] 는 `q`·`filter[…]`·`sort` 만 받는다.
     * 정렬 키는 `sort`(읽을 수 있는 것만) 또는 읽을 수 있는 `defaultSort`, 끝에 늘 `id`. NULL 은 오름·내림 모두 끝.
     * [cursor] 는 앞 쪽의 `nextCursor` — 서명한 (쿼리 지문, 마지막 행의 정렬 키 값). 위조·다른 쿼리·키 수가 다른 것은 [InvalidCursor].
     */
    fun runKeyset(scopes: Set<String>, params: Map<String, String>, cursor: String?, limit: Int, signer: CursorSigner): CursorPage {
        if (limit !in 1..MAX_PAGE_SIZE) throw InvalidFilter(INVALID_QUERY_MESSAGE, fields = mapOf("limit" to listOf("invalid_filter")))
        val stray = params.keys.filter { it != "q" && it != "sort" && !FILTER_KEY.matches(it) }
        if (stray.isNotEmpty()) throw InvalidFilter(INVALID_QUERY_MESSAGE, fields = stray.associateWith { listOf("invalid_filter") })
        val query = parse(scopes, params)
        val sorts = query.sortKeys.ifEmpty { defaultSorts(scopes) }.let { keys -> if (keys.any { it.removePrefix("-") == idName }) keys else keys + idName }
        val keys = sorts.map { it.removePrefix("-") to it.startsWith("-") }
        val fingerprint = fingerprint(params)
        val cb = em.criteriaBuilder
        val shown = outputFields(scopes)
        val total = run {
            val count = cb.createQuery(Long::class.javaObjectType)
            val root = count.from(type)
            count.select(cb.count(root)).where(*conditions(Ctx(cb, root, this), scopes, query).toTypedArray())
            em.createQuery(count).singleResult
        }
        val extra = keys.map { it.first }.distinct().filter { it !in shown }
        val at = keys.map { (path, _) -> shown.indexOf(path).takeIf { it >= 0 } ?: (shown.size + extra.indexOf(path)) }
        val cq = cb.createTupleQuery()
        val root = cq.from(type)
        val ctx = Ctx(cb, root, this)
        cq.select(cb.tuple(shown.map { ctx.path(it).alias(it) } + extra.map { ctx.path(it) }))
        val where = conditions(ctx, scopes, query).toMutableList()
        if (cursor != null) where += after(ctx, keys, cursorValues(cursor, fingerprint, keys, signer))
        cq.where(*where.toTypedArray())
        cq.orderBy(keys.map { (path, desc) -> if (desc) cb.desc(ctx.path(path), Nulls.LAST) else cb.asc(ctx.path(path), Nulls.LAST) })
        val rows = em.createQuery(cq).setMaxResults(limit + 1).resultList
        val page = rows.take(limit)
        val next = if (rows.size > limit) {
            val last = page.last()
            signer.sign(CURSOR_MAPPER.writeValueAsString(mapOf("q" to fingerprint, "v" to keys.indices.map { i -> last.get(at[i])?.toString() })))
        } else {
            null
        }
        return CursorPage(page.map { row -> shown.associateWith { row.get(it) } }, total, next)
    }

    /** 목록과 같은 필드 공개의 한 행 — 없거나 다른 테넌트면 `null`(엔티티 필터가 테넌트를 거른다). */
    fun row(scopes: Set<String>, id: Any): Map<String, Any?>? {
        val cb = em.criteriaBuilder
        val shown = outputFields(scopes)
        val cq = cb.createTupleQuery()
        val root = cq.from(type)
        val ctx = Ctx(cb, root, this)
        cq.select(cb.tuple(shown.map { ctx.path(it).alias(it) }))
        cq.where(cb.equal(ctx.path(idName), id))
        val found = em.createQuery(cq).setMaxResults(1).resultList.firstOrNull() ?: return null
        return shown.associateWith { found.get(it) }
    }

    private fun fingerprint(params: Map<String, String>): String {
        val canonical = params.toSortedMap().entries.joinToString("\n") { (k, v) -> "$k=$v" }
        return MessageDigest.getInstance("SHA-256").digest(canonical.toByteArray()).joinToString("") { "%02x".format(it) }
    }

    private fun cursorValues(cursor: String, fingerprint: String, keys: List<Pair<String, Boolean>>, signer: CursorSigner): List<Any?> {
        fun bad(): Nothing = throw InvalidCursor("cursor 가 올바르지 않다")
        val payload = signer.verify(cursor) ?: bad()
        val node = runCatching { CURSOR_MAPPER.readTree(payload) }.getOrNull() ?: bad()
        val values = node.get("v")?.toList() ?: bad()
        if (node.get("q")?.asString() != fingerprint || values.size != keys.size) bad()
        return keys.mapIndexed { i, (path, _) ->
            val raw = values[i]
            if (raw.isNull) null else reader(path, resolve(path).last().attribute)?.invoke(raw.asString()) ?: bad()
        }
    }

    /** 마지막 행 뒤의 행 — 앞 키가 같고 다음 키가 뒤인 것들의 합. NULL 은 끝이라 null 이 아닌 값 뒤에 온다. */
    @Suppress("UNCHECKED_CAST")
    private fun after(ctx: Ctx, keys: List<Pair<String, Boolean>>, values: List<Any?>): Predicate {
        val cb = ctx.cb
        val branches = keys.indices.mapNotNull { i ->
            val (path, desc) = keys[i]
            val value = values[i]
            val here = ctx.path(path)
            val later: Predicate = when {
                value == null -> return@mapNotNull null // NULL 뒤에는 같은 NULL 의 동점뿐이다
                desc -> cb.or(cb.lessThan(here as Path<Comparable<Any>>, value as Comparable<Any>), cb.isNull(here))
                else -> cb.or(cb.greaterThan(here as Path<Comparable<Any>>, value as Comparable<Any>), cb.isNull(here))
            }
            val same = (0 until i).map { j -> values[j]?.let { cb.equal(ctx.path(keys[j].first), it) } ?: cb.isNull(ctx.path(keys[j].first)) }
            cb.and(*(same + later).toTypedArray())
        }
        return if (branches.isEmpty()) cb.disjunction() else cb.or(*branches.toTypedArray())
    }

    private fun order(ctx: Ctx, key: String): Order = if (key.startsWith("-")) ctx.cb.desc(ctx.path(key.removePrefix("-"))) else ctx.cb.asc(ctx.path(key))

    private fun groups(scopes: Set<String>, query: Query): GroupPage {
        val cb = em.criteriaBuilder
        val cq = cb.createTupleQuery()
        val root = cq.from(type)
        val ctx = Ctx(cb, root, this)
        val keys = query.groupKeys
        val paths = keys.map { ctx.path(it) }
        cq.select(cb.tuple(paths.mapIndexed { i, p -> p.alias(keys[i]) } + cb.count(root).alias("_kit_count")))
        cq.where(*conditions(ctx, scopes, query).toTypedArray())
        cq.groupBy(paths)
        cq.orderBy(paths.map { cb.asc(it) })
        val rows: List<Tuple> = em.createQuery(cq).resultList
        val groups = rows.map { row -> Group(keys.associateWith { row.get(it) }, (row.get("_kit_count") as Number).toLong()) }
        return GroupPage(groups, groups.sumOf { it.count })
    }

    @Suppress("unused")
    private fun singular(attribute: Attribute<*, *>): SingularAttribute<*, *> = attribute as SingularAttribute<*, *>
}

/** keyset cursor 의 서명 — [sign] 은 글을 `본문.서명` 으로, [verify] 는 서명이 맞으면 본문을 돌려준다(위조·변조면 `null`). */
interface CursorSigner {
    fun sign(payload: String): String

    fun verify(token: String): String?
}

private val CURSOR_MAPPER: JsonMapper = JsonMapper.builder().build()
