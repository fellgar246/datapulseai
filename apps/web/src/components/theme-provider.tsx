"use client";

import * as React from "react";
import { ThemeProvider as NextThemesProvider, useTheme } from "next-themes";
import { Monitor, Moon, Sun } from "lucide-react";

import { Button } from "@/components/ui/button";

export function ThemeProvider({ children }: { children: React.ReactNode }) {
  return (
    <NextThemesProvider
      attribute="class"
      defaultTheme="system"
      enableSystem
      disableTransitionOnChange
    >
      {children}
    </NextThemesProvider>
  );
}

export function ThemeToggle() {
  const { theme, setTheme } = useTheme();
  const [mounted, setMounted] = React.useState(false);

  React.useEffect(() => {
    setMounted(true);
  }, []);

  const current = mounted ? theme ?? "system" : "system";
  const next = current === "light" ? "dark" : current === "dark" ? "system" : "light";

  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      onClick={() => setTheme(next)}
      aria-label={`Switch theme (current: ${current})`}
    >
      {current === "dark" ? (
        <Moon className="h-4 w-4" strokeWidth={1.5} aria-hidden="true" />
      ) : current === "light" ? (
        <Sun className="h-4 w-4" strokeWidth={1.5} aria-hidden="true" />
      ) : (
        <Monitor className="h-4 w-4" strokeWidth={1.5} aria-hidden="true" />
      )}
      <span className="capitalize">{current}</span>
    </Button>
  );
}
