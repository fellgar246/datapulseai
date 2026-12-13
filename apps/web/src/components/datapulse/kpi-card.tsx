import Link from "next/link";
import { ArrowUpRight } from "lucide-react";

import { Card, CardContent } from "@/components/ui/card";
import { Sparkline, type SparklinePoint } from "@/components/datapulse/sparkline";

export interface KpiCardProps {
  label: string;
  value: string;
  delta?: string;
  href?: string;
  sparkline?: SparklinePoint[];
}

export function KpiCard({ label, value, delta, href, sparkline }: KpiCardProps) {
  const inner = (
    <Card className="transition-colors hover:bg-accent">
      <CardContent className="flex flex-col gap-2 p-4">
        <div className="flex items-center justify-between gap-2">
          <span className="label-caps">{label}</span>
          {href && (
            <ArrowUpRight className="h-4 w-4 text-muted-foreground" strokeWidth={1.5} aria-hidden="true" />
          )}
        </div>
        <div className="flex items-end justify-between gap-2">
          <div className="flex flex-col gap-1">
            <span className="font-mono text-kpi tabular-nums text-foreground">{value}</span>
            {delta && <span className="text-caption text-muted-foreground">{delta}</span>}
          </div>
          {sparkline && <Sparkline data={sparkline} label={`${label} trend`} />}
        </div>
      </CardContent>
    </Card>
  );

  return href ? (
    <Link href={href} className="block rounded-card">
      {inner}
    </Link>
  ) : (
    inner
  );
}
