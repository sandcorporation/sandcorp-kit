// 세션·CSRF(spec/modules/auth.md 「세션」): 쓰기 요청은 `csrftoken` 쿠키 값을 `X-CSRFToken` 로 보낸다.

export const TENANT = process.env.NEXT_PUBLIC_KIT_TENANT ?? "hanbit";

export class HttpError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
  ) {
    super(code);
  }
}

function csrfToken(): string {
  const match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
  return match?.[1] ? decodeURIComponent(match[1]) : "";
}

async function ensureCsrf(): Promise<string> {
  if (!csrfToken()) await fetch("/kit/auth/csrf/", { credentials: "same-origin" });
  return csrfToken();
}

export async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { "X-Tenant": TENANT, Accept: "application/json" };
  if (method !== "GET") headers["X-CSRFToken"] = await ensureCsrf();
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, {
    method,
    headers,
    credentials: "same-origin",
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  if (response.status === 204) return undefined as T;
  const data: unknown = await response.json().catch(() => ({}));
  if (!response.ok) {
    const code =
      typeof data === "object" && data !== null && "error" in data && typeof data.error === "string"
        ? data.error
        : "http_error";
    throw new HttpError(response.status, code);
  }
  return data as T;
}

export interface Me {
  tenant: string | null;
  scopes: string[];
}

export const fetchMe = () => call<Me>("GET", "/kit/perm/me/");
export const login = (username: string, password: string) =>
  call<{ status: "ok" | "totp_required" }>("POST", "/kit/auth/login/", { username, password });
export const logout = () => call<undefined>("POST", "/kit/auth/logout/");
