// 키트 HTTP(`/kit/*`)·데모 API(`/api/*`)는 Django 로 넘긴다 — 브라우저는 같은 출처로 부르고 세션·CSRF 쿠키를 쓴다.
// 넘길 곳은 빌드 때 정해진다(`DJANGO_URL=… next build`).
const django = process.env.DJANGO_URL ?? "http://127.0.0.1:8000";

/** @type {import('next').NextConfig} */
const config = {
  reactStrictMode: true,
  // Django 길은 끝 `/` 가 있다. Next 가 지우고 되돌려 보내지 않게 한다.
  skipTrailingSlashRedirect: true,
  poweredByHeader: false,
  experimental: {
    // 넘긴 요청이 Django 에서 답을 못 받으면 Next 기본 30초(시험 한도와 같음) 대신 이 시간에 끊어
    // 502/500 과 「Failed to proxy …」 기록을 남긴다 — 멈춘 채 시험 한도에 걸리지 않게.
    proxyTimeout: Number(process.env.KIT_PROXY_TIMEOUT_MS ?? 10_000),
  },
  async rewrites() {
    return [
      // `:path*` 는 끝 `/` 를 떨어뜨린다 — 끝 `/` 가 있는 길을 먼저 맞춘다.
      { source: "/kit/:path*/", destination: `${django}/kit/:path*/` },
      { source: "/kit/:path*", destination: `${django}/kit/:path*` },
      { source: "/api/:path*", destination: `${django}/api/:path*` },
    ];
  },
};

export default config;
