// dist/styles.css = Tailwind(키트 컴포넌트가 쓰는 클래스) + 타입 다섯의 변수 블록.
import { execFileSync } from "node:child_process";
import { appendFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const out = join(root, "dist", "styles.css");
execFileSync(
  process.execPath,
  [
    join(root, "node_modules", "tailwindcss", "lib", "cli.js"),
    "-i",
    "src/styles.css",
    "-o",
    out,
    "--minify",
  ],
  { cwd: root, stdio: ["ignore", "ignore", "inherit"] },
);
const { THEMES, themeCss } = await import(join(root, "dist", "themes", "tokens.js"));
appendFileSync(out, Object.values(THEMES).map(themeCss).join(""));
