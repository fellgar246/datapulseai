"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  Activity,
  AlertTriangle,
  CheckSquare,
  Command as CommandIcon,
  Database,
  GitBranch,
  LogOut,
  PanelLeftClose,
  PanelLeftOpen,
  Play,
  Shield,
  TerminalSquare,
  User as UserIcon,
} from "lucide-react";

import { ThemeToggle } from "@/components/theme-provider";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { CommandPalette, type PaletteCommand } from "@/components/datapulse/command-palette";
import { cn } from "@/lib/utils";
import type { UserProfile } from "@/lib/api/schema.generated";

export interface NavCounts {
  openIncidents?: number;
  pendingApprovals?: number;
}

export interface ConsoleShellProps {
  children: React.ReactNode;
  user?: UserProfile | null;
  onLogout?: () => void;
  counts?: NavCounts;
  envLabel?: string;
}

const TIME_RANGES = [
  { id: "1h", label: "Last 1h", hours: 1 },
  { id: "6h", label: "Last 6h", hours: 6 },
  { id: "24h", label: "Last 24h", hours: 24 },
  { id: "7d", label: "Last 7d", hours: 168 },
] as const;

interface NavItem {
  label: string;
  href: string;
  icon: typeof Activity;
  badgeKey?: keyof NavCounts;
  shortcut: string;
}

const NAV_GROUPS: { title: string; items: NavItem[] }[] = [
  {
    title: "Monitor",
    items: [
      { label: "Overview", href: "/", icon: Activity, shortcut: "g o" },
      {
        label: "Incidents",
        href: "/incidents",
        icon: AlertTriangle,
        badgeKey: "openIncidents",
        shortcut: "g i",
      },
      {
        label: "Approvals",
        href: "/approvals",
        icon: CheckSquare,
        badgeKey: "pendingApprovals",
        shortcut: "g a",
      },
    ],
  },
  {
    title: "Explore",
    items: [
      { label: "Lineage", href: "/lineage", icon: GitBranch, shortcut: "g l" },
      { label: "SQL Assistant", href: "/sql", icon: TerminalSquare, shortcut: "g s" },
    ],
  },
  {
    title: "Configure",
    items: [
      { label: "Rules", href: "/rules", icon: Shield, shortcut: "g r" },
      { label: "Simulator", href: "/simulator", icon: Play, shortcut: "g m" },
    ],
  },
];

function buildBreadcrumbs(pathname: string): { label: string; href: string }[] {
  const segments = pathname.split("/").filter(Boolean);
  if (segments.length === 0) {
    return [{ label: "Overview", href: "/" }];
  }
  return segments.map((seg, idx) => ({
    label: seg.charAt(0).toUpperCase() + seg.slice(1),
    href: "/" + segments.slice(0, idx + 1).join("/"),
  }));
}

export function ConsoleShell({
  children,
  user = null,
  onLogout,
  counts = {},
  envLabel = process.env.NEXT_PUBLIC_ENV_LABEL ?? "SIMULATION",
}: ConsoleShellProps) {
  const pathname = usePathname() || "/";
  const router = useRouter();
  const searchParams = useSearchParams();

  const [collapsed, setCollapsed] = React.useState(false);
  const [paletteOpen, setPaletteOpen] = React.useState(false);
  const [shortcutsOpen, setShortcutsOpen] = React.useState(false);
  const pendingChordRef = React.useRef<string | null>(null);

  const activeRange = searchParams?.get("range") || "24h";
  const breadcrumbs = buildBreadcrumbs(pathname);

  const handleRangeChange = (nextRange: string) => {
    const spec = TIME_RANGES.find((r) => r.id === nextRange) ?? TIME_RANGES[2];
    const now = new Date();
    const from = new Date(now.getTime() - spec.hours * 3600 * 1000);
    const params = new URLSearchParams(searchParams?.toString() ?? "");
    params.set("range", spec.id);
    params.set("from", from.toISOString());
    params.set("to", now.toISOString());
    router.replace(`${pathname}?${params.toString()}`);
  };

  React.useEffect(() => {
    const chordRoutes: Record<string, string> = {
      o: "/",
      i: "/incidents",
      a: "/approvals",
      l: "/lineage",
      s: "/sql",
      r: "/rules",
      m: "/simulator",
    };

    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPaletteOpen((v) => !v);
        setShortcutsOpen(false);
        return;
      }
      if (event.key === "Escape") {
        setPaletteOpen(false);
        setShortcutsOpen(false);
        pendingChordRef.current = null;
        return;
      }
      const inInput =
        event.target instanceof HTMLInputElement ||
        event.target instanceof HTMLTextAreaElement ||
        event.target instanceof HTMLSelectElement;
      if (inInput) return;

      if (event.key === "?") {
        event.preventDefault();
        setShortcutsOpen((v) => !v);
        return;
      }
      if (event.key === "[") {
        setCollapsed((v) => !v);
        return;
      }
      if (pendingChordRef.current === "g") {
        const dest = chordRoutes[event.key.toLowerCase()];
        pendingChordRef.current = null;
        if (dest) {
          event.preventDefault();
          router.push(dest);
        }
        return;
      }
      if (event.key.toLowerCase() === "g") {
        pendingChordRef.current = "g";
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [router]);

  const paletteCommands: PaletteCommand[] = React.useMemo(
    () =>
      NAV_GROUPS.flatMap((group) =>
        group.items.map((item) => ({
          id: `nav-${item.href}`,
          group: "Pages" as const,
          label: item.label,
          section: group.title,
          shortcut: item.shortcut,
          onSelect: () => {
            setPaletteOpen(false);
            router.push(item.href);
          },
        }))
      ),
    [router]
  );

  return (
    <div className="flex min-h-screen bg-background text-foreground">
      {/* Sidebar (240 px -> 56 px collapsible, UI-LAY-01) */}
      <aside
        aria-label="Primary navigation"
        className={cn(
          "hidden shrink-0 flex-col border-r border-border bg-card transition-all lg:flex",
          collapsed ? "w-14" : "w-60"
        )}
      >
        <div className="flex h-12 items-center justify-between border-b border-border px-3">
          {!collapsed && (
            <Link href="/" className="flex items-center gap-2 font-semibold text-foreground">
              <Database className="h-4 w-4 text-primary" strokeWidth={1.5} aria-hidden="true" />
              <span>DataPulse</span>
            </Link>
          )}
          <Button
            type="button"
            variant="ghost"
            size="icon"
            onClick={() => setCollapsed((v) => !v)}
            aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          >
            {collapsed ? (
              <PanelLeftOpen className="h-4 w-4" strokeWidth={1.5} aria-hidden="true" />
            ) : (
              <PanelLeftClose className="h-4 w-4" strokeWidth={1.5} aria-hidden="true" />
            )}
          </Button>
        </div>

        <nav className="flex flex-1 flex-col gap-4 overflow-y-auto p-2">
          {NAV_GROUPS.map((group) => (
            <div key={group.title} className="flex flex-col gap-1">
              {!collapsed && <div className="label-caps px-2 py-1">{group.title}</div>}
              {group.items.map((item) => {
                const Icon = item.icon;
                const active =
                  item.href === "/" ? pathname === "/" : pathname.startsWith(item.href);
                const count = item.badgeKey ? counts[item.badgeKey] : undefined;
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    title={collapsed ? item.label : undefined}
                    aria-current={active ? "page" : undefined}
                    className={cn(
                      "flex items-center justify-between gap-2 rounded-control px-2.5 py-1.5 text-body-strong transition-colors",
                      active
                        ? "bg-accent text-primary"
                        : "text-muted-foreground hover:bg-accent hover:text-foreground"
                    )}
                  >
                    <span className="flex items-center gap-2 truncate">
                      <Icon className="h-4 w-4 shrink-0" strokeWidth={1.5} aria-hidden="true" />
                      {!collapsed && <span className="truncate">{item.label}</span>}
                    </span>
                    {!collapsed && count !== undefined && count > 0 && (
                      <Badge variant="warning">
                        <span className="font-mono tabular-nums">{count}</span>
                      </Badge>
                    )}
                  </Link>
                );
              })}
            </div>
          ))}
        </nav>

        <div className="border-t border-border p-3">
          {user ? (
            <div className="flex items-center justify-between gap-2">
              {!collapsed && (
                <div className="min-w-0 flex-1">
                  <div className="truncate text-caption font-medium text-foreground">
                    {user.display_name}
                  </div>
                  <div className="truncate font-mono text-caption text-muted-foreground">
                    {user.role}
                  </div>
                </div>
              )}
              {onLogout && (
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  onClick={onLogout}
                  aria-label="Sign out"
                >
                  <LogOut className="h-4 w-4" strokeWidth={1.5} aria-hidden="true" />
                </Button>
              )}
            </div>
          ) : (
            !collapsed && (
              <Link
                href="/login"
                className="flex items-center gap-2 text-caption font-medium text-primary hover:underline"
              >
                <UserIcon className="h-4 w-4" strokeWidth={1.5} aria-hidden="true" />
                <span>Sign in</span>
              </Link>
            )
          )}
        </div>
      </aside>

      {/* Main area */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* 48 px Top bar (UI-LAY-03, UI-LAY-04, UI-LAY-06) */}
        <header className="flex h-12 items-center justify-between gap-3 border-b border-border bg-card px-4">
          <nav aria-label="Breadcrumb" className="flex items-center gap-1.5 text-body-strong">
            {breadcrumbs.map((crumb, idx) => (
              <React.Fragment key={crumb.href}>
                {idx > 0 && <span className="text-muted-foreground">/</span>}
                <Link
                  href={crumb.href}
                  className={
                    idx === breadcrumbs.length - 1
                      ? "text-foreground"
                      : "text-muted-foreground hover:text-foreground"
                  }
                >
                  {crumb.label}
                </Link>
              </React.Fragment>
            ))}
          </nav>

          <div className="flex items-center gap-2">
            <Badge variant="warning">
              <span className="font-mono">{envLabel}</span>
            </Badge>

            <label htmlFor="global-time-range" className="sr-only">
              Global time range
            </label>
            <select
              id="global-time-range"
              value={activeRange}
              onChange={(e) => handleRangeChange(e.target.value)}
              className="h-8 rounded-control border border-input bg-background px-2 text-caption text-foreground"
            >
              {TIME_RANGES.map((range) => (
                <option key={range.id} value={range.id}>
                  {range.label}
                </option>
              ))}
            </select>

            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setPaletteOpen(true)}
              aria-label="Open command palette"
            >
              <CommandIcon className="h-3.5 w-3.5" strokeWidth={1.5} aria-hidden="true" />
              <span className="font-mono text-caption">K</span>
            </Button>

            <ThemeToggle />

            {user ? (
              <div className="flex items-center gap-1.5 rounded-control border border-border bg-secondary px-2 py-1 text-caption">
                <UserIcon className="h-3.5 w-3.5 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
                <span className="hidden sm:inline">{user.email}</span>
                <Badge variant="neutral">
                  <span className="font-mono">{user.role}</span>
                </Badge>
              </div>
            ) : (
              <Link
                href="/login"
                className="inline-flex h-8 items-center rounded-control border border-border bg-background px-3 text-caption font-medium text-foreground hover:bg-accent"
              >
                Sign in
              </Link>
            )}
          </div>
        </header>

        <main className="flex-1 p-6">{children}</main>
      </div>

      {/* Command Palette modal */}
      {paletteOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Command palette"
          className="fixed inset-0 z-50 flex items-start justify-center bg-background/80 p-6 pt-24"
          onClick={() => setPaletteOpen(false)}
        >
          <div className="w-full max-w-lg" onClick={(e) => e.stopPropagation()}>
            <CommandPalette commands={paletteCommands} />
          </div>
        </div>
      )}

      {/* Keyboard shortcuts modal (?) — UI-KEY-03: no approve/reject/activate shortcuts */}
      {shortcutsOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Keyboard shortcuts"
          className="fixed inset-0 z-50 flex items-center justify-center bg-background/80 p-6"
          onClick={() => setShortcutsOpen(false)}
        >
          <div
            className="w-full max-w-md rounded-dialog border border-border bg-popover p-6 shadow-lg"
            onClick={(e) => e.stopPropagation()}
          >
            <h2 className="text-title text-foreground">Keyboard shortcuts</h2>
            <dl className="mt-4 flex flex-col gap-2 text-caption">
              {[
                ["⌘K / Ctrl K", "Command palette"],
                ["?", "Show keyboard shortcuts"],
                ["g o / g i / g a", "Overview / Incidents / Approvals"],
                ["g l / g s", "Lineage / SQL Assistant"],
                ["j / k / Enter", "Navigate and open incident rows"],
                ["[", "Collapse or expand sidebar"],
              ].map(([keys, desc]) => (
                <div key={keys} className="flex items-center justify-between gap-4">
                  <dt className="text-muted-foreground">{desc}</dt>
                  <dd className="rounded-control border border-border bg-muted px-2 py-0.5 font-mono text-foreground">
                    {keys}
                  </dd>
                </div>
              ))}
            </dl>
          </div>
        </div>
      )}
    </div>
  );
}
