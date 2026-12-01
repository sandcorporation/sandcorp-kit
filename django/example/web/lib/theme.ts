import { isThemeName, type ThemeName } from "@sandcorp-kit/ui";

/** 데모 타입은 환경 변수 `KIT_THEME`. */
export function demoTheme(): ThemeName {
  const value = process.env.KIT_THEME;
  return isThemeName(value) ? value : "t1-classic";
}
