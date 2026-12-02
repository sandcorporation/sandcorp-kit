package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.core.clock.KitClock

/**
 * JWKS 캐시 — authkit J1–J5.
 * - 비었거나 [ttl] 보다 오래되면 받는다.
 * - 모르는 `kid` 면 곧바로 한 번 더 받되 [minRefetch] 에 한 번까지.
 * - 받기에 실패하면 옛 키를 그대로 쓰고 [minRefetch] 동안 다시 받지 않는다.
 * - 받기에 성공하면 캐시 전체를 바꾼다(JWKS 에서 빠진 키는 여기서도 빠진다).
 */
class JwksCache(
    private val url: String,
    private val issuer: String,
    private val gate: AuthGate,
    private val ttl: Double = TTL_SECONDS,
    private val minRefetch: Double = MIN_REFETCH_SECONDS,
) {
    private var keys: Map<String, JwkKey> = emptyMap()
    private var fetchedAt: Double? = null
    private var failedAt: Double? = null
    private var unknownKidAt: Double? = null

    @Synchronized
    fun keyFor(kid: String): JwkKey? {
        val at = KitClock.now().toEpochMilli() / 1000.0
        val stale = fetchedAt.let { it == null || at - it >= ttl }
        if (stale && !within(failedAt, at)) {
            refresh(at)
        } else if (kid !in keys && !within(unknownKidAt, at)) {
            unknownKidAt = at
            refresh(at)
        }
        return keys[kid]
    }

    private fun within(moment: Double?, at: Double) = moment != null && at - moment < minRefetch

    private fun refresh(at: Double) {
        val found = try {
            Jwt.usableKeys(readJsonObject(gate.jwks(url, issuer).fetch(url, headers = mapOf("Accept" to "application/json"))))
        } catch (_: Exception) { // 관문 거부·실패, 상태·JSON·모양 실패: 가진 키로 계속 검증한다(J4)
            failedAt = at
            return
        }
        keys = found
        fetchedAt = at
        failedAt = null
    }

    companion object {
        const val TTL_SECONDS = 600.0
        const val MIN_REFETCH_SECONDS = 60.0
    }
}

/** (주소, issuer) 하나에 캐시 하나. */
class JwksCaches(private val gate: AuthGate) {
    private val caches = java.util.concurrent.ConcurrentHashMap<Pair<String, String>, JwksCache>()

    fun cache(url: String, issuer: String): JwksCache = caches.computeIfAbsent(url to issuer) { JwksCache(url, issuer, gate) }

    fun clear() = caches.clear()
}
