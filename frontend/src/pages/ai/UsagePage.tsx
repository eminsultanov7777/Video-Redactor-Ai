import { useState } from "react";
import { Link } from "react-router";
import { useAiModels, useAiProviders, useAiUsage, useAiUsageSummary } from "../../api/aiQueries";
import type { AiUsageGroup, AiUsageOutcome } from "../../api/client";
import { formatTime } from "../JobsTable";
import { errorCategoryLabel, formatCost, formatNanoUnits, formatTokens, UNKNOWN } from "./format";

const OUTCOMES: AiUsageOutcome[] = ["started", "succeeded", "failed", "cancelled", "timeout", "unknown"];
const PAGE_SIZE = 25;

/** A local calendar date (yyyy-mm-dd) as the UTC instant of its local midnight. */
const localMidnight = (date: string) => (date ? new Date(`${date}T00:00:00`).toISOString() : undefined);

function SummaryGroup({ group }: { group: AiUsageGroup }) {
  return (
    <tr>
      <td>{group.provider_id}</td>
      <td>{group.model_id ?? <span className="muted">none (connection tests)</span>}</td>
      <td>{group.attempts}</td>
      <td>{group.succeeded}</td>
      <td>
        {formatTokens(group.input_tokens)} / {formatTokens(group.output_tokens)}
        {group.attempts_with_unknown_usage > 0 && (
          <div className="muted">{group.attempts_with_unknown_usage} with unknown usage</div>
        )}
      </td>
      <td>
        {group.costs.length === 0 ? (
          <span>{UNKNOWN}</span>
        ) : (
          <ul className="plain">
            {group.costs.map((cost) => (
              <li key={cost.currency}>
                {formatNanoUnits(cost.cost_nano_units)} {cost.currency}{" "}
                <span className="muted">({cost.attempts} attempts)</span>
              </li>
            ))}
          </ul>
        )}
        {group.attempts_with_unknown_cost > 0 && (
          <div className="muted">{group.attempts_with_unknown_cost} with unknown cost</div>
        )}
      </td>
    </tr>
  );
}

function Summary() {
  const [from, setFrom] = useState("");
  const [before, setBefore] = useState("");
  const summary = useAiUsageSummary({ since: localMidnight(from), until: localMidnight(before) });
  const currencyTotals = new Map<string, bigint>();
  for (const group of summary.data?.groups ?? []) {
    for (const cost of group.costs) {
      currencyTotals.set(cost.currency, (currencyTotals.get(cost.currency) ?? 0n) + BigInt(cost.cost_nano_units));
    }
  }
  const unknownCost = (summary.data?.groups ?? []).reduce((sum, group) => sum + group.attempts_with_unknown_cost, 0);

  return (
    <section className="panel ai-panel">
      <div className="panel-header"><div><span className="panel-kicker">Recorded provider attempts</span><h2>Summary</h2></div></div>
      <div className="actions filters">
        <label>
          From <input type="date" value={from} onChange={(event) => setFrom(event.target.value)} />
        </label>
        <label>
          Before <input type="date" value={before} onChange={(event) => setBefore(event.target.value)} />
        </label>
      </div>
      {summary.isError && <p className="error">The usage summary is unavailable: {summary.error.message}</p>}
      {summary.data && summary.data.groups.length === 0 && <p className="muted">No AI usage recorded yet.</p>}
      {summary.data && summary.data.groups.length > 0 && (
        <>
          <div className="cards" aria-label="Known cost by currency">
            {[...currencyTotals.entries()]
              .sort(([a], [b]) => a.localeCompare(b))
              .map(([currency, total]) => (
                <article className="card" key={currency}>
                  <div className="counter-value">{formatNanoUnits(total)}</div>
                  <div className="muted">{currency} · known cost</div>
                </article>
              ))}
            <article className="card">
              <div className="counter-value">{unknownCost}</div>
              <div className="muted">attempts with unknown cost</div>
            </article>
          </div>
          <p className="muted">
            Totals are kept per currency and never converted. Unknown token counts and costs are counted separately,
            never treated as zero.
          </p>
          <div className="table-scroll">
            <table className="facts usage-summary">
              <thead>
                <tr>
                  <th>Provider</th>
                  <th>Model</th>
                  <th>Attempts</th>
                  <th>Succeeded</th>
                  <th>Tokens in / out (known)</th>
                  <th>Known cost</th>
                </tr>
              </thead>
              <tbody>
                {summary.data.groups.map((group) => (
                  <SummaryGroup key={`${group.provider_id}/${group.model_id ?? ""}`} group={group} />
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

function Records() {
  const providers = useAiProviders();
  const models = useAiModels();
  const [provider, setProvider] = useState("");
  const [model, setModel] = useState("");
  const [outcome, setOutcome] = useState<AiUsageOutcome | "">("");
  const [purpose, setPurpose] = useState("");
  const [cursors, setCursors] = useState<string[]>([]);
  const cursor = cursors.at(-1);
  const usage = useAiUsage({
    provider: provider || undefined,
    model: model || undefined,
    outcome: outcome || undefined,
    purpose: purpose || undefined,
    limit: PAGE_SIZE,
    cursor,
  });
  const resetPaging = () => setCursors([]);

  return (
    <section className="panel ai-panel">
      <div className="panel-header"><div><span className="panel-kicker">Append-only ledger</span><h2>Records</h2></div></div>
      <div className="actions filters">
        <label>
          Provider{" "}
          <select value={provider} onChange={(event) => { setProvider(event.target.value); resetPaging(); }}>
            <option value="">All</option>
            {providers.data?.map((item) => (
              <option key={item.id} value={item.id}>
                {item.display_name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Model{" "}
          <select value={model} onChange={(event) => { setModel(event.target.value); resetPaging(); }}>
            <option value="">All</option>
            {models.data?.filter((item) => item.registered).map((item) => (
              <option key={item.id} value={item.id}>
                {item.id}
              </option>
            ))}
          </select>
        </label>
        <label>
          Outcome{" "}
          <select
            value={outcome}
            onChange={(event) => { setOutcome(event.target.value as AiUsageOutcome | ""); resetPaging(); }}
          >
            <option value="">All</option>
            {OUTCOMES.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>
        </label>
        <label>
          Purpose{" "}
          <select value={purpose} onChange={(event) => { setPurpose(event.target.value); resetPaging(); }}>
            <option value="">All</option>
            <option value="provider_test">provider_test</option>
          </select>
        </label>
      </div>
      {usage.isError && <p className="error">Usage records are unavailable: {usage.error.message}</p>}
      {usage.data && usage.data.usage.length === 0 && <p className="muted">No matching usage records.</p>}
      {usage.data && usage.data.usage.length > 0 && (
        <div className="table-scroll">
          <table className="facts usage">
            <thead>
              <tr>
                <th>Requested</th>
                <th>Provider</th>
                <th>Model</th>
                <th>Purpose</th>
                <th>Outcome</th>
                <th>Tokens in / out</th>
                <th>Cost</th>
                <th>Job</th>
              </tr>
            </thead>
            <tbody>
              {usage.data.usage.map((row) => (
                <tr key={row.id}>
                  <td>{formatTime(row.requested_at)}</td>
                  <td>{row.provider_id}</td>
                  <td>{row.model_id ?? <span className="muted">none</span>}</td>
                  <td>{row.purpose}</td>
                  <td>
                    {row.outcome}
                    {row.error_category && <span className="muted"> ({errorCategoryLabel(row.error_category)})</span>}
                  </td>
                  <td>
                    {formatTokens(row.input_tokens)} / {formatTokens(row.output_tokens)}
                  </td>
                  <td>{formatCost(row.cost_nano_units, row.currency)}</td>
                  <td>{row.job_id ? <Link to={`/jobs/${row.job_id}`}>view</Link> : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="actions">
        <button type="button" disabled={cursors.length === 0} onClick={() => setCursors((list) => list.slice(0, -1))}>
          Newer
        </button>
        <button
          type="button"
          disabled={!usage.data?.next_cursor || usage.isFetching}
          onClick={() => {
            const next = usage.data?.next_cursor;
            if (next) setCursors((list) => [...list, next]);
          }}
        >
          Older
        </button>
        <span className="muted">Page {cursors.length + 1}</span>
      </div>
    </section>
  );
}

export function UsagePage() {
  return (
    <div className="ai-page">
      <p className="muted ai-explanation">
        One record per outbound provider request, including connection tests. Costs come only from configured
        prices or provider-reported values; nothing is estimated.
      </p>
      <Summary />
      <Records />
    </div>
  );
}
