/**
 * 스코프 보유 판단(`spec/modules/perm.md` 「스코프 문법」, 벡터 `spec/vectors/perm/scopes.json` 의 `has`).
 *
 * 화면은 이 판단으로 메뉴·버튼을 숨기기만 한다. 권한은 서버가 길마다 다시 검사한다.
 */

const PART = "[a-z_]+";
const SCOPE = new RegExp(`^${PART}\\.${PART}$`);
const PATTERN = new RegExp(`^(\\*|${PART}\\.\\*|${PART}\\.${PART})$`);

export function isScope(value: string): boolean {
  return SCOPE.test(value);
}

export function isScopePattern(value: string): boolean {
  return PATTERN.test(value);
}

/** `held`(서버가 준 실효 스코프·패턴) 중 하나가 `scope` 를 덮으면 참. */
export function hasScope(held: readonly string[], scope: string): boolean {
  if (!isScope(scope)) return false;
  const resource = scope.slice(0, scope.indexOf("."));
  return held.some((h) => {
    if (!isScopePattern(h)) return false;
    return h === "*" || h === scope || h === `${resource}.*`;
  });
}
