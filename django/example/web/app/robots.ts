import type { MetadataRoute } from "next";

export const dynamic = "force-dynamic";

// 공개 데모(`DEMO_PUBLIC=1`)는 색인 전부 차단.
export default function robots(): MetadataRoute.Robots {
  return process.env.DEMO_PUBLIC === "1"
    ? { rules: { userAgent: "*", disallow: "/" } }
    : { rules: { userAgent: "*", allow: "/" } };
}
