import { useMemo } from "react";

/**
 * 늦게 온 옛 응답 거르기. `begin()` 은 요청마다 부르고, 돌려받은 `current()` 가 거짓이면
 * 그 뒤에 다른 요청이 시작된 것이니 응답을 버린다. `begin()` 만 불러 진행 중인 요청을
 * 무효로 할 수도 있다(사용자가 조건을 바꿈).
 */
export function latestGate(): () => () => boolean {
  let seq = 0;
  return () => {
    const mine = ++seq;
    return () => mine === seq;
  };
}

/** 화면 하나에 묶인 `latestGate`. 목록·상세·필터처럼 비동기로 불러오는 화면이 쓴다. */
export function useLatestGate(): () => () => boolean {
  return useMemo(latestGate, []);
}
