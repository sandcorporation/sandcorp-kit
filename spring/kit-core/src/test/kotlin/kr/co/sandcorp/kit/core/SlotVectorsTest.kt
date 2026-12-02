package kr.co.sandcorp.kit.core

import kr.co.sandcorp.kit.conformance.ErrorFactory
import kr.co.sandcorp.kit.conformance.Vectors
import kr.co.sandcorp.kit.core.ext.AccountConfig
import kr.co.sandcorp.kit.core.ext.AccountRef
import kr.co.sandcorp.kit.core.ext.AdapterSpec
import kr.co.sandcorp.kit.core.ext.Cardinality
import kr.co.sandcorp.kit.core.ext.KitAdapter
import kr.co.sandcorp.kit.core.ext.KitProperties
import kr.co.sandcorp.kit.core.ext.KitRuntime
import kr.co.sandcorp.kit.core.ext.KitSlot
import kr.co.sandcorp.kit.core.ext.KitSlotResolver
import kr.co.sandcorp.kit.core.ext.KitTesting
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertSame
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.BeforeEach
import org.junit.jupiter.api.TestFactory
import tools.jackson.databind.JsonNode
import java.util.concurrent.CopyOnWriteArrayList

/** 시험 자리 인터페이스 — `put(item, urgent)`. */
interface Box {
    fun put(item: String, urgent: Boolean = false): String
}

/** 만든 인스턴스를 센다(`instances`). */
open class CountedBox(options: Map<String, Any?>, account: AccountRef) : KitAdapter(options, account), Box {
    init {
        made += javaClass.simpleName
    }

    override fun put(item: String, urgent: Boolean): String = item

    companion object {
        val made: MutableList<String> = CopyOnWriteArrayList()
    }
}

@AdapterSpec(fake = false, capabilities = ["lookup"], requiredOptions = ["TOKEN"], name = "real")
class RealBox(options: Map<String, Any?>, account: AccountRef) : CountedBox(options, account)

@AdapterSpec(fake = false, name = "plain")
class PlainBox(options: Map<String, Any?>, account: AccountRef) : CountedBox(options, account)

@AdapterSpec(fake = true, capabilities = ["lookup"], name = "fake")
class FakeBox(options: Map<String, Any?>, account: AccountRef) : CountedBox(options, account)

@AdapterSpec(fake = true, capabilities = ["lookup"], name = "stub")
class StubBox(options: Map<String, Any?>, account: AccountRef) : CountedBox(options, account)

/** 인터페이스를 구현하지 않는다(메서드 없음). */
@AdapterSpec(fake = false, name = "no_method")
class NoMethodBox(options: Map<String, Any?>, account: AccountRef) : KitAdapter(options, account)

/** 인터페이스를 구현하지 않는다(매개변수가 다른 메서드만 있다). */
@AdapterSpec(fake = false, name = "wrong_params")
class WrongParamsBox(options: Map<String, Any?>, account: AccountRef) : KitAdapter(options, account) {
    @Suppress("unused")
    fun put(thing: String): String = thing
}

@AdapterSpec(fake = false, capabilities = ["teleport"], name = "extra_capability")
class TeleportBox(options: Map<String, Any?>, account: AccountRef) : CountedBox(options, account)

/** 이름이 Fake 로 시작하는데 fake=false. */
@AdapterSpec(fake = false, name = "fake_named_real")
class FakeLooking(options: Map<String, Any?>, account: AccountRef) : CountedBox(options, account)

/** fake 선언(@AdapterSpec)이 없다. */
class UndeclaredBox(options: Map<String, Any?>, account: AccountRef) : CountedBox(options, account)

/** `core/ext/slot.json` — 공통 해석 경계 ①–⑥. */
class SlotVectorsTest {
    private val vector = Vectors.load("core/ext/slot.json")
    private val fixtures = vector.fixtures

    @BeforeEach
    fun on() {
        KitRuntime.testing = true
        KitRuntime.seal()
    }

    @AfterEach
    fun off() {
        KitRuntime.reset()
    }

    private fun paths(): Map<String, String> = (fixtures["adapters"]!!.properties()).associate { (name, spec) ->
        name to if (spec["module"]?.asString() == "missing") {
            "tests.no_such_adapter_module.${spec["class"].asString()}"
        } else {
            "${SlotVectorsTest::class.java.packageName}.${spec["class"].asString()}"
        }
    }

    private fun strings(node: JsonNode?): List<String> = (node as Iterable<JsonNode>?)?.map { it.asString() }.orEmpty()

    private fun demoBox(case: kr.co.sandcorp.kit.conformance.VectorCase): KitSlot<Box> {
        val spec = fixtures["slot"]!!
        return KitSlot(
            spec["name"].asString(),
            Box::class.java,
            fake = spec["fake"].asString(),
            adapters = paths(),
            cardinality = Cardinality.KEYED,
            keys = strings(spec["keys"]),
            requiredKeys = strings(case["required"]).toSet(),
            defaultByKey = spec["default"].properties().associate { it.key to it.value.asString() },
            capabilities = strings(spec["capabilities"]),
            requires = spec["requires"].properties().associate { it.key to strings(it.value) },
            fallback = spec["fallback"].properties().associate { it.key to it.value.asString() },
        )
    }

    private fun properties(case: kr.co.sandcorp.kit.conformance.VectorCase): KitProperties {
        val rule = case["policy"]
        fun flag(name: String) = rule?.get(name)?.asBoolean() ?: false
        return KitProperties().apply {
            demoMode = flag("demo")
            demoLive = flag("demo_live")
            allowFake = flag("allow_fake")
            testing = flag("testing")
            case["slots"]?.let { slots = mapOf("demo.box" to Vectors.plain(it)) }
            case["accounts"]?.let { accounts ->
                adapters = mapOf(
                    "demo.box" to accounts.properties().associate { (adapter, aliases) ->
                        adapter to aliases.properties().associate { (alias, entry) ->
                            alias to AccountConfig(
                                id = entry["ID"]?.asString(),
                                options = entry["OPTIONS"]?.properties()?.associate { it.key to it.value.asString() }.orEmpty(),
                            )
                        }
                    },
                )
            }
        }
    }

    private fun checkIds(resolver: KitSlotResolver): List<String> =
        resolver.problems().filter { it.slot == "demo.box" }.map { it.kind.id }.distinct().sorted()

    private fun made(adapterKey: String): KitAdapter {
        val cls = Class.forName("${SlotVectorsTest::class.java.packageName}.${fixtures["adapters"][adapterKey]["class"].asString()}")
        return cls.getConstructor(Map::class.java, AccountRef::class.java).newInstance(emptyMap<String, Any?>(), AccountRef("demo.box", "x", "default", "default")) as KitAdapter
    }

    @TestFactory
    fun slot() = vector.tests(setOf("op", "key", "policy", "slots", "accounts", "adapter", "required")) { case ->
        KitTesting.isolated {
            KitTesting.unsealed {
                val slot = demoBox(case)
                val key = case["key"]!!.asString()
                val expect = case.expect
                val instance = if (case["op"]!!.asString() == "override") made(case["adapter"]!!.asString()) else null
                val props = properties(case)
                val resolver = KitSlotResolver(props)
                CountedBox.made.clear()
                KitRuntime.testing = props.testing
                try {
                    when (case["op"]!!.asString()) {
                        "chain" -> assertEquals(strings(expect["chain"]), slot.chain(key))
                        "override" -> override(slot, resolver, key, checkNotNull(instance), expect)
                        else -> resolve(slot, resolver, key, expect)
                    }
                } finally {
                    KitRuntime.testing = true
                }
            }
        }
    }

    private fun override(slot: KitSlot<Box>, resolver: KitSlotResolver, key: String, instance: KitAdapter, expect: JsonNode) {
        if (expect.has("error")) {
            val raised = runCatching { slot.override(mapOf(key to instance), resolver).close() }.exceptionOrNull()
            checkNotNull(raised) { "오류가 나지 않았다" }
            assertTrue(ErrorFactory.isA(raised, expect["error"].asString()), raised.javaClass.simpleName)
            return
        }
        slot.override(mapOf(key to instance), resolver).use {
            val binding = resolver.describe(slot, key)
            assertEquals(expect["adapter"].asString(), binding.adapter)
            assertEquals(expect["source"].asString(), binding.source.wire)
            assertEquals(expect["fake"].asBoolean(), binding.fake)
            assertSame(instance, resolver.resolve(slot, key))
        }
    }

    private fun resolve(slot: KitSlot<Box>, resolver: KitSlotResolver, key: String, expect: JsonNode) {
        assertEquals(strings(expect["check"]), checkIds(resolver))
        if (expect.has("error")) {
            val raised = runCatching { resolver.resolve(slot, key) }.exceptionOrNull()
            checkNotNull(raised) { "오류가 나지 않았다" }
            val want = expect["error"].asString()
            assertTrue(raised.javaClass.simpleName == want || ErrorFactory.isA(raised, want) && raised.javaClass.simpleName == want, "${raised.javaClass.simpleName} != $want: ${raised.message}")
            expect["message_contains"]?.let { texts -> strings(texts).forEach { assertTrue(raised.message.orEmpty().contains(it), "${raised.message} 에 '$it' 없음") } }
            assertEquals(expect["instances"].asInt(), CountedBox.made.size)
            return
        }
        val instance = resolver.resolve(slot, key)
        val binding = resolver.describe(slot, key)
        assertEquals(expect["adapter"].asString(), binding.adapter)
        assertEquals(expect["account"].asString(), (instance as KitAdapter).account.id)
        assertEquals(expect["source"].asString(), binding.source.wire)
        assertEquals(expect["fake"].asBoolean(), binding.fake)
        assertEquals(fixtures["adapters"][binding.adapter]["class"].asString(), instance.javaClass.simpleName)
    }
}
