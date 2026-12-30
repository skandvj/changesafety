import Link from "next/link";
import { ApiError, getJson, type RunRow } from "../lib/api";
import { shortRun, when } from "../lib/format";

export default async function Runs() {
  let runs: RunRow[];
  try {
    runs = await getJson<RunRow[]>("/v1/runs?limit=100");
  } catch (e) {
    const message = e instanceof ApiError ? e.message : "Cannot reach the coordinator.";
    return <p className="notice">{message}</p>;
  }
  return (
    <>
      <h1>Runs</h1>
      <p className="lede">Newest first. Open a run to see why its checks were chosen.</p>
      {runs.length === 0 ? (
        <div className="card empty">No runs yet. Submit one with the API.</div>
      ) : (
        <div className="card tight">
          <ul className="run-list">
            {runs.map((r) => (
              <li key={r.run_id}>
                <Link href={`/runs/${r.run_id}`} className="row">
                  <span className={`pill ${r.verdict ?? "pending"}`}>{r.verdict ?? "Running"}</span>
                  <span className="mono">{shortRun(r.run_id)}</span>
                  <span className="when">{when(r.started_at)}</span>
                  <span className="chev" aria-hidden="true">
                    ›
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </div>
      )}
    </>
  );
}
