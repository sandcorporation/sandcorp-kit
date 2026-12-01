"use client";

import type { ThemeName } from "@sandcorp-kit/ui";
import { createContext, type ReactNode, useContext } from "react";

const ThemeContext = createContext<ThemeName>("t1-classic");

export function ThemeProvider({ theme, children }: { theme: ThemeName; children: ReactNode }) {
  return <ThemeContext.Provider value={theme}>{children}</ThemeContext.Provider>;
}

export const useTheme = () => useContext(ThemeContext);
