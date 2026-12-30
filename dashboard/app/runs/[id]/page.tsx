import Link from "next/link";
import { notFound } from "next/navigation";
import { ApiError, getJson, RUN_ID, type Hop, type RunView, type TaskView } from "../../../lib/api";
import {
  artifactHref,
  bytes,
  cause,
  flagTone,
  hopLabel,
  label,
  modeName,
  ms,
  nodeName,
  quietPolicy,
  short,
  shortRun,
  taskTitle,
  verdictTitle,
} from "../../../lib/format";

function Timeline({ tasks, elapsed }: { tasks: TaskView[]; elapsed: number }) {
  const span = Math.max(elapsed, 1);
  const rows = tasks.flatMap((t) => t.attempts.map((a) => ({ t, a })));
  if (rows.length === 0) return <p className="empty">No attempts yet.</p>;
  return (
    <>
      <div className="legend">
        <span>
          <i style={{ background: "var(--wait)" }} />
          Waiting in queue
        </span>
        <span>
          <i style={{ background: "var(--green)" }} />
          Attempt
        </span>
      </div>
      <div className="timeline">
        {rows.map(({ t, a }) => {
          const queued = a.queued_ms ?? 0;
          const left = (100 * Math.max(a.start_ms - queued, 0)) / span;
          const wait = Math.min((100 * queued) / span, 100 - left);
          const width = Math.min(Math.max((100 * a.duration_ms) / span, 0.6), 100 - left - wait);
          return (
            <div className="tl-row" key={`${t.task_id}-${a.attempt_no}`}>
              <span className="tl-label" title={t.task_id}>
                {taskTitle(t.task_id)}
                {a.attempt_no > 1 ? ` · attempt ${a.attempt_no}` : ""}
              </span>
              <span className="tl-track">
                <span className="tl-wait" style={{ left: `${left}%`, width: `${wait}%` }} />
                <span
                  className={`tl-bar ${a.outcome ?? "RUNNING"}`}
                  style={{ left: `${left + wait}%`, width: `${width}%` }}
                  title={`${label(a.outcome ?? "RUNNING")}, ${ms(a.duration_ms)}`}
                />
              </span>
              <span className="tl-time">
                {ms(a.duration_ms)}
                {queued ? ` · waited ${ms(queued)}` : ""}
              </span>
            </div>
          );
        })}
      </div>
    </>
  );
}

// Coordinators built before `path` existed send only `steps`.
function hops(e: RunView["explanations"][number]): Hop[] {
  if (e.path) return e.path;
  let prev = e.steps[0] ?? "";
  return e.steps.slice(1).map((s) => {
    const at = s.indexOf(" ");
    const hop = { cause: prev, node: s.slice(at + 1), kind: s.slice(0, at), relation: "", text: "" };
    prev = hop.node;
    return hop;
  });
}

export default async function Run({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!RUN_ID.test(id)) notFound();
  let v: RunView;
  try {
    v = await getJson<RunView>(`/v1/runs/${id}/view`);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) notFound();
    return <p className="notice">{e instanceof ApiError ? e.message : "Cannot reach the coordinator."}</p>;
  }
  if (v.schema !== "changesafety.view/v1") {
    return <p className="notice">This dashboard cannot read the coordinator&apos;s view format.</p>;
  }
  const verdict = v.verdict ?? "pending";
  const running = !v.verdict;
  // Once a run finishes, its flags already include every violation and blocker.
  const violations = running ? v.violations : [];
  const blockers = running ? v.blockers : [];
  const issues = v.flags.length + violations.length + blockers.length;
  const fallback = v.fallback_gaps ?? [];
  return (
    <>
      <Link href="/" className="back">
        ‹ Runs
      </Link>
      <div className="hero">
        <div>
          <h1>{verdictTitle(v.verdict, v.state)}</h1>
          <div className="hero-meta">
            <span>
              {running ? "Elapsed" : "Took"} <b>{ms(v.elapsed_ms)}</b>
            </span>
            <span>
              Mode <b>{modeName(v.mode)}</b>
            </span>
            <span>
              Base <b className="mono" title={v.base}>{short(v.base, 8)}</b>
            </span>
            <span>
              Head <b className="mono" title={v.head}>{short(v.head, 8)}</b>
            </span>
            <span className="mono" title={v.run_id}>
              {shortRun(v.run_id)}
            </span>
          </div>
        </div>
        <span className={`pill big ${verdict}`}>{v.verdict ?? "Running"}</span>
      </div>

      <section className="card">
        <h2>Policy result</h2>
        {running && v.cancel_requested ? <p className="empty">Cancellation requested. Waiting for running tasks to stop.</p> : null}
        {running || issues === 0 ? <p className="empty">{quietPolicy(v.verdict)}</p> : null}
        {v.verdict === "PASS" && v.gaps.length === 0 && fallback.length === 0 && issues === 0 ? (
          <p className="quiet">No coverage gaps.</p>
        ) : null}
        <ul className="rows">
          {v.flags.map((f, i) => (
            <li key={`f${i}`}>
              <div className="row-title">
                <span className={`pill ${flagTone(f.level)}`}>
                  {f.level}
                </span>
                {f.code.replace(/_/g, " ")}
              </div>
              <div className="muted small">{f.subject}</div>
            </li>
          ))}
          {violations.map((x, i) => (
            <li key={`v${i}`}>
              <div className="row-title">
                <span className="pill FAIL">Violation</span>
                {x.id}
              </div>
              <div className="muted small">{x.reason}</div>
            </li>
          ))}
          {blockers.map((b) => (
            <li key={b}>
              <div className="row-title">
                <span className="pill INCONCLUSIVE">Blocked</span>
                {b}
              </div>
            </li>
          ))}
        </ul>
      </section>

      <section className="card">
        <h2>Why these checks</h2>
        {v.explanations.length === 0 ? <p className="empty">No component was affected.</p> : null}
        <ul className="rows">
          {v.explanations.map((e) => {
            const path = hops(e);
            const details = path.filter((h) => h.text);
            return (
              <li key={e.name}>
                <div className="row-title">
                  {e.name}
                  <span className="muted small">
                    {e.distance === 0 ? "changed directly" : `${e.distance} step${e.distance === 1 ? "" : "s"} away`}
                  </span>
                </div>
                <div className="muted small">{cause(e.reason)}</div>
                {path.length > 0 ? (
                  <ol className="steps">
                    <li title={path[0].cause}>
                      <span className="chip">{nodeName(path[0].cause)}</span>
                    </li>
                    {path.map((h, i) => (
                      <li key={i} title={h.text || h.node}>
                        <span>{hopLabel(h.kind, h.relation)}</span>
                        <span className="chip">{nodeName(h.node)}</span>
                      </li>
                    ))}
                  </ol>
                ) : null}
                {details.length > 0 ? (
                  <details className="why">
                    <summary>Show details</summary>
                    <ul className="mono">
                      {[...details].reverse().map((h, i) => (
                        <li key={i}>{h.text}</li>
                      ))}
                    </ul>
                  </details>
                ) : null}
                <div className="small" style={{ marginTop: 10 }}>
                  Checks: {e.checks.join(", ") || "none"}
                </div>
              </li>
            );
          })}
        </ul>
      </section>

      {v.gaps.length + fallback.length > 0 ? (
        <section className="card">
          <h2>Coverage gaps</h2>
          <ul className="rows">
            {v.gaps.map((g, i) => (
              <li key={i}>
                <div className="row-title">{g.kind.replace(/_/g, " ")}</div>
                <div className="muted small">
                  {g.path ? (g.line ? `${g.path}:${g.line}` : g.path) : (g.component ?? "")} {g.detail ?? ""}
                </div>
              </li>
            ))}
            {fallback.map((g, i) => (
              <li key={`g${i}`}>
                <div className="row-title">needs fallback evidence</div>
                <div className="muted small">
                  {g.component} has no checks. The full suite must show passing tests from{" "}
                  {g.covered_by.map((c) => c.check).join(", ")}.
                </div>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <section className="card">
        <h2>Timeline</h2>
        <Timeline tasks={v.tasks} elapsed={v.elapsed_ms} />
      </section>

      <section className="card">
        <h2>Evidence</h2>
        {v.tasks.map((t) => (
          <details className="task" key={t.task_id}>
            <summary>
              <span className={`pill ${t.state}`}>{label(t.state)}</span>
              <span className="task-name">{taskTitle(t.task_id)}</span>
              <span className="muted small">{ms(t.duration_ms)}</span>
            </summary>
            <div className="task-body">
              <p className="muted small">
                {label(t.role)} · {t.executor}
                {t.required ? "" : " · optional"} ·{" "}
                {t.reasons.map((r) => `${r.kind.replace(/_/g, " ")}${r.detail ? ` ${r.detail}` : ""}`).join(", ")}
              </p>
              {t.reason ? <p>{t.reason}</p> : null}
              {t.cases.length > 0 ? (
                <table className="cases">
                  <tbody>
                    {t.cases.map((c, i) => (
                      <tr key={i}>
                        <td>
                          <span className={`pill ${c.outcome}`}>{c.outcome}</span>
                        </td>
                        <td className="mono">{c.id.replaceAll("/", "/\u200b").replaceAll("::", "::\u200b")}</td>
                        {c.detail ? <td className="muted">{c.detail}</td> : null}
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : null}
              {t.artifacts.length > 0 ? (
                <div className="files">
                  {t.artifacts.map((a) => (
                    <a className="file" key={a.path} href={artifactHref(v.run_id, a.path)}>
                      {a.path.split("/").pop()} <span className="muted">{bytes(a.bytes)}</span>
                    </a>
                  ))}
                </div>
              ) : null}
            </div>
          </details>
        ))}
      </section>
    </>
  );
}
