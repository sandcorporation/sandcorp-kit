# @sandcorp-kit/ui

규약: [`spec/modules/ui.md`](../spec/modules/ui.md).

```sh
npm ci
npm run lint && npm run typecheck && npm test
npm run build            # dist/ (ESM + d.ts + styles.css)
npm run storybook        # http://localhost:6006
```

```tsx
import "@sandcorp-kit/ui/styles.css";
import { AppShell } from "@sandcorp-kit/ui";

<AppShell theme="t1-classic" brand="한빛수학학원" menu={MENU} scopes={me.scopes} currentPath={pathname}>
  …
</AppShell>
```
