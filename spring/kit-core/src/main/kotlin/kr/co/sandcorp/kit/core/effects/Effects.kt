package kr.co.sandcorp.kit.core.effects

import kr.co.sandcorp.kit.core.errors.KitConfigError

// 구독자 배달 표지와 효과 입구 가드(design.md M0.2 ⑤ 「구독자 효과」).
//
// 배달(`@KitSubscriber` 처리기)이 표지를 세우고, 효과 입구(전송기 `fetch`·채널 `send`·제공자 호출)가
// [guardEffect] 로 표지를 본다. 표지가 서 있으면 [SubscriberSideEffect](설정 오류 → 워커가 dead + 알림).

/** 구독자 배달 중의 직접 효과(전송기·채널·제공자·메일). 구독자는 DB 쓰기와 follow_up 만 한다. */
class SubscriberSideEffect(message: String) : KitConfigError(message)

data class Delivery(val group: String, val key: String)

private val delivering = ThreadLocal<Delivery?>()

fun currentDelivery(): Delivery? = delivering.get()

/** 구독자 호출을 감싼다 — 안에서는 효과 입구가 막힌다. */
fun <T> delivering(group: String, key: String, block: () -> T): T {
    val before = delivering.get()
    delivering.set(Delivery(group, key))
    try {
        return block()
    } finally {
        if (before == null) delivering.remove() else delivering.set(before)
    }
}

/** 효과 입구가 부른다 — 구독자 배달 중이면 [SubscriberSideEffect], 밖이면 아무것도 안 한다. */
fun guardEffect(what: String) {
    val delivery = delivering.get() ?: return
    throw SubscriberSideEffect("구독자 ${delivery.group} 의 직접 효과($what) — 구독자는 DB 쓰기와 follow_up 만 한다")
}
