/**
 * 바깥에서 온 이동 대상(쿼리 `next`·서버가 준 링크)을 같은 출처의 길로만 바꾼다.
 *
 * 브라우저처럼 `new URL(raw, origin)` 으로 풀어 origin 을 대조한다 — 문자열 접두사 검사는
 * `/\evil.com`(`\` → `/`)·`/<탭>/evil.com`(탭·개행 지움)을 놓친다. 같은 출처가 아니거나
 * `/` 로 시작하지 않으면(`https://…`·`javascript:`·빈 값) `fallback`.
 */
export function sameOriginPath(
  raw: string | null | undefined,
  fallback = "/",
  origin: string = globalThis.location?.origin ?? "http://localhost",
): string {
  if (!raw?.startsWith("/")) return fallback;
  let url: URL;
  try {
    url = new URL(raw, origin);
  } catch {
    return fallback;
  }
  if (url.origin !== new URL(origin).origin) return fallback;
  return `${url.pathname}${url.search}${url.hash}`;
}
