package kr.co.sandcorp.kit.core.listing

/** 이 필드를 읽는 데 필요한 스코프 — 스코프가 없는 주체에게는 출력·검색·필터·정렬·집계에서 모두 빠진다(필드 공개). */
@Target(AnnotationTarget.PROPERTY, AnnotationTarget.FIELD)
@Retention(AnnotationRetention.RUNTIME)
annotation class ReadScope(val value: String)

/** 비밀 필드(비밀번호·토큰·키 해시) — 어떤 출력에도 나가지 않고 목록 정의에 둘 수 없다. */
@Target(AnnotationTarget.PROPERTY, AnnotationTarget.FIELD)
@Retention(AnnotationRetention.RUNTIME)
annotation class Secret

/** 쿼리 인자·정의·감사의 이름(`starts_at`)은 snake_case, 모델의 속성(`startsAt`)은 camelCase 다. */
fun camelOf(name: String): String =
    name.split("_").filter { it.isNotEmpty() }.let { parts -> parts.first() + parts.drop(1).joinToString("") { it.replaceFirstChar(Char::uppercase) } }
