package kr.co.sandcorp.kit.conformance

import org.junit.jupiter.api.DynamicTest
import tools.jackson.databind.JsonNode
import tools.jackson.databind.json.JsonMapper
import java.nio.file.Files
import java.nio.file.Path

/** 적합성 벡터(`spec/vectors/`) 한 파일. 모양은 `spec/vectors/README.md`. */
class Vector(val file: String, val root: JsonNode) {
    val fixtures: JsonNode get() = root.get("fixtures") ?: Vectors.MAPPER.createObjectNode()
    val cases: List<VectorCase>

    init {
        val raw = root.get("cases")?.toList().orEmpty()
        cases = raw.map { VectorCase(file, it) }
        val names = cases.map { it.name }
        require(names.size == names.toSet().size) { "$file: 사례 이름이 겹친다" }
    }

    /**
     * 사례마다 JUnit 동적 시험 하나. [keys] 밖의 키가 있으면 실행기가 모르는 입력이라 실패한다
     * (README: 모르는 `op`·키는 건너뛰지 않고 시험 실패로 다룬다).
     */
    fun tests(keys: Set<String>, skip: (VectorCase) -> String? = { null }, run: (VectorCase) -> Unit): List<DynamicTest> =
        cases.map { case ->
            DynamicTest.dynamicTest(case.name) {
                val unknown = case.node.propertyNames().asSequence().toSet() - keys - setOf("name", "expect")
                check(unknown.isEmpty()) { "${case.name}: 모르는 키 ${unknown.sorted()}" }
                val reason = skip(case)
                org.junit.jupiter.api.Assumptions.assumeTrue(reason == null, reason ?: "")
                run(case)
            }
        }
}

class VectorCase(val file: String, val node: JsonNode) {
    /** 사례 이름 — `name`, 없으면 `why`(event-key 벡터). */
    val name: String get() = (node.get("name") ?: node.get("why") ?: error("$file: 사례에 name·why 가 없다")).asString()
    val expect: JsonNode get() = node.get("expect")

    operator fun get(key: String): JsonNode? = node.get(key)

    fun has(key: String): Boolean = node.has(key)

    override fun toString(): String = "$file#$name"
}

object Vectors {
    val MAPPER: JsonMapper = JsonMapper.builder().build()

    /** 저장소 루트의 `spec/vectors`. 어느 모듈의 시험에서 불러도 같은 곳을 찾는다. */
    val root: Path by lazy {
        var dir: Path? = Path.of("").toAbsolutePath()
        while (dir != null && !Files.isDirectory(dir.resolve("spec/vectors"))) dir = dir.parent
        checkNotNull(dir) { "spec/vectors 를 찾지 못했다" }.resolve("spec/vectors")
    }

    fun load(name: String): Vector = Vector(name, MAPPER.readTree(Files.readString(root.resolve(name))))

    fun path(name: String): Path = root.resolve(name)

    /** JSON 값을 Kotlin 값(Map·List·String·Number·Boolean·null)으로. */
    fun plain(node: JsonNode?): Any? = when {
        node == null || node.isNull -> null
        node.isObject -> node.properties().associate { it.key to plain(it.value) }
        node.isArray -> (node as Iterable<JsonNode>).map { plain(it) }
        node.isString -> node.asString()
        node.isBoolean -> node.asBoolean()
        node.isIntegralNumber -> node.asLong()
        else -> node.asDouble()
    }
}
