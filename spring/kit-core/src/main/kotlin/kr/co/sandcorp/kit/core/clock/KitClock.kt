package kr.co.sandcorp.kit.core.clock

import java.time.Clock
import java.time.Duration
import java.time.Instant
import java.time.ZoneOffset

/**
 * 시각 주입(`spec/modules/core.md` 「시각」). 키트 코드는 `Instant.now()` 대신 [KitClock.now] 를 쓴다.
 * 시험은 [KitClock.fixed] 로 바꾼다.
 */
object KitClock {
    @Volatile
    private var current: Clock = Clock.systemUTC()

    fun now(): Instant = current.instant()

    fun clock(): Clock = current

    /** 멈춘 시계로 블록을 돈다 — 돌려주는 [FixedClock] 의 `advance` 로만 움직인다. */
    fun <T> fixed(at: Instant = Instant.parse("2026-01-01T00:00:00Z"), block: (FixedClock) -> T): T {
        val fixed = FixedClock(at)
        val before = current
        current = fixed
        try {
            return block(fixed)
        } finally {
            current = before
        }
    }
}

/** 멈춘 시계. */
class FixedClock(var at: Instant) : Clock() {
    override fun getZone() = ZoneOffset.UTC

    override fun withZone(zone: java.time.ZoneId?): Clock = this

    override fun instant(): Instant = at

    fun advance(seconds: Long) {
        at = at.plus(Duration.ofSeconds(seconds))
    }
}
