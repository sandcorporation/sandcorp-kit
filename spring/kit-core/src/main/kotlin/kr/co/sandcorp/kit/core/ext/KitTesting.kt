package kr.co.sandcorp.kit.core.ext

/**
 * 시험 도구(M0.1 「Registry」 시험) — `sandcorp.kit.testing` 일 때만 열린다.
 *
 * - [isolated]: 블록 동안만 등록부를 바꿀 수 있게 하고, 끝나면 사진 찍어 둔 상태로 되돌린다.
 * - [unsealed]: 봉인 뒤에도 시험이 자기 Slot·Registry 를 만들 수 있게 잠깐 연다.
 */
object KitTesting {
    fun <T> isolated(block: () -> T): T = KitRegistry.isolated { KitSlot.isolated(block) }

    fun <T> unsealed(block: () -> T): T = KitRuntime.unsealed(block)
}
