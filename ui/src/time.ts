/** 키트의 시각 표시 하나 — 이력 머리·이력 값·실행 기록·목록 칸이 모두 이 꼴을 쓴다. */

function parts(at: string, timeZone: string): ((type: string) => string) | null {
  const date = new Date(at);
  if (Number.isNaN(date.getTime())) return null;
  const found = new Intl.DateTimeFormat("en-CA", {
    timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  return (type) => found.find((x) => x.type === type)?.value ?? "";
}

/** ISO 시각 → 지정 시간대(기본 Asia/Seoul)의 `YYYY-MM-DD HH:mm`. 로캘과 무관. 못 읽으면 그대로. */
export function formatAt(at: string, timeZone = "Asia/Seoul"): string {
  const p = parts(at, timeZone);
  return p ? `${p("year")}-${p("month")}-${p("day")} ${p("hour")}:${p("minute")}` : at;
}
