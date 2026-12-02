package kr.co.sandcorp.kit.core.transitions

import jakarta.persistence.EntityManager
import kr.co.sandcorp.kit.core.clock.KitClock
import kr.co.sandcorp.kit.core.errors.Conflict
import kr.co.sandcorp.kit.core.errors.IllegalTransition
import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.NotFound
import kr.co.sandcorp.kit.core.ext.KitRegistry

/**
 * 상태 전이표(`spec/modules/core.md` 「상태 전이표」, M0.2 ②).
 *
 * 흩어진 상태 쓰기를 한 자리로 모으는 얇은 층이다. 간선 이름·허용 출발 상태·도착 상태 하나를 선언하고,
 * 상태 쓰기를 「지금 그 코드가 쓰는 조건 그대로」의 조건부 UPDATE 로 바꾼다.
 *
 * - 임대(열 이름·주인 표지·길이·만료 회수 식)는 부르는 헬퍼가 소유한다 — 전이표는 `guard` 로 받은 조건을 그대로 붙인다.
 * - 결과는 바뀐 행 수뿐이다. 직전 상태가 필요하면 헬퍼가 잠금 조회로 읽는다.
 * - 이벤트·신호·감사는 전이를 부른 서비스 함수가 낸다(전이표는 순수하다).
 */
enum class Kind(val wire: String) {
    OPEN("open"), // 기다림
    LEASED("leased"), // 임대 중 처리
    DONE("done"), // 정상 끝 — 성공·취소·건너뜀
    FAILED("failed"), // 실패 끝 — 오류·만료
    NEEDS_HUMAN("needs_human"), // 사람 확인 대기
    ;

    val terminal: Boolean get() = this == DONE || this == FAILED || this == NEEDS_HUMAN
}

/** 출발 상태 조건을 생략한다(지금 코드가 상태 조건 없이 저장하는 자리 그대로). */
val ANY: Set<Nothing>? = null

/** JPQL 조건 조각 — 별칭은 `e`, 시각은 이름 있는 인자 `:now`(전이 때 지금 시계 값으로 채운다). */
class Condition(val jpql: String, val params: Map<String, Any?> = emptyMap())

/** 상태 열거형 값의 전선·DB 표기 — 기본은 소문자 이름(Django 의 문자열 열거와 같은 값). */
fun Enum<*>.wire(): String = (this as? WireName)?.wire ?: name.lowercase()

/** 소문자 이름이 아닌 표기를 쓰는 상태 열거형이 구현한다. */
interface WireName {
    val wire: String
}

/**
 * 이름 있는 간선. 도착 상태는 하나다 — 여러 도착 상태로 끝나는 쓰기는 상태마다 간선을 둔다.
 * [from] 이 [ANY]면 출발 상태 조건만 생략한다. [where] 는 상태 밖 적격 조건, [manual] 은 관리 명령만 쓰는 간선.
 */
class Edge<S : Enum<S>>(
    from: Set<S>?,
    val to: S,
    val where: Condition? = null,
    val manual: Boolean = false,
) {
    val from: Set<S>? = from?.toSet()
}

class StateMachine<S : Enum<S>>(
    val entity: Class<*>,
    /** 벡터·표 내보내기의 모델 이름(`<앱>.<모델>`). */
    val label: String,
    val states: Class<S>,
    val kinds: Map<S, Kind>,
    val initial: Set<S>,
    val edges: Map<String, Edge<S>>,
    val field: String = "status",
    val idField: String = "id",
    val entityName: String = entity.simpleName,
    /** 전이 불가 때 올릴 [Conflict] 하위. */
    private val error: (message: String, extra: Map<String, String>) -> Conflict = { message, extra ->
        IllegalTransition(message, extra = extra)
    },
    register: Boolean = true,
) {
    init {
        if (register) MACHINES.register(label to field, this)
    }

    override fun toString(): String = "StateMachine($label.$field)"

    // --- 순수 판단(DB 없음) ---

    fun edge(name: String): Edge<S> = edges[name] ?: throw KitConfigError("$this: 없는 간선 '$name'")

    fun can(current: S, edge: String): Boolean = edge(edge).from.let { it == null || current in it }

    fun check(current: S, edge: String) {
        if (!can(current, edge)) throw illegal(current.wire(), edge)
    }

    /** 새 행이 이 상태로 만들어져도 되는가(`initial`). */
    fun checkInitial(state: S) {
        if (state !in initial) {
            throw error("${entity.simpleName}: ${state.wire()} 로 만들 수 없다", mapOf("current" to state.wire(), "edge" to "create"))
        }
    }

    private fun illegal(current: String, edge: String): Conflict =
        error("${entity.simpleName}: $current 에서 $edge 할 수 없다", mapOf("current" to current, "edge" to edge))

    private fun noStateField(fields: Map<String, Any?>) {
        if (field in fields) {
            throw KitConfigError("${entity.simpleName}: fields 에 상태 칸 $field 을 줄 수 없다 — 도착 상태는 간선이 정한다")
        }
    }

    // --- 쓰기 ---

    /**
     * 조건부 UPDATE — `<field>=to, fields WHERE id [AND <field> IN from] AND where AND guard`.
     * 바뀐 행 수만 돌려준다.
     */
    fun transition(
        em: EntityManager,
        id: Any,
        edge: String,
        guard: Condition? = null,
        fields: Map<String, Any?> = emptyMap(),
    ): Int {
        val found = edge(edge)
        noStateField(fields)
        val params = linkedMapOf<String, Any?>("kit_to" to found.to, "kit_id" to id)
        val sets = StringBuilder("e.$field = :kit_to")
        fields.entries.forEachIndexed { i, (name, value) ->
            sets.append(", e.$name = :kit_f$i")
            params["kit_f$i"] = value
        }
        val where = StringBuilder("e.$idField = :kit_id")
        found.from?.let {
            where.append(" AND e.$field IN :kit_from")
            params["kit_from"] = it.toList()
        }
        found.where?.let {
            where.append(" AND (${it.jpql})")
            params.putAll(it.params)
            if (":now" in it.jpql) params["now"] = KitClock.now()
        }
        guard?.let {
            where.append(" AND (${it.jpql})")
            params.putAll(it.params)
        }
        val query = em.createQuery("UPDATE $entityName e SET $sets WHERE $where")
        params.forEach { (name, value) -> query.setParameter(name, value) }
        return query.executeUpdate()
    }

    /** [transition] 이 0행이면 다시 읽어 [NotFound](행 없음)·`error`(지금 상태)를 올린다. */
    fun transitionOrRaise(
        em: EntityManager,
        id: Any,
        edge: String,
        guard: Condition? = null,
        fields: Map<String, Any?> = emptyMap(),
    ): Int {
        val changed = transition(em, id, edge, guard, fields)
        if (changed > 0) return changed
        val current = em.createQuery("SELECT e.$field FROM $entityName e WHERE e.$idField = :id", Any::class.java)
            .setParameter("id", id)
            .resultList
            .firstOrNull() ?: throw NotFound("${entity.simpleName} $id 이(가) 없다")
        throw illegal((current as? Enum<*>)?.wire() ?: current.toString(), edge)
    }

    // --- 내보내기 ---

    /** 벡터 `transitions.json` 과 같은 모양. */
    fun asTable(): Map<String, Any> = linkedMapOf(
        "model" to label,
        "field" to field,
        "kinds" to kinds.entries.associate { it.key.wire() to it.value.wire }.toSortedMap(),
        "initial" to initial.map { it.wire() }.sorted(),
        "edges" to edges.toSortedMap().mapValues { (_, e) ->
            linkedMapOf(
                "from" to (e.from?.map { it.wire() }?.sorted() ?: "*"),
                "to" to e.to.wire(),
                "manual" to e.manual,
            )
        },
    )

    // --- 시작 검사 ---

    /** 선언 오류 — 분류가 열거형과 다름, 모르는 상태·분류, 끝 상태에서 나가는 수동 아닌 간선. */
    fun problems(): List<String> {
        val found = mutableListOf<String>()
        val all = states.enumConstants.toSet()
        val names = all.map { it.wire() }.toSortedSet()
        val declared = kinds.keys.map { it.wire() }.toSortedSet()
        if (declared != names) {
            found += "kinds 가 열거형과 다르다(빠짐 ${(names - declared).toList()}, 남음 ${(declared - names).toList()})"
        }
        found += (initial - all).map { "initial 의 모르는 상태 ${it.wire()}" }
        for ((name, e) in edges.toSortedMap()) {
            val from = e.from ?: continue
            val ends = from.filter { kinds[it]?.terminal == true }.map { it.wire() }.sorted()
            if (ends.isNotEmpty() && !e.manual) found += "간선 $name: 끝 상태 $ends 에서 나간다(manual 아님)"
        }
        return found
    }

    companion object {
        /** 등록 표 — (모델 라벨, 필드) → 전이표. */
        val MACHINES: KitRegistry<Pair<String, String>, StateMachine<*>> = KitRegistry(
            "core.transitions.machines",
            identity = { it.identity() },
            validate = { key, machine ->
                if (key != (machine.label to machine.field)) throw KitConfigError("전이표 키 $key 가 $machine 와 다르다")
                val problems = machine.problems()
                if (problems.isNotEmpty()) throw KitConfigError("전이표 ${key.first}.${key.second}: " + problems.joinToString("; "))
            },
        )
    }

    /** 같은 표의 재선언은 갱신, 같은 (모델, 열)에 다른 표는 겹침. */
    private fun identity(): List<Any> = listOf(
        label, field, kinds.entries.map { it.key.wire() to it.value }.sortedBy { it.first },
        initial.map { it.wire() }.sorted(), edges.toSortedMap().map { (n, e) -> listOf(n, e.from?.map { it.wire() }?.sorted(), e.to.wire(), e.manual, e.where?.jpql) },
    )
}
