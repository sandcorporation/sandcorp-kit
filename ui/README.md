# @sandcorp-kit/ui

규약: [`spec/modules/ui.md`](../spec/modules/ui.md).

```sh
corepack enable          # packageManager 에 적힌 pnpm 판(없으면 brew·npm 등으로 같은 판)
pnpm install --frozen-lockfile
pnpm lint && pnpm typecheck && pnpm test
pnpm build               # dist/ (ESM + d.ts + styles.css)
pnpm storybook           # http://localhost:6006
```

```tsx
import "@sandcorp-kit/ui/styles.css";
import { AppShell } from "@sandcorp-kit/ui";

<AppShell theme="t1-classic" brand="한빛수학학원" menu={MENU} scopes={me.scopes} currentPath={pathname}>
  …
</AppShell>
```
