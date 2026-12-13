"use client";

import { Search, X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

export interface FilterChip {
  key: string;
  label: string;
  value: string;
}

export interface FilterBarProps {
  query: string;
  onQueryChange: (value: string) => void;
  chips: FilterChip[];
  onRemoveChip: (key: string) => void;
  onClearAll?: () => void;
  placeholder?: string;
}

export function FilterBar({
  query,
  onQueryChange,
  chips,
  onRemoveChip,
  onClearAll,
  placeholder = "Filter incidents or datasets...",
}: FilterBarProps) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <div className="relative min-w-60 flex-1">
        <Search
          className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-muted-foreground"
          strokeWidth={1.5}
          aria-hidden="true"
        />
        <Input
          value={query}
          onChange={(e) => onQueryChange(e.target.value)}
          placeholder={placeholder}
          aria-label={placeholder}
          className="pl-9"
        />
      </div>
      {chips.map((chip) => (
        <span
          key={chip.key}
          className="inline-flex items-center gap-1.5 rounded-control border border-border bg-secondary px-2 py-1 text-caption text-foreground"
        >
          <span className="text-muted-foreground">{chip.label}:</span>
          <span className="font-medium">{chip.value}</span>
          <button
            type="button"
            onClick={() => onRemoveChip(chip.key)}
            aria-label={`Remove ${chip.label} filter`}
            className="rounded-control text-muted-foreground hover:text-foreground"
          >
            <X className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
          </button>
        </span>
      ))}
      {chips.length > 0 && onClearAll && (
        <Button type="button" variant="ghost" size="sm" onClick={onClearAll}>
          Clear filters
        </Button>
      )}
    </div>
  );
}
