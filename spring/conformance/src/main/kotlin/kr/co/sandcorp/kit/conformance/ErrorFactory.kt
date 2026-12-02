package kr.co.sandcorp.kit.conformance

import kr.co.sandcorp.kit.core.errors.KitConfigError
import kr.co.sandcorp.kit.core.errors.KitException
import kr.co.sandcorp.kit.core.ext.ImproperlyConfigured
import org.springframework.beans.factory.config.BeanDefinition
import org.springframework.context.annotation.ClassPathScanningCandidateComponentProvider
import org.springframework.core.type.filter.AssignableTypeFilter
import tools.jackson.databind.JsonNode
import kotlin.reflect.KClass
import kotlin.reflect.full.primaryConstructor

/**
 * 벡터의 `{"class", "args", "kwargs"}` 로 오류를 만든다. 클래스는 Python 점 경로의 마지막 이름으로 찾는다
 * (`kr.co.sandcorp.kit` 아래 [KitException] 하위 — 모듈마다 같은 이름으로 선언한다).
 */
object ErrorFactory {
    /** Spring 판 범위 밖 모듈(spec/vectors 는 Django 판의 모듈도 담는다). */
    val OUT_OF_SCOPE = setOf("jobs", "storage", "payments", "documents", "privacy")

    /** 이 사슬의 뒤 티켓이 더하는 모듈 — 그 티켓이 이 목록에서 뺀다. */
    val LATER_MODULES = setOf("ai", "auth", "mcp", "notify", "sheets", "perm", "audit")

    /** 벡터의 갈래 이름(`expect.error`·`also`)이 이 오류의 클래스·상위 클래스·표지 인터페이스 이름인가. */
    fun isA(error: Throwable, name: String): Boolean {
        val wanted = JVM_NAMES[name] ?: name
        val seen = mutableSetOf<Class<*>>()
        fun walk(type: Class<*>?): Boolean {
            if (type == null || !seen.add(type)) return false
            return type.simpleName == wanted || type.interfaces.any { walk(it) } || walk(type.superclass)
        }
        return walk(error.javaClass)
    }

    /** Python 내장 오류 이름 → JVM 표지 인터페이스(PR 「명세와 다름」). */
    private val JVM_NAMES = mapOf("KeyError" to "KeyLookupError", "ValueError" to "ValueLookupError")

    fun moduleOf(path: String): String = path.removePrefix("sandcorp_kit.").substringBefore('.')

    private val classes: Map<String, KClass<*>> by lazy {
        val scanner = ClassPathScanningCandidateComponentProvider(false)
        scanner.addIncludeFilter(AssignableTypeFilter(KitException::class.java))
        scanner.findCandidateComponents("kr.co.sandcorp.kit").associate { def: BeanDefinition ->
            val type = Class.forName(def.beanClassName).kotlin
            type.simpleName!! to type
        }
    }

    fun build(spec: JsonNode): Throwable {
        val path = spec["class"].asString()
        val simple = path.substringAfterLast('.')
        if (simple == "KitConfigError") return KitConfigError(spec["args"].first().asString())
        if (simple == "ImproperlyConfigured") return ImproperlyConfigured(spec["args"].first().asString())
        val type = classes[simple] ?: error("오류 클래스를 찾지 못했다: $path")
        val ctor = checkNotNull(type.primaryConstructor) { "주 생성자 없음: $simple" }
        val args = mutableMapOf<kotlin.reflect.KParameter, Any?>()
        val positional = (spec["args"] as Iterable<JsonNode>).toList()
        ctor.parameters.take(positional.size).forEachIndexed { i, p -> args[p] = value(positional[i], p) }
        spec["kwargs"]?.properties()?.forEach { (key, node) ->
            val name = key.split('_').mapIndexed { i, s -> if (i == 0) s else s.replaceFirstChar(Char::uppercase) }.joinToString("")
            val param = ctor.parameters.firstOrNull { it.name == name } ?: error("$simple: 모르는 인자 $key")
            args[param] = value(node, param)
        }
        return ctor.callBy(args) as Throwable
    }

    /** JSON 정수는 Long 으로 읽히므로 생성자가 Int 를 받으면 맞춘다. */
    private fun value(node: JsonNode, param: kotlin.reflect.KParameter): Any? {
        val plain = Vectors.plain(node)
        return if (plain is Long && param.type.classifier == Int::class) plain.toInt() else plain
    }
}
