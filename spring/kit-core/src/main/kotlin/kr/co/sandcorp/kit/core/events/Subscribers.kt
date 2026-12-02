package kr.co.sandcorp.kit.core.events

import kr.co.sandcorp.kit.core.errors.KitConfigError
import org.springframework.beans.factory.SmartInitializingSingleton
import org.springframework.context.ApplicationContext
import org.springframework.core.annotation.AnnotatedElementUtils
import org.springframework.util.ClassUtils
import java.lang.reflect.Method

/**
 * 구독자 선언 — 스프링 빈의 메서드 `fun on(event: EventEnvelope)` 에 단다. 이름은 `spec/events.md` 의 카탈로그(또는 [EventCatalog.declare])에 있어야 하고
 * 그룹은 `<모듈>.<…>` 소문자다. 구독자 효과는 DB 쓰기와 `follow_up` 뿐이다(배달 중 효과 입구는 막힌다).
 */
@Target(AnnotationTarget.FUNCTION)
@Retention(AnnotationRetention.RUNTIME)
@MustBeDocumented
annotation class KitSubscriber(val name: String, val group: String)

/** 등록된 구독자 하나. */
class Subscriber(val name: String, val group: String, val bean: Any, val method: Method) {
    fun invoke(envelope: EventEnvelope) {
        try {
            method.invoke(bean, envelope)
        } catch (error: java.lang.reflect.InvocationTargetException) {
            throw error.targetException
        }
    }

    internal fun identity(): Triple<String, String, String> = Triple(name, group, "${method.declaringClass.name}#${method.name}")
}

/** (이벤트 이름, 그룹) → 구독자. 같은 키가 다른 메서드로 겹치면 설정 오류. */
class SubscriberRegistry(private val catalog: EventCatalog) {
    private val entries = LinkedHashMap<Pair<String, String>, Subscriber>()

    @Synchronized
    fun register(subscriber: Subscriber): Subscriber {
        catalog.requireKnown(subscriber.name)
        if (!validGroup(subscriber.group)) throw KitConfigError("구독 그룹은 `<모듈>.<…>` 소문자: '${subscriber.group}'")
        val key = subscriber.name to subscriber.group
        val old = entries[key]
        if (old != null && old.identity() != subscriber.identity()) {
            throw KitConfigError("구독자가 겹친다: ${subscriber.name} / ${subscriber.group}")
        }
        entries[key] = subscriber
        return subscriber
    }

    @Synchronized
    operator fun get(name: String, group: String): Subscriber? = entries[name to group]

    /** 그 이벤트의 구독자(그룹순). */
    @Synchronized
    fun forEvent(name: String): List<Subscriber> = entries.values.filter { it.name == name }.sortedBy { it.group }

    fun groupsFor(name: String): List<String> = forEvent(name).map { it.group }
}

/** 시작 때 `@KitSubscriber` 메서드를 모은다 — 틀린 선언은 기동 실패. */
class KitSubscriberCollector(private val context: ApplicationContext, private val registry: SubscriberRegistry) : SmartInitializingSingleton {
    override fun afterSingletonsInstantiated() {
        for (name in context.beanDefinitionNames) {
            val type = context.getType(name) ?: continue
            val target = ClassUtils.getUserClass(type)
            for (method in target.declaredMethods) {
                val found = AnnotatedElementUtils.findMergedAnnotation(method, KitSubscriber::class.java) ?: continue
                if (method.parameterCount != 1 || method.parameterTypes[0] != EventEnvelope::class.java) {
                    throw KitConfigError("구독자 메서드는 (EventEnvelope) 하나만 받는다: ${target.name}#${method.name}")
                }
                method.isAccessible = true
                registry.register(Subscriber(found.name, found.group, context.getBean(name), method))
            }
        }
    }
}
