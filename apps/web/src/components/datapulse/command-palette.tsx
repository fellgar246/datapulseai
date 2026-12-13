"use client";

import { Command } from "cmdk";

export interface PaletteCommand {
  id: string;
  group: "Actions" | "Recent" | "Pages" | "Incidents" | "Datasets";
  label: string;
  section?: string;
  shortcut?: string;
  onSelect: () => void;
}

export function CommandPalette({
  commands,
  placeholder = "Type a command or search...",
}: {
  commands: PaletteCommand[];
  placeholder?: string;
}) {
  const groups = Array.from(new Set(commands.map((c) => c.group)));

  return (
    <div className="overflow-hidden rounded-dialog border border-border bg-popover text-popover-foreground shadow-md">
      <Command label="Command palette">
        <div className="border-b border-border px-3 py-2">
          <Command.Input
            placeholder={placeholder}
            aria-label="Command palette search"
            className="w-full bg-transparent text-body text-foreground placeholder:text-muted-foreground focus:outline-none"
          />
        </div>
        <Command.List className="max-h-72 overflow-y-auto p-2">
          <Command.Empty className="py-6 text-center text-caption text-muted-foreground">
            No matching commands.
          </Command.Empty>
          {groups.map((group) => (
            <Command.Group
              key={group}
              heading={group}
              className="mb-2 text-caption text-muted-foreground"
            >
              {commands
                .filter((c) => c.group === group)
                .map((cmd) => (
                  <Command.Item
                    key={cmd.id}
                    value={`${cmd.label} ${cmd.section ?? ""}`}
                    onSelect={cmd.onSelect}
                    className="flex cursor-pointer items-center justify-between rounded-control px-2.5 py-2 text-body text-foreground aria-selected:bg-accent"
                  >
                    <div className="flex items-center gap-2">
                      <span>{cmd.label}</span>
                      {cmd.section && (
                        <span className="text-caption text-muted-foreground">{cmd.section}</span>
                      )}
                    </div>
                    {cmd.shortcut && (
                      <kbd className="rounded-control border border-border bg-muted px-1.5 py-0.5 font-mono text-caption text-muted-foreground">
                        {cmd.shortcut}
                      </kbd>
                    )}
                  </Command.Item>
                ))}
            </Command.Group>
          ))}
        </Command.List>
      </Command>
    </div>
  );
}
