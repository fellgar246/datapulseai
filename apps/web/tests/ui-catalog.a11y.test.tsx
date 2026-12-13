import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { render } from "@testing-library/react";
import axe from "axe-core";
import { describe, expect, it, vi } from "vitest";

import { UiCatalog } from "@/components/datapulse/ui-catalog";
// @ts-expect-error ESM script without .d.ts
import { lintFiles } from "../scripts/lint-tokens.mjs";

vi.mock("next-themes", () => ({
  ThemeProvider: ({ children }: { children: React.ReactNode }) => children,
  useTheme: () => ({ theme: "light", setTheme: vi.fn() }),
}));

describe("/ui visual catalog accessibility (axe-core)", () => {
  it.each(["light", "dark"] as const)(
    "reports zero serious or critical axe violations in %s mode",
    async (theme) => {
      document.documentElement.className = theme === "dark" ? "dark" : "";
      const { container } = render(<UiCatalog />);
      const results = await axe.run(container, {
        rules: {
          // jsdom does not compute CSS custom property colors for color-contrast checks;
          // structural, ARIA, label, landmark, and keyboard semantics are checked in full.
          "color-contrast": { enabled: false },
        },
      });
      const blocking = results.violations.filter(
        (v) => v.impact === "serious" || v.impact === "critical"
      );
      expect(blocking).toEqual([]);
    }
  );
});

describe("UI-IMP-01 token linter", () => {
  it("passes with zero violations across apps/web", () => {
    const violations = lintFiles(process.cwd());
    expect(violations).toEqual([]);
  });

  it("fails when a component uses literal hex colors, arbitrary sizes, or raw palette colors", () => {
    const dir = mkdtempSync(join(tmpdir(), "dp-token-lint-"));
    try {
      mkdirSync(join(dir, "src", "components"), { recursive: true });
      writeFileSync(
        join(dir, "src", "components", "bad.tsx"),
        `export function Bad() { return <div className="bg-[#ff0000] text-[13px] rounded-[7px] text-red-500" />; }\n`
      );
      const violations = lintFiles(dir);
      expect(violations.length).toBeGreaterThanOrEqual(3);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});
