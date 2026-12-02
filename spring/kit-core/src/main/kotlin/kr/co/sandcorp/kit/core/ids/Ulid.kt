package kr.co.sandcorp.kit.core.ids

import kr.co.sandcorp.kit.core.clock.KitClock
import java.security.SecureRandom

/** ULID(26자 Crockford base32) — 시각 48비트 + 난수 80비트. 같은 밀리초 안에서는 단조 증가한다. */
object Ulid {
    private const val ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    private val random = SecureRandom()
    private var lastMillis = -1L
    private var lastRandom = ByteArray(10)

    @Synchronized
    fun next(): String {
        val millis = KitClock.now().toEpochMilli()
        if (millis == lastMillis) {
            var i = 9
            while (i >= 0) { // 같은 밀리초 — 난수에 1 을 더한다
                lastRandom[i] = (lastRandom[i] + 1).toByte()
                if (lastRandom[i].toInt() != 0) break
                i--
            }
        } else {
            lastMillis = millis
            lastRandom = ByteArray(10).also(random::nextBytes)
        }
        var value = java.math.BigInteger.valueOf(millis).shiftLeft(80).or(java.math.BigInteger(1, lastRandom))
        val out = CharArray(26)
        for (i in 25 downTo 0) {
            out[i] = ALPHABET[value.and(java.math.BigInteger.valueOf(31)).toInt()]
            value = value.shiftRight(5)
        }
        return String(out)
    }

    fun isValid(text: String): Boolean = text.length == 26 && text.all { it in ALPHABET }
}
