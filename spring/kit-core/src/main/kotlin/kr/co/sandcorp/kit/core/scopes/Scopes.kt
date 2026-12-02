package kr.co.sandcorp.kit.core.scopes

/**
 * 스코프 문법과 비교(spec/modules/perm.md 「스코프 문법」). 스코프는 `<자원>.<동작>`(소문자 `[a-z_]+`)이고, 가진 쪽(역할·토큰)은
 * 와일드카드 `<자원>.*`·`*` 를 쓸 수 있다. 요구하는 쪽은 언제나 구체 스코프다. `Principal.scopes` 는 와일드카드를 그대로 담는다.
 */
object Scopes {
    const val ALL = "*"
    private val PATTERN = Regex("[a-z_]+\\.(?:[a-z_]+|\\*)")
    private val CONCRETE = Regex("[a-z_]+\\.[a-z_]+")

    /** 가진 쪽에 둘 수 있는 값인가(구체 스코프·`<자원>.*`·`*`). */
    fun isPattern(value: String): Boolean = value == ALL || PATTERN.matches(value)

    /** 요구하는 쪽의 구체 스코프인가. */
    fun isScope(value: String): Boolean = CONCRETE.matches(value)

    fun invalidPatterns(values: Iterable<String>): List<String> = values.filter { !isPattern(it) }.toSortedSet().toList()

    private fun covers(held: String, wanted: String): Boolean {
        if (held == ALL || held == wanted) return true
        return held.endsWith(".*") && wanted != ALL && wanted.startsWith(held.dropLast(1))
    }

    /** 가진 패턴들이 [wanted](구체 스코프 또는 패턴)를 덮나. */
    fun covers(held: Iterable<String>, wanted: String): Boolean = held.any { covers(it, wanted) }

    /** [scope](구체 스코프)를 가졌나. 틀린 문법이면 [IllegalArgumentException] — 요구 쪽 실수를 감추지 않는다. */
    fun has(held: Iterable<String>, scope: String): Boolean {
        require(isScope(scope)) { "구체 스코프가 아니다: '$scope'" }
        return covers(held, scope)
    }

    /** 위임 상한: [wanted] 의 모든 패턴이 [held] 의 부분집합인가. */
    fun coversAll(held: Iterable<String>, wanted: Iterable<String>): Boolean {
        val patterns = held.toList()
        return wanted.all { covers(patterns, it) }
    }

    /** 다른 패턴이 덮는 패턴을 뺀다(`{booking.*, booking.read}` → `{booking.*}`). */
    fun normalize(patterns: Iterable<String>): Set<String> {
        val items = patterns.toSet()
        return items.filter { p -> items.none { q -> q != p && covers(q, p) } }.toSet()
    }

    /** 두 패턴 집합 모두가 가진 스코프(위임: 토큰 스코프 ∩ 역할 스코프). */
    fun intersect(a: Iterable<String>, b: Iterable<String>): Set<String> {
        val met = mutableSetOf<String>()
        for (x in a) for (y in b) {
            if (covers(x, y)) met += y else if (covers(y, x)) met += x
        }
        return normalize(met)
    }
}
