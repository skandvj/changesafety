import Link from "next/link";
import { notFound } from "next/navigation";
import { ApiError, getJson, RUN_ID, type RunView, type TaskView } from "../../../lib/api";
import {
  bytes,
  cause,
  label,
  modeName,
  ms,
  short,
  shortRun,
  stepKind,
  stepName,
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
  const verdict = v.verdict ?? "pending";
  const issues = v.flags.length + v.violations.length + v.blockers.length;
  return (
    <>
      <Link href="/" className="back">
        ‹ Runs
      </Link>
      <div className="hero">
        <div>
          <h1>{verdictTitle(v.verdict)}</h1>
          <div className="hero-meta">
            <span>
              Took <b>{ms(v.elapsed_ms)}</b>
            </span>
            <span>
              Mode <b>{modeName(v.mode)}</b>
            </span>
            <span>
              Base <b className="mono">{short(v.base, 8)}</b>
            </span>
            <span>
              Head <b className="mono">{short(v.head, 8)}</b>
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
        {issues === 0 ? <p className="empty">Every required check passed and nothing was flagged.</p> : null}
        {v.gaps.length === 0 && issues === 0 ? <p className="quiet">No coverage gaps.</p> : null}
        <ul className="rows">
          {v.flags.map((f, i) => (
            <li key={`f${i}`}>
              <div className="row-title">
                <span className={`pill ${f.level === "FAIL" ? "FAIL" : f.level === "ERROR" ? "ERROR" : "INCONCLUSIVE"}`}>
                  {f.level}
                </span>
                {f.code.replace(/_/g, " ")}
              </div>
              <div className="muted small">{f.subject}</div>
            </li>
          ))}
          {v.violations.map((x) => (
            <li key={x.id}>
              <div className="row-title">
                <span className="pill FAIL">Violation</span>
                {x.id}
              </div>
              <div className="muted small">{x.reason}</div>
            </li>
          ))}
          {v.blockers.map((b) => (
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
          {v.explanations.map((e) => (
            <li key={e.name}>
              <div className="row-title">
                {e.name}
                <span className="muted small">
                  {e.distance === 0 ? "changed directly" : `${e.distance} step${e.distance === 1 ? "" : "s"} away`}
                </span>
              </div>
              <div className="muted small">{cause(e.reason)}</div>
              <ol className="steps">
                {e.steps.map((s, i) => (
                  <li key={i} title={s}>
                    {stepKind(s) ? <span>{stepKind(s)}</span> : null}
                    <span className="chip">{stepName(s)}</span>
                  </li>
                ))}
              </ol>
              <div className="small" style={{ marginTop: 10 }}>
                Checks: {e.checks.join(", ") || "none"}
              </div>
            </li>
          ))}
        </ul>
      </section>

      {v.gaps.length > 0 ? (
        <section className="card">
          <h2>Coverage gaps</h2>
          <ul className="rows">
            {v.gaps.map((g, i) => (
              <li key={i}>
                <div className="row-title">{g.kind.replace(/_/g, " ")}</div>
                <div className="muted small">
                  {g.path ?? g.component ?? ""} {g.detail ?? ""}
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
                    {t.cases.map((c) => (
                      <tr key={c.id}>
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
                    <a className="file" key={a.path} href={`/artifact/${v.run_id}/${a.path}`}>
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
