// 키트 클라이언트 하나(spec/modules/ui.md 「API 묶음」). 세션·CSRF·X-Tenant 는 클라이언트가 싣는다.
import { createKitClient, type Me } from "@sandcorp-kit/ui";
import { createContext, useContext } from "react";

export const TENANT = process.env.NEXT_PUBLIC_KIT_TENANT ?? "hanbit";

export const kit = createKitClient("", { kind: "session", tenant: TENANT });

export const MeContext = createContext<Me>({ tenant: null, scopes: [] });
export const useMe = () => useContext(MeContext);
