"use client";

import useSWR from "swr";
import { fetcher, type SquadAlerts as Alerts } from "@/lib/api";

const TONE: Record<string, string> = {
  high: "border-kit bg-paper text-kit",
  medium: "border-amber bg-amber-soft text-amber",
  low: "border-slate/50 bg-mist text-slate",
};

/** FPL flag and price changes for this squad over the last two days. Silent when there are none. */
export function SquadAlerts({ entry }: { entry: string }) {
  const { data } = useSWR<Alerts>(entry === "sample" ? null : `/api/entries/${entry}/alerts`, fetcher, {
    revalidateOnFocus: false,
    shouldRetryOnError: false,
  });
  if (!data?.available || data.alerts.length === 0) return null;
  return (
    <section aria-labelledby="alerts-h" className="mt-6 rounded-[var(--radius-card)] border-2 border-amber/60 bg-amber-soft/40 p-4">
      <h2 id="alerts-h" className="font-semibold">
        Changes to your players in the last {data.hours ?? 48} hours
      </h2>
      <ul className="mt-2 space-y-1.5">
        {data.alerts.map((a, i) => (
          <li key={`${a.player.id}-${i}`} className="flex flex-wrap items-baseline gap-2 text-sm">
            <span className={`rounded-full border px-2 py-0.5 text-xs font-semibold uppercase ${TONE[a.severity] ?? TONE.low}`}>{a.severity}</span>
            <strong>{a.player.name ?? `#${a.player.id}`}</strong>
            <span className="text-slate">({a.role})</span>
            <span>{a.what}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}
