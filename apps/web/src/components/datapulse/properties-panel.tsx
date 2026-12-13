"use client";

import * as React from "react";
import { ChevronDown, ChevronRight } from "lucide-react";

import { Card, CardContent } from "@/components/ui/card";

export interface PropertySection {
  id: string;
  title: string;
  items: { label: string; value: React.ReactNode }[];
  defaultOpen?: boolean;
}

export function PropertiesPanel({ sections }: { sections: PropertySection[] }) {
  const [openIds, setOpenIds] = React.useState<Record<string, boolean>>(() =>
    Object.fromEntries(sections.map((s) => [s.id, s.defaultOpen ?? true]))
  );

  const toggle = (id: string) =>
    setOpenIds((prev) => ({ ...prev, [id]: !prev[id] }));

  return (
    <Card>
      <CardContent className="divide-y divide-border p-0">
        {sections.map((section) => {
          const isOpen = openIds[section.id] ?? true;
          return (
            <div key={section.id} className="p-4">
              <button
                type="button"
                onClick={() => toggle(section.id)}
                aria-expanded={isOpen}
                className="flex w-full items-center justify-between text-left"
              >
                <span className="label-caps">{section.title}</span>
                {isOpen ? (
                  <ChevronDown className="h-4 w-4 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
                ) : (
                  <ChevronRight className="h-4 w-4 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
                )}
              </button>
              {isOpen && (
                <dl className="mt-3 flex flex-col gap-2">
                  {section.items.map((item) => (
                    <div
                      key={item.label}
                      className="flex items-baseline justify-between gap-3 text-caption"
                    >
                      <dt className="text-muted-foreground">{item.label}</dt>
                      <dd className="text-right font-medium text-foreground">{item.value}</dd>
                    </div>
                  ))}
                </dl>
              )}
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}
