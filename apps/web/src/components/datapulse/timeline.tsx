import { Bot, Cpu, User } from "lucide-react";

export interface TimelineEntry {
  id: string;
  day: string;
  time: string;
  actorType: "system" | "agent" | "human";
  actor: string;
  summary: string;
  gapLabel?: string;
}

const ACTOR_ICON = {
  system: Cpu,
  agent: Bot,
  human: User,
};

export function Timeline({ entries }: { entries: TimelineEntry[] }) {
  const byDay = entries.reduce<Record<string, TimelineEntry[]>>((acc, item) => {
    (acc[item.day] ??= []).push(item);
    return acc;
  }, {});

  return (
    <div className="flex flex-col gap-4" aria-live="polite">
      {Object.entries(byDay).map(([day, items]) => (
        <section key={day} aria-label={`Events on ${day}`} className="flex flex-col gap-2">
          <div className="label-caps border-b border-border pb-1">{day}</div>
          <ol className="flex flex-col gap-2">
            {items.map((item) => {
              const Icon = ACTOR_ICON[item.actorType];
              return (
                <li key={item.id} className="flex flex-col gap-1">
                  {item.gapLabel && (
                    <div className="py-1 pl-16 text-caption text-muted-foreground">
                      {item.gapLabel}
                    </div>
                  )}
                  <div className="flex items-start gap-3">
                    <span className="w-12 shrink-0 font-mono text-caption tabular-nums text-muted-foreground">
                      {item.time}
                    </span>
                    <Icon
                      className="mt-0.5 h-4 w-4 shrink-0 text-muted-foreground"
                      strokeWidth={1.5}
                      aria-hidden="true"
                    />
                    <div className="flex-1 text-body text-foreground">
                      <span className="font-medium">{item.actor}</span>{" "}
                      <span className="text-muted-foreground">{item.summary}</span>
                    </div>
                  </div>
                </li>
              );
            })}
          </ol>
        </section>
      ))}
    </div>
  );
}
