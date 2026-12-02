package kr.co.sandcorp.kit.auth

import kr.co.sandcorp.kit.conformance.Vectors
import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.TestFactory

class TotpVectorsTest {
    private val vector = Vectors.load("auth/totp.json")
    private val secret = vector.fixtures.get("secret_ascii").asString().toByteArray()

    @TestFactory
    fun cases() = vector.tests(setOf("op", "unix", "code", "last_step")) { c ->
        val unix = c["unix"]!!.asLong()
        when (val op = c["op"]!!.asString()) {
            "code" -> assertEquals(c.expect.get("code").asString(), Totp.code(secret, unix))
            "match" -> {
                val got = Totp.match(secret, c["code"]!!.asString(), unix, c["last_step"]!!.asLong())
                val want = c.expect.get("step")
                assertEquals(if (want.isNull) null else want.asLong(), got)
            }
            else -> error("모르는 op $op")
        }
    }

    @org.junit.jupiter.api.Test
    fun base32RoundTrip() {
        val b32 = vector.fixtures.get("secret_base32").asString()
        assertEquals(b32, Totp.base32(secret))
        assertArrayEquals(secret, Totp.fromBase32(b32))
    }
}
