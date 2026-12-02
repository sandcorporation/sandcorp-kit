package kr.co.sandcorp.kit.core.ext

enum class Cardinality { SINGLE, KEYED }

/** 유효 바인딩이 어디서 왔나. */
enum class Source(val wire: String) {
    TENANT("tenant"), SETTINGS("settings"), DEFAULT("default"), IMPLICIT_FAKE("implicit_fake"), OVERRIDE("override"),
}

/** `describe` — 어댑터를 만들지 않고 아는 유효 바인딩(비밀 없음). */
data class Binding(val slot: String, val key: String, val adapter: String, val account: String, val source: Source, val fake: Boolean)

/** `default` 가 같은 이름의 어댑터를 가리키게 하는 표지. */
const val SAME_NAME = "same_name"

/**
 * 바깥 구현을 꽂는 자리(M0.1). 선언만 둔다 — 해석·검사는 모두 [KitSlotResolver]의 같은 함수를 지난다.
 *
 * 이름은 `<모듈>.<자리>`. 단수는 키가 없고(`""`), keyed 는 닫힌(`keys`) 또는 열린(`keys = null`) 키를 가진다.
 */
class KitSlot<T : Any>(
    val name: String,
    /** 자리 인터페이스 — 어댑터 클래스가 구현해야 한다(경계 ④). */
    val type: Class<T>,
    val fake: String,
    adapters: Map<String, String>,
    val cardinality: Cardinality = Cardinality.SINGLE,
    keys: Collection<String>? = null,
    /** 모든 키가 필수. */
    val requiredAll: Boolean = false,
    /** 이 키들만 필수. */
    val requiredKeys: Set<String> = emptySet(),
    /** 모든 키의 기본 어댑터 이름([SAME_NAME] 이면 키와 같은 이름). */
    val defaultAll: String? = null,
    /** 키별 기본 어댑터 이름. */
    val defaultByKey: Map<String, String> = emptyMap(),
    capabilities: Collection<String> = emptySet(),
    requires: Map<String, Collection<String>> = emptyMap(),
    val fallback: Map<String, String> = emptyMap(),
    val perTenant: Boolean = false,
    /** 열린 keyed 에서 모듈 설정이 부르는 키 — 점검이 본다. */
    val usedKeys: (() -> Collection<String>)? = null,
    /** 쓰지 않는 설치에서 점검이 건너뛰는 단수 자리(설정에 이름을 적으면 늘 본다). */
    val active: (() -> Boolean)? = null,
) {
    val keys: Set<String>? = keys?.toSet()
    val capabilities: Set<String> = capabilities.toSet()
    val requires: Map<String, Set<String>> = requires.mapValues { it.value.toSet() }

    /** 어댑터 이름 → 클래스 이름(점 경로) 이름표. */
    val adapters: KitRegistry<String, String>

    private val overrides: MutableList<MutableMap<String, KitAdapter>> = ArrayList()

    init {
        val module = name.substringBefore('.', "")
        val place = name.substringAfter('.', "")
        if (module.isEmpty() || place.isEmpty()) throw ImproperlyConfigured("Slot 이름은 `<모듈>.<자리>`: '$name'")
        if (cardinality == Cardinality.SINGLE && (keys != null || fallback.isNotEmpty() || usedKeys != null)) {
            throw ImproperlyConfigured("$name: 단수 자리에는 keys·fallback·usedKeys 가 없다")
        }
        synchronized(ALL) {
            if (name in ALL) throw RegistryConflict("Slot 이름이 겹친다: '$name'")
            this.adapters = KitRegistry("slot:$name", validate = ::dotted)
            adapters.forEach { (adapter, path) -> this.adapters.register(adapter, path) }
            if (fake !in this.adapters) throw ImproperlyConfigured("$name: fake 어댑터 '$fake' 가 이름표에 없다")
            ALL[name] = this
        }
    }

    override fun toString(): String = "KitSlot('$name')"

    /** 고객 어댑터 이름표 — 고객 앱이 `slot.adapter("erp", "app.adapters.Erp")`. */
    fun adapter(name: String, path: String) {
        adapters.register(name, path)
    }

    fun isRequired(key: String): Boolean = requiredAll || key in requiredKeys

    /** 해석에 쓰는 키 — 단수는 `""`. 닫힌 keyed 의 모르는 키는 [UnknownKey]. */
    fun keyOf(key: String?): String {
        if (cardinality == Cardinality.SINGLE) {
            if (!key.isNullOrEmpty()) throw UnknownKey("$name: 단수 자리에 키 '$key'")
            return ""
        }
        if (key.isNullOrEmpty()) throw UnknownKey("$name: keyed 자리는 키가 필요하다")
        if (keys != null && key !in keys) throw UnknownKey("$name: 모르는 키 '$key' (키: ${keys.sorted().joinToString(", ")})")
        return key
    }

    /** 대체 사슬 — `[key, 대체 키, …]`. 언제 넘어가는지는 그 모듈이 정한다. */
    fun chain(key: String): List<String> {
        val found = mutableListOf(keyOf(key))
        while (found.last() in fallback) {
            val next = fallback.getValue(found.last())
            if (next in found) throw ImproperlyConfigured("$name: 대체 사슬에 고리 ${found + next}")
            found += keyOf(next)
        }
        return found
    }

    /** 시험 전용 — `{키: 인스턴스}`(단수는 키 `""`). 넣는 인스턴스는 경계 ④·⑤를 지난다. 닫을 때 들어간 반대 순서여야 한다. */
    fun override(instances: Map<String, KitAdapter>, resolver: KitSlotResolver): AutoCloseable {
        val layer: MutableMap<String, KitAdapter> = LinkedHashMap()
        instances.forEach { (key, instance) -> layer[keyOf(key)] = instance }
        resolver.admitOverride(this, layer)
        synchronized(overrides) { overrides.add(layer) }
        return AutoCloseable {
            synchronized(overrides) {
                if (overrides.isEmpty() || overrides.last() !== layer) {
                    throw ImproperlyConfigured("$name: override 를 들어간 반대 순서로 닫지 않았다")
                }
                overrides.removeAt(overrides.lastIndex)
            }
        }
    }

    internal fun overridden(key: String): KitAdapter? = synchronized(overrides) { overrides.asReversed().firstNotNullOfOrNull { it[key] } }

    internal fun overrideSnapshot(): List<Map<String, KitAdapter>> = synchronized(overrides) { overrides.map { LinkedHashMap(it) } }

    internal fun restoreOverrides(layers: List<MutableMap<String, KitAdapter>>) {
        synchronized(overrides) {
            overrides.clear()
            overrides.addAll(layers)
        }
    }

    companion object {
        private val ALL: MutableMap<String, KitSlot<*>> = LinkedHashMap()

        fun all(): Map<String, KitSlot<*>> = synchronized(ALL) { LinkedHashMap(ALL) }

        fun named(name: String): KitSlot<*>? = synchronized(ALL) { ALL[name] }

        private fun dotted(name: String, path: String) {
            if ('.' !in path) throw ImproperlyConfigured("어댑터 '$name' 의 값은 점 경로 문자열: '$path'")
        }

        /** 시험 도구(`KitTesting.isolated`) — 블록 안에서 만든 자리는 목록에서 빠지고 override 는 되돌아간다. */
        internal fun <T> isolated(block: () -> T): T {
            val before = synchronized(ALL) { LinkedHashMap(ALL) }
            val layers = before.mapValues { it.value.overrideSnapshot() }
            try {
                return block()
            } finally {
                synchronized(ALL) {
                    ALL.clear()
                    ALL.putAll(before)
                }
                before.forEach { (name, slot) ->
                    @Suppress("UNCHECKED_CAST")
                    slot.restoreOverrides(layers.getValue(name).map { LinkedHashMap(it) } as List<MutableMap<String, KitAdapter>>)
                }
            }
        }
    }
}

/** 모듈 하나의 Slot 묶음 — 자리 이름이 `<모듈>.` 로 시작해야 한다. */
class KitSlots(val module: String, val slots: List<KitSlot<*>>) : Iterable<KitSlot<*>> {
    init {
        slots.forEach {
            if (!it.name.startsWith("$module.")) throw ImproperlyConfigured("KitSlots('$module'): 자리 이름이 `$module.` 로 시작하지 않는다")
        }
    }

    override fun iterator(): Iterator<KitSlot<*>> = slots.iterator()
}
