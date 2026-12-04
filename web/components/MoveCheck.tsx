"use client";

import { useState } from "react";
import { api, type Gain, type MoveCheck as Result } from "@/lib/api";
import { Button, ErrorState, Loading } from "@/components/ui";

function signed(x: number): string {
  return `${x >= 0 ? "+" : ""}${x.toFixed(1)}`;
}

function GainRow({ label, g }: { label: string; g: Gain }) {
  return (
    <div className="bg-paper p-3">
      <dt className="text-sm text-slate">{label}</dt>
      <dd className="display text-2xl font-bold">{signed(g.mean)} pts</dd>
      <dd className="text-xs text-slate">
        {signed(g.p10)} to {signed(g.p90)} in 8 of 10 outcomes · ahead in {Math.round(g.win * 100)}%
      </dd>
    </div>
  );
}

const pairs = (ms: Result["moves"]) => ms.map((m) => `${m.out.name} → ${m.in.name}`).join(", ");

/** "Check my move": the visitor types transfers and sees them priced against rolling and the plan. */
export function MoveCheck({ entry }: { entry: string }) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [res, setRes] = useState<Result | null>(null);

  async function run(e: React.FormEvent) {
    e.preventDefault();
    if (!text.trim()) return;
    setBusy(true);
    setErr(null);
    setRes(null);
    try {
      setRes(await api<Result>(`/api/entries/${entry}/check`, { method: "POST", body: JSON.stringify({ moves: text }) }));
    } catch (x) {
      setErr(x);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="rounded-[var(--radius-card)] border border-line bg-paper p-4">
      <form onSubmit={run} className="flex flex-wrap items-end gap-3">
        <label className="flex min-w-[16rem] flex-1 flex-col text-sm font-semibold">
          Transfers you have in mind
          <input
            className="mt-1 min-h-11 rounded-lg border border-line bg-paper px-3 font-normal"
            placeholder="Palmer > Wirtz, Konsa > Hill"
            value={text}
            maxLength={200}
            onChange={(e) => setText(e.target.value)}
          />
        </label>
        <Button type="submit" disabled={busy || !text.trim()}>
          {busy ? "Checking…" : "Check my move"}
        </Button>
      </form>
      <p className="mt-2 text-xs text-slate">
        Priced against rolling your transfer and against the plan&apos;s own move, in the same simulated outcomes. Nothing is
        changed at FPL.
      </p>
      <div aria-live="polite">
        {busy && <Loading label="Planning the rest of the horizon around your move…" />}
        {err != null && (
          <div className="mt-3">
            <ErrorState error={err} title="Can't check that move" />
          </div>
        )}
        {res && (
          <div className="mt-4">
            <p className="font-semibold">{pairs(res.moves)}</p>
            <p className="mt-1">{res.verdict}</p>
            <dl className="num mt-3 grid gap-px overflow-hidden rounded-lg border border-line bg-line sm:grid-cols-2">
              <GainRow label="Against rolling" g={res.vs_roll} />
              <GainRow label={res.plan_moves.length ? `Against the plan (${pairs(res.plan_moves)})` : "Against the plan (roll)"} g={res.vs_plan} />
            </dl>
            {res.notes.length > 0 && (
              <ul className="mt-2 list-disc pl-5 text-sm text-slate">
                {res.notes.map((n) => (
                  <li key={n}>{n}</li>
                ))}
              </ul>
            )}
            <p className="mt-2 text-xs text-slate">
              {res.worlds} simulated outcomes over GW{res.gameweeks[0]}–{res.gameweeks[res.gameweeks.length - 1]}, assuming{" "}
              {res.free_transfers} free transfer(s). No chip is played in this comparison.
            </p>
          </div>
        )}
      </div>
    </div>
  );
}
