#!/usr/bin/env node
/**
 * UI-IMP-01 token linter:
 * Fails if any component or page uses literal colors, arbitrary Tailwind sizes,
 * arbitrary radii, or raw Tailwind palette utilities instead of design tokens.
 */

import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";

const ROOTS = ["src/components", "src/app"];

const FORBIDDEN_PATTERNS = [
  {
    name: "literal-hex-color",
    regex: /#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\b/g,
    message: "Use CSS variables / semantic Tailwind tokens instead of literal hex colors (UI-IMP-01).",
  },
  {
    name: "literal-rgb-hsl",
    regex: /\b(?:rgb|rgba|hsl|hsla)\s*\(\s*\d/g,
    message: "Use semantic color tokens instead of literal rgb()/hsl() colors (UI-IMP-01).",
  },
  {
    name: "arbitrary-tailwind-value",
    regex:
      /\b(?:text|bg|border|rounded|p|px|py|pt|pb|pl|pr|m|mx|my|mt|mb|ml|mr|gap|w|h|min-w|max-w|min-h|max-h)-\[[^\]]+\]/g,
    message: "Use configured scale/token classes instead of arbitrary Tailwind values (UI-IMP-01).",
  },
  {
    name: "raw-palette-color",
    regex:
      /\b(?:bg|text|border|ring|fill|stroke)-(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3}\b/g,
    message: "Use semantic tokens (background, muted, primary, status-*) instead of raw palette classes (UI-IMP-01).",
  },
];

function walk(dir, results = []) {
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    const stat = statSync(full);
    if (stat.isDirectory()) {
      walk(full, results);
    } else if (/\.(?:ts|tsx)$/.test(entry)) {
      results.push(full);
    }
  }
  return results;
}

export function lintFiles(baseDir = process.cwd(), roots = ROOTS) {
  const violations = [];
  for (const root of roots) {
    const absRoot = join(baseDir, root);
    let files = [];
    try {
      files = walk(absRoot);
    } catch {
      continue;
    }
    for (const file of files) {
      const content = readFileSync(file, "utf8");
      const lines = content.split("\n");
      lines.forEach((line, idx) => {
        for (const rule of FORBIDDEN_PATTERNS) {
          rule.regex.lastIndex = 0;
          let match;
          while ((match = rule.regex.exec(line)) !== null) {
            violations.push({
              file: relative(baseDir, file),
              line: idx + 1,
              rule: rule.name,
              match: match[0],
              message: rule.message,
            });
          }
        }
      });
    }
  }
  return violations;
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const violations = lintFiles();
  if (violations.length > 0) {
    console.error(`UI-IMP-01 token lint failed with ${violations.length} violation(s):`);
    for (const v of violations) {
      console.error(`  ${v.file}:${v.line} [${v.rule}] "${v.match}" — ${v.message}`);
    }
    process.exit(1);
  }
  console.log("UI-IMP-01 token lint passed: 0 violations.");
}
