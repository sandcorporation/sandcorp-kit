package kr.co.sandcorp.kit.core.ext

/**
 * 공통 해석 경계(M0.1) — 어댑터 인스턴스가 생기거나 바인딩이 받아들여지는 모든 길이 지나는 곳.
 *
 * | 단계 | 함수 |
 * |---|---|
 * | ① 선언 | [choose]·[account] |
 * | ② 테넌트 | [contextTenant]·[admitTenant] |
 * | ③ 불러오기 | [load] |
 * | ④ 구조 | [structure]·[accountOptions] |
 * | ⑤ 정책 | [policy] |
 * | ⑥ 생성 | [resolve] 끝 — ①–⑤를 다 지난 뒤에만 |
 *
 * HTTP·워커·관리 명령은 모두 [resolve], 기록 조회는 [resolveRecorded], 시작 검사는 [problems] — 같은 함수라 결과가 갈리지 않는다.
 */
class KitSlotResolver(
    private val props: KitProperties,
    private val tenants: TenantContext = TenantContext.NONE,
    private val bindings: TenantBindings = TenantBindings.NONE,
    private val denials: SlotDenialRecorder = SlotDenialRecorder.NONE,
) {
    // --- ⑤ 정책 ---

    private val fakeAllowed: Boolean get() = props.demoMode || props.allowFake || props.testing || KitRuntime.testing

    /** `demoMode`·`demoLive`·`allowFake`·`testing` — `debug` 는 보지 않는다. */
    fun policy(slot: KitSlot<*>, cls: Class<out KitAdapter>, name: String) {
        if (props.demoMode && props.demoLive) throw DemoModeViolation("demoMode 와 demoLive 가 함께 켜졌다")
        val fake = adapterSpec(cls)?.fake == true
        if (props.demoMode && !fake) throw DemoModeViolation("${slot.name}: demoMode 에서 fake 아닌 어댑터 '$name'")
        if (fake && !fakeAllowed) {
            throw FakeNotAllowed("${slot.name}: fake 어댑터 '$name' — demoMode·allowFake 가 꺼져 있다(debug 는 보지 않는다)")
        }
    }

    // --- ① 선언 ---

    data class Choice(val slot: String, val key: String, val adapter: String, val alias: String, val source: Source)

    private fun slotSetting(slot: KitSlot<*>): Any? = props.slots[slot.name]

    /** 바인딩 값 → (어댑터 이름, 계정 별칭). 이름표에 없는 어댑터는 [UnknownAdapter]. */
    fun parseBinding(slot: KitSlot<*>, key: String, value: Any?): Pair<String, String> {
        val where = if (key.isEmpty()) slot.name else "${slot.name}[$key]"
        val name: String
        val alias: String
        if (value is String && value.isNotEmpty()) {
            name = value
            alias = DEFAULT_ACCOUNT
        } else if (value is Map<*, *> && value.keys.all { it == "adapter" || it == "account" }) {
            val got = value["adapter"]
            val given = value["account"] ?: DEFAULT_ACCOUNT
            if (got !is String || got.isEmpty() || given !is String || given.isEmpty()) {
                throw SlotMisconfigured("$where: 바인딩 형식이 틀렸다 $value")
            }
            name = got
            alias = given
        } else {
            throw SlotMisconfigured("$where: 바인딩은 어댑터 이름 또는 {adapter, account} — $value")
        }
        if (slot.adapters[name] == null) {
            throw UnknownAdapter("$where: 모르는 어댑터 '$name' (등록된 이름: ${slot.adapters.all().keys.sorted().joinToString(", ")})")
        }
        return name to alias
    }

    /** 설정 `slots` 의 그 자리 — 키 → 바인딩 값(단수는 키 `""`). */
    fun settingsBindings(slot: KitSlot<*>): Map<String, Any?> {
        val value = slotSetting(slot) ?: return emptyMap()
        if (slot.cardinality == Cardinality.SINGLE) return mapOf("" to value)
        if (value !is Map<*, *>) throw SlotMisconfigured("${slot.name}: keyed 자리의 설정은 {키: 바인딩}")
        return value.entries.associate { slot.keyOf(it.key as String) to it.value }
    }

    private fun defaultFor(slot: KitSlot<*>, key: String): String? {
        slot.defaultAll?.let { return if (it == SAME_NAME) key.takeIf { k -> slot.adapters[k] != null } else it }
        return slot.defaultByKey[key]
    }

    /** ① 해석 순서 — 테넌트 바인딩([bound]) → 설정 `slots`(키 단위) → Slot 기본 → Slot `fake`. 빈 필수 자리는 [SlotEmpty]. */
    fun choose(slot: KitSlot<*>, key: String?, bound: Pair<String, String>? = null): Choice {
        val k = slot.keyOf(key)
        if (bound != null) {
            val (name, alias) = parseBinding(slot, k, mapOf("adapter" to bound.first, "account" to bound.second))
            return Choice(slot.name, k, name, alias, Source.TENANT)
        }
        val configured = settingsBindings(slot)
        if (k in configured) {
            val (name, alias) = parseBinding(slot, k, configured[k])
            return Choice(slot.name, k, name, alias, Source.SETTINGS)
        }
        defaultFor(slot, k)?.let {
            val (name, alias) = parseBinding(slot, k, it)
            return Choice(slot.name, k, name, alias, Source.DEFAULT)
        }
        if (slot.keys == null && slot.cardinality == Cardinality.KEYED) {
            throw UnknownKey("${slot.name}: 어댑터 이름표에도 slots 에도 없는 키 '$k'")
        }
        if (slot.isRequired(k)) throw SlotEmpty("${slot.name}${if (k.isEmpty()) "" else "[$k]"}: 필수 자리가 비었다")
        return Choice(slot.name, k, slot.fake, DEFAULT_ACCOUNT, Source.IMPLICIT_FAKE)
    }

    private fun accountsOf(slot: KitSlot<*>, adapter: String): Map<String, AccountConfig> =
        props.adapters[slot.name]?.get(adapter) ?: emptyMap()

    /** ① 계정 — (자리, 어댑터, 별칭) → (계정 참조, 옵션). 항목 없는 `default` 는 빈 옵션. 같은 (자리, 어댑터)에서 `id` 가 겹치면 구조 오류. */
    fun account(slot: KitSlot<*>, adapter: String, alias: String): Pair<AccountRef, Map<String, Any?>> {
        val accounts = accountsOf(slot, adapter)
        val entry = accounts[alias]
        if (entry == null) {
            if (alias == DEFAULT_ACCOUNT) return AccountRef(slot.name, adapter, alias, DEFAULT_ACCOUNT) to emptyMap()
            val known = accounts.keys.sorted().joinToString(", ").ifEmpty { "없음" }
            throw UnknownAccount("${slot.name}/$adapter: 모르는 계정 별칭 '$alias' (별칭: $known)")
        }
        val seen = mutableMapOf<String, String>()
        for ((other, item) in accounts) {
            val ident = accountId(slot, adapter, other, item)
            seen[ident]?.let { throw SlotMisconfigured("${slot.name}/$adapter: 계정 ID '$ident' 가 '$it'·'$other' 에 겹친다") }
            seen[ident] = other
        }
        allowedTenants(slot, adapter, alias, entry)
        return AccountRef(slot.name, adapter, alias, accountId(slot, adapter, alias, entry)) to entry.options
    }

    private fun accountId(slot: KitSlot<*>, adapter: String, alias: String, entry: AccountConfig): String =
        entry.id?.takeIf { it.isNotEmpty() } ?: throw SlotMisconfigured("${slot.name}/$adapter/$alias: 계정 ID 가 없다(불변 바깥 계정 ID)")

    /** 계정 `tenants` — 허용 slug 집합, `null` 은 명시 공용 `"*"`. 다중 테넌트의 per_tenant 자리 계정은 필수. */
    private fun allowedTenants(slot: KitSlot<*>, adapter: String, alias: String, entry: AccountConfig): Set<String>? {
        val where = "${slot.name}/$adapter/$alias"
        val value = entry.tenants
        if (value == null) {
            if (slot.perTenant && props.multiTenant) {
                throw SlotMisconfigured("$where: 다중 테넌트의 per_tenant 자리 계정은 tenants 가 필수다(목록 또는 \"*\")")
            }
            return null
        }
        if (value == ALL_TENANTS) return null
        if (value is Collection<*> && value.all { it is String && it.isNotEmpty() }) return value.map { it as String }.toSet()
        throw SlotMisconfigured("$where: tenants 는 slug 목록 또는 \"*\" — $value")
    }

    private fun tenantsOf(slot: KitSlot<*>, adapter: String, alias: String): Set<String>? =
        accountsOf(slot, adapter)[alias]?.let { allowedTenants(slot, adapter, alias, it) }

    /** 기록의 계정 `id` → 지금 설정의 별칭. 없으면 [RecordedAccountMissing](다른 계정으로 대신하지 않는다). */
    fun aliasForId(slot: KitSlot<*>, adapter: String, accountId: String): String {
        if (slot.adapters[adapter] == null) throw RecordedAccountMissing("${slot.name}: 기록의 어댑터 '$adapter' 가 이름표에 없다")
        val accounts = accountsOf(slot, adapter)
        for ((alias, entry) in accounts) if (accountId(slot, adapter, alias, entry) == accountId) return alias
        if (accountId == DEFAULT_ACCOUNT && DEFAULT_ACCOUNT !in accounts) return DEFAULT_ACCOUNT
        throw RecordedAccountMissing("${slot.name}/$adapter: 기록의 계정 ID '$accountId' 가 설정에 없다")
    }

    // --- ② 테넌트 ---

    /** 해석할 문맥 테넌트 slug. 다중 테넌트에서 per_tenant 자리를 문맥 없이 해석하면 [SlotTenantRequired]. */
    fun contextTenant(slot: KitSlot<*>): String? {
        if (!props.multiTenant) return null
        val tenant = tenants.currentSlug()
        if (tenant == null && slot.perTenant) throw SlotTenantRequired("${slot.name}: 다중 테넌트에서 문맥 테넌트 없이 해석할 수 없다")
        return tenant
    }

    private fun tenantBinding(slot: KitSlot<*>, key: String, tenant: String?): Pair<String, String>? =
        if (tenant == null || !slot.perTenant) null else bindings.find(slot.name, key, tenant)

    private fun slugOf(tenant: String?): String = tenant ?: DEFAULT_TENANT_SLUG

    /** ② 해석·기록 해석 — 테넌트가 계정 `tenants` 밖이면 [BindingNotAllowed] + 보안 기록. */
    fun admitTenant(slot: KitSlot<*>, ref: AccountRef, tenant: String?, entrance: String) {
        val allowed = tenantsOf(slot, ref.adapter, ref.alias) ?: return
        if (props.multiTenant && tenant == null) {
            denials.record("binding_not_allowed", ref, null, entrance)
            throw BindingNotAllowed("${ref.slot}/${ref.adapter}/${ref.alias}: 테넌트 목록이 있는 계정은 문맥 테넌트 필요")
        }
        val slug = slugOf(tenant)
        if (slug !in allowed) {
            denials.record("binding_not_allowed", ref, tenant, entrance)
            throw BindingNotAllowed("${ref.slot}/${ref.adapter}/${ref.alias}: 테넌트 '$slug' 는 이 계정의 tenants 밖이다")
        }
    }

    /**
     * `bind` — ①–⑤(생성 없이). per_tenant 자리가 아니면 [SlotMisconfigured]. 테넌트가 계정 `tenants` 밖이면 보안 기록
     * (`core.slot.denied`) 뒤 [BindingNotAllowed] — 호출자(`SlotBindings.bind`)가 `AccountNotAllowed` 로 바꾼다.
     */
    fun admitBinding(slot: KitSlot<*>, key: String?, adapter: String, alias: String, tenantSlug: String, entrance: String = "bind"): AccountRef {
        if (!slot.perTenant) throw SlotMisconfigured("${slot.name}: per_tenant 자리가 아니다(설정 slots 로 바꾼다)")
        val k = slot.keyOf(key)
        parseBinding(slot, k, mapOf("adapter" to adapter, "account" to alias))
        val (ref, options) = account(slot, adapter, alias)
        val allowed = tenantsOf(slot, adapter, alias)
        if (allowed != null && tenantSlug !in allowed) {
            denials.record("account_not_allowed", ref, tenantSlug, entrance)
            throw BindingNotAllowed("${slot.name}/$adapter/$alias: 테넌트 '$tenantSlug' 는 tenants 밖이다")
        }
        val cls = load(slot, adapter)
        structure(slot, k, cls)
        accountOptions(cls, ref, options)
        policy(slot, cls, adapter)
        return ref
    }

    // --- ③ 불러오기 ---

    /** 고른 어댑터 클래스만 불러온다. */
    fun load(slot: KitSlot<*>, adapter: String): Class<out KitAdapter> {
        val path = slot.adapters[adapter] ?: throw UnknownAdapter("${slot.name}: 모르는 어댑터 '$adapter'")
        val type = try {
            Class.forName(path, false, Thread.currentThread().contextClassLoader ?: javaClass.classLoader)
        } catch (e: ClassNotFoundException) {
            throw AdapterImportError("${slot.name}/$adapter: $path 를 불러오지 못했다 — '${e.message}' 가 없다. 그 어댑터가 쓰는 sandcorp-kit extras(선택 의존성)를 추가한다", e)
        } catch (e: LinkageError) {
            throw AdapterImportError("${slot.name}/$adapter: $path 를 불러오지 못했다 — ${e.message}. 그 어댑터가 쓰는 sandcorp-kit extras(선택 의존성)를 추가한다", e)
        }
        if (!KitAdapter::class.java.isAssignableFrom(type)) throw AdapterMismatch("${slot.name}/$adapter: $path 는 KitAdapter 하위 클래스가 아니다")
        @Suppress("UNCHECKED_CAST")
        return type as Class<out KitAdapter>
    }

    // --- ④ 구조 ---

    private val structureCache = java.util.concurrent.ConcurrentHashMap<Pair<String, Class<*>>, String>()

    private fun classProblem(slot: KitSlot<*>, cls: Class<out KitAdapter>): String? {
        val spec = adapterSpec(cls) ?: return "${cls.simpleName}: fake 선언이 없다"
        if (cls.simpleName.startsWith("Fake") && !spec.fake) return "${cls.simpleName}: 이름이 Fake 로 시작하는데 fake=false"
        val extra = spec.capabilities.toSet() - slot.capabilities
        if (extra.isNotEmpty()) return "${cls.simpleName}: 자리 ${slot.name} 에 없는 능력 ${extra.sorted()}"
        if (!slot.type.isAssignableFrom(cls)) return "${cls.simpleName}: 자리 인터페이스 ${slot.type.simpleName} 를 구현하지 않는다"
        return null
    }

    /** ④ 클래스 규약(캐시) + 그 키의 요구 능력. */
    fun structure(slot: KitSlot<*>, key: String, cls: Class<out KitAdapter>) {
        val problem = structureCache.getOrPut(slot.name to cls) { classProblem(slot, cls) ?: "" }
        if (problem.isNotEmpty()) throw AdapterMismatch(problem)
        val missing = (slot.requires[key] ?: emptySet()) - (adapterSpec(cls)?.capabilities?.toSet() ?: emptySet())
        if (missing.isNotEmpty()) throw AdapterMismatch("${slot.name}[$key]: ${cls.simpleName} 에 요구 능력 ${missing.sorted()} 가 없다")
    }

    /** ④ `requiredOptions` ⊆ 계정 `options`(빈 값은 없는 것). */
    fun accountOptions(cls: Class<out KitAdapter>, ref: AccountRef, options: Map<String, Any?>) {
        val missing = adapterSpec(cls)?.requiredOptions.orEmpty().filter { options[it] == null || options[it] == "" }.sorted()
        if (missing.isNotEmpty()) throw AdapterMismatch("${ref.slot}/${ref.adapter}/${ref.alias}: 계정 options 에 $missing 가 없다")
    }

    // --- 입구 ---

    /** ①–⑥. HTTP·워커·관리 명령·셸의 해석이 모두 이것이다. */
    @Suppress("UNCHECKED_CAST")
    fun <T : Any> resolve(slot: KitSlot<T>, key: String? = null): T {
        val k = slot.keyOf(key)
        slot.overridden(k)?.let {
            policy(slot, it.javaClass, it.javaClass.simpleName) // 시작 뒤 정책이 바뀌어도
            return it as T
        }
        val (ref, options, cls) = prepare(slot, k)
        return makeAdapter(cls, options, ref) as T
    }

    /** 첫 외부 효과 전에 고정할 (어댑터, 계정 id) — [resolve] 의 ①–⑤(생성 없이). */
    fun pin(slot: KitSlot<*>, key: String? = null): AccountRef {
        val k = slot.keyOf(key)
        slot.overridden(k)?.let {
            policy(slot, it.javaClass, it.javaClass.simpleName)
            return it.account
        }
        return prepare(slot, k).ref
    }

    private data class Prepared(val ref: AccountRef, val options: Map<String, Any?>, val cls: Class<out KitAdapter>)

    private fun prepare(slot: KitSlot<*>, k: String): Prepared {
        val tenant = contextTenant(slot)
        val choice = choose(slot, k, tenantBinding(slot, k, tenant))
        val (ref, options) = account(slot, choice.adapter, choice.alias)
        admitTenant(slot, ref, tenant, "resolve")
        val cls = load(slot, choice.adapter)
        structure(slot, k, cls)
        accountOptions(cls, ref, options)
        policy(slot, cls, choice.adapter)
        return Prepared(ref, options, cls)
    }

    /**
     * 기록 조회 — 기록이 고정한 (어댑터, 계정 id)로 ①–⑥. 지금 테넌트 바인딩을 보지 않는다.
     * 계정이 설정에 없으면 [RecordedAccountMissing], 그 테넌트가 `tenants` 밖이면 [BindingNotAllowed].
     */
    @Suppress("UNCHECKED_CAST")
    fun <T : Any> resolveRecorded(slot: KitSlot<T>, key: String?, tenant: String?, adapter: String, accountId: String): T {
        val k = slot.keyOf(key)
        slot.overridden(k)?.let {
            policy(slot, it.javaClass, it.javaClass.simpleName)
            return it as T
        }
        if (adapter.isEmpty() || accountId.isEmpty()) throw RecordedAccountMissing("${slot.name}[$k]: 기록에 고정된 계정이 없다")
        val alias = aliasForId(slot, adapter, accountId)
        val (ref, options) = account(slot, adapter, alias)
        admitTenant(slot, ref, if (props.multiTenant) tenant else null, "recorded")
        val cls = load(slot, adapter)
        structure(slot, k, cls)
        accountOptions(cls, ref, options)
        policy(slot, cls, adapter)
        return makeAdapter(cls, options, ref) as T
    }

    /** 유효 바인딩 — 클래스를 불러 `fake` 를 읽지만 만들지 않는다. */
    fun describe(slot: KitSlot<*>, key: String? = null): Binding {
        val k = slot.keyOf(key)
        slot.overridden(k)?.let {
            val spec = adapterSpec(it.javaClass)
            return Binding(slot.name, k, spec?.name?.ifEmpty { null } ?: it.javaClass.simpleName, DEFAULT_ACCOUNT, Source.OVERRIDE, spec?.fake == true)
        }
        val choice = choose(slot, k, tenantBindingIfAny(slot, k))
        val cls = load(slot, choice.adapter)
        return Binding(slot.name, k, choice.adapter, choice.alias, choice.source, adapterSpec(cls)?.fake == true)
    }

    /** `describe`·`supports` — 문맥 테넌트가 있으면 그 바인딩, 없으면 설정만(거부하지 않는다). */
    private fun tenantBindingIfAny(slot: KitSlot<*>, key: String): Pair<String, String>? =
        if (!props.multiTenant || !slot.perTenant) null else tenantBinding(slot, key, tenants.currentSlug())

    fun capabilities(slot: KitSlot<*>, key: String? = null): Set<String> {
        val k = slot.keyOf(key)
        slot.overridden(k)?.let { return adapterSpec(it.javaClass)?.capabilities?.toSet() ?: emptySet() }
        return adapterSpec(load(slot, choose(slot, k, tenantBindingIfAny(slot, k)).adapter))?.capabilities?.toSet() ?: emptySet()
    }

    fun supports(slot: KitSlot<*>, capability: String, key: String? = null): Boolean = capability in capabilities(slot, key)

    /** 시험 override — `testing` 일 때만, 인스턴스는 ④·⑤. */
    fun admitOverride(slot: KitSlot<*>, layer: Map<String, KitAdapter>) {
        KitRuntime.requireTesting("${slot.name}.override")
        for ((key, instance) in layer) {
            structure(slot, key, instance.javaClass)
            policy(slot, instance.javaClass, instance.javaClass.simpleName)
        }
    }

    // --- 점검(시작 검사) — ①–⑤, 생성 없이 ---

    enum class ProblemKind(val id: String) { STRUCTURE("kit_core.E151"), POLICY("kit_core.E152") }

    data class Problem(val kind: ProblemKind, val slot: String, val message: String)

    /** 점검이 보는 키 — 단수는 `""`, 닫힌 keyed 는 선언 키, 열린 keyed 는 설정·기본·`usedKeys`. */
    fun slotKeys(slot: KitSlot<*>): List<String> {
        if (slot.cardinality == Cardinality.SINGLE) {
            if (slot.active != null && !slot.active.invoke() && slotSetting(slot) == null) return emptyList()
            return listOf("")
        }
        slot.keys?.let { return it.sorted() }
        val named = settingsBindings(slot).keys.toMutableSet()
        named += slot.defaultByKey.keys
        slot.usedKeys?.invoke()?.filterTo(named) { it in named || defaultFor(slot, it) != null }
        return named.sorted()
    }

    /** 키 하나의 유효 바인딩을 ①–⑤로 본다(생성 없이). 기본으로 채운 키는 계정 항목이 있을 때만 계정 옵션을 본다. */
    fun checkBinding(slot: KitSlot<*>, key: String) {
        val choice = choose(slot, key)
        val cls = load(slot, choice.adapter)
        structure(slot, key, cls)
        val hasEntry = choice.alias in accountsOf(slot, choice.adapter)
        if (choice.source == Source.SETTINGS || hasEntry) {
            val (ref, options) = account(slot, choice.adapter, choice.alias)
            accountOptions(cls, ref, options)
        }
        policy(slot, cls, choice.adapter)
    }

    fun problems(): List<Problem> {
        val found = mutableListOf<Problem>()
        if (props.demoMode && props.demoLive) found += Problem(ProblemKind.POLICY, "", "demoMode 와 demoLive 가 함께 켜졌다")
        val slots = KitSlot.all()
        props.slots.keys.filter { it !in slots }.forEach { found += Problem(ProblemKind.STRUCTURE, it, "slots: 모르는 자리 '$it'") }
        props.adapters.keys.filter { it !in slots }.forEach { found += Problem(ProblemKind.STRUCTURE, it, "adapters: 모르는 자리 '$it'") }
        slots.values.forEach { found += slotProblems(it) }
        return found.distinct()
    }

    private fun slotProblems(slot: KitSlot<*>): List<Problem> {
        val found = mutableListOf<Problem>()

        fun note(error: Exception) {
            val kind = if (error is DemoModeViolation || error is FakeNotAllowed) ProblemKind.POLICY else ProblemKind.STRUCTURE
            found += Problem(kind, slot.name, error.message.orEmpty())
        }

        val keys = try {
            slotKeys(slot)
        } catch (e: SlotMisconfigured) {
            note(e)
            return found
        }
        for (key in keys) {
            try {
                checkBinding(slot, key)
            } catch (e: SlotMisconfigured) {
                note(e)
            }
        }
        for (key in slot.fallback.keys) {
            try {
                slot.chain(key)
            } catch (e: Exception) {
                note(e)
            }
        }
        props.adapters[slot.name]?.forEach { (adapter, accounts) ->
            if (slot.adapters[adapter] == null) {
                found += Problem(ProblemKind.STRUCTURE, slot.name, "adapters: 모르는 어댑터 '$adapter'")
                return@forEach
            }
            accounts.keys.forEach { alias ->
                try {
                    account(slot, adapter, alias)
                } catch (e: SlotMisconfigured) {
                    note(e)
                }
            }
        }
        return found
    }

    companion object {
        const val DEFAULT_ACCOUNT = "default"
        const val ALL_TENANTS = "*"
        const val DEFAULT_TENANT_SLUG = "default"
    }
}
