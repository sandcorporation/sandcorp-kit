package kr.co.sandcorp.kit.core.ext

/**
 * 프로세스 전체의 확장 상태 — 봉인(모든 빈 초기화 뒤)과 시험 허용.
 * Django 의 `apps.ready`·`SANDCORP_KIT["TESTING"]` 에 해당한다. 자동 설정이 `sandcorp.kit.testing` 으로 켠다.
 */
object KitRuntime {
    @Volatile
    var testing: Boolean = false

    @Volatile
    private var ready: Boolean = false

    @Volatile
    private var unsealedDepth: Int = 0

    /** 초기 탐색 완료(모든 빈 초기화 끝) 뒤인가. */
    fun sealed(): Boolean = ready && unsealedDepth == 0

    /** 자동 설정이 모든 싱글톤 초기화 뒤 한 번 부른다. */
    fun seal() {
        ready = true
    }

    fun requireTesting(what: String) {
        if (!testing) throw TestingOnly("$what 는 sandcorp.kit.testing 일 때만 쓴다")
    }

    /** 봉인 뒤에도 시험이 자기 Registry·Slot 을 만들 수 있게 잠깐 연다. */
    fun <T> unsealed(block: () -> T): T {
        requireTesting("unsealed()")
        val before = unsealedDepth
        unsealedDepth = before + 1
        try {
            return block()
        } finally {
            unsealedDepth = before
        }
    }

    /**
     * 한 JVM 이 컨텍스트를 여럿 띄우는 시험 틀이 새 컨텍스트를 띄우기 전에 봉인을 푼다 — 컨텍스트마다 켜는 모듈이 달라 앞 컨텍스트가 봉인한 뒤에야
     * 처음 쓰이는 모듈의 Registry·Slot 이 만들어질 수 있다. 운영은 컨텍스트가 하나라 쓰지 않는다(새 컨텍스트가 준비되면 스타터가 다시 봉인한다).
     */
    fun reopenForNewContext() {
        ready = false
        unsealedDepth = 0
    }

    /** 시험이 봉인 뒤 상태로 돌아간다(벡터 `seal` 단계). */
    fun resealForTest() {
        requireTesting("resealForTest()")
        unsealedDepth = 0
    }

    internal fun reset() {
        ready = false
        unsealedDepth = 0
        testing = false
    }
}

/**
 * 코드로 등록하는 이름 목록(M0.1 「Registry」).
 *
 * - `identity(value)` 가 같으면 같은 것 — 새 값으로 갱신하고 순서를 유지한다.
 * - 다르면 [RegistryConflict] (`replace = true` 일 때만 바꾼다).
 * - `validate(key, value)` 는 `register`·`override` 가 모두 지난다.
 * - 봉인 뒤 등록·새 Registry 생성은 [RegistrySealed]. `override` 는 `testing` 일 때만, 들어간 반대 순서로만 닫힌다.
 */
class KitRegistry<K : Any, V : Any>(
    val name: String,
    private val identity: (V) -> Any? = { it },
    private val validate: ((K, V) -> Unit)? = null,
) {
    internal class Layer<K : Any, V : Any>(val entries: MutableMap<K, V>, val clear: Boolean)

    private var entries: MutableMap<K, V> = LinkedHashMap()
    private val layers: MutableList<Layer<K, V>> = ArrayList()

    init {
        if (KitRuntime.sealed()) throw RegistrySealed(name, created = true)
        synchronized(ALL) {
            if (name in ALL) throw RegistryConflict("Registry 이름이 겹친다: '$name'")
            ALL[name] = this
        }
    }

    override fun toString(): String = "KitRegistry('$name', ${all().size})"

    fun validate(key: K, value: V) {
        validate?.invoke(key, value)
    }

    /** 검증 → 겹침 → 봉인 순서로 본다(틀린 선언은 봉인 여부와 무관하게 그 오류로). */
    @Synchronized
    fun register(key: K, value: V, replace: Boolean = false): V {
        validate(key, value)
        val old = view()[key]
        if (old != null && !replace && identity(old) != identity(value)) {
            throw RegistryConflict("$name: '$key' 가 겹친다(이미 다른 것으로 등록됐다)")
        }
        if (layers.isNotEmpty()) { // override 안(testing) — 그 층에
            layers.last().entries[key] = value
            return value
        }
        if (KitRuntime.sealed()) throw RegistrySealed(name, created = false)
        entries[key] = value
        return value
    }

    @Synchronized
    private fun view(): Map<K, V> {
        if (layers.isEmpty()) return entries
        var out: MutableMap<K, V> = LinkedHashMap(entries)
        for (layer in layers) {
            if (layer.clear) out = LinkedHashMap()
            out.putAll(layer.entries)
        }
        return out
    }

    operator fun get(key: K): V? = view()[key]

    operator fun contains(key: K): Boolean = key in view()

    val size: Int get() = view().size

    /** 등록 순서대로(사본). */
    fun all(): Map<K, V> = LinkedHashMap(view())

    /** 시험 전용 — 더하거나 바꾼다(`validate` 를 지남). `clear = true` 면 빈 등록부에서. */
    fun override(entries: Map<K, V>, clear: Boolean = false): Override {
        KitRuntime.requireTesting("$name.override")
        entries.forEach { (key, value) -> validate(key, value) }
        return Override(Layer(LinkedHashMap(entries), clear))
    }

    /** `use { }` 로 쓴다 — 들어갈 때 층을 더하고 나올 때 닫는다. */
    inline fun <T> overriding(entries: Map<K, V>, clear: Boolean = false, block: () -> T): T =
        override(entries, clear).use { block() }

    inner class Override internal constructor(private val layer: Layer<K, V>) : AutoCloseable {
        /** 층을 더한다. 가장 먼저 부른 쪽이 가장 늦게 닫아야 한다. */
        fun open(): Override = apply { synchronized(this@KitRegistry) { layers.add(layer) } }

        override fun close() {
            synchronized(this@KitRegistry) {
                if (layers.isEmpty() || layers.last() !== layer) {
                    throw ImproperlyConfigured("$name: override 를 들어간 반대 순서로 닫지 않았다")
                }
                layers.removeAt(layers.lastIndex)
            }
        }
    }

    internal data class Snapshot<K : Any, V : Any>(val entries: Map<K, V>, val layers: List<Any>)

    @Synchronized
    internal fun snapshot(): Snapshot<K, V> = Snapshot(LinkedHashMap(entries), ArrayList(layers))

    @Suppress("UNCHECKED_CAST")
    @Synchronized
    internal fun restore(state: Snapshot<K, V>) {
        entries = LinkedHashMap(state.entries)
        layers.clear()
        layers.addAll(state.layers as List<Layer<K, V>>)
    }

    companion object {
        private val ALL: MutableMap<String, KitRegistry<*, *>> = LinkedHashMap()

        /** 이름 → Registry(사본). */
        fun registries(): Map<String, KitRegistry<*, *>> = synchronized(ALL) { LinkedHashMap(ALL) }

        /**
         * 초기 탐색 완료 상태(모든 Registry 항목·override)를 사진 찍고 블록이 끝나면 되돌린다 — 블록 안에서 만든
         * Registry 는 목록에서 빠진다. `testing` 일 때만(시험 도구, [KitTesting] 이 부른다).
         */
        internal fun <T> isolated(block: () -> T): T {
            KitRuntime.requireTesting("isolated()")
            val before = synchronized(ALL) { LinkedHashMap(ALL) }
            @Suppress("UNCHECKED_CAST")
            val states = before.mapValues { (it.value as KitRegistry<Any, Any>).snapshot() }
            try {
                return block()
            } finally {
                synchronized(ALL) {
                    ALL.clear()
                    ALL.putAll(before)
                }
                @Suppress("UNCHECKED_CAST")
                before.forEach { (name, reg) -> (reg as KitRegistry<Any, Any>).restore(states.getValue(name)) }
                KitRuntime.resealForTest()
            }
        }
    }
}
