"use client";

import * as React from "react";
import { Check, Copy } from "lucide-react";

import { Button } from "@/components/ui/button";

export function CodeBlock({
  code,
  language = "sql",
}: {
  code: string;
  language?: "sql" | "json" | "yaml";
}) {
  const [copied, setCopied] = React.useState(false);

  const handleCopy = async () => {
    if (navigator.clipboard) {
      await navigator.clipboard.writeText(code);
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  return (
    <div className="overflow-hidden rounded-card border border-border bg-card">
      <div className="flex items-center justify-between border-b border-border bg-muted px-3 py-1.5">
        <span className="label-caps">{language}</span>
        <Button type="button" variant="ghost" size="sm" onClick={handleCopy}>
          {copied ? (
            <Check className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
          ) : (
            <Copy className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
          )}
          <span>{copied ? "Copied" : "Copy"}</span>
        </Button>
      </div>
      <pre className="overflow-x-auto p-3 font-mono text-caption text-foreground">
        <code>{code}</code>
      </pre>
    </div>
  );
}
