// Server-side access to the coordinator. The API token stays on this server
// and is never sent to the browser.

export type RunRow = {
  run_id: string;
  plan_id: string;
  state: string;
  verdict: string | null;
  started_at: string;
  finished_at: string | null;
};

export type Attempt = {
  task_id: string;
  attempt_no: number;
  worker_id: string | null;
  outcome: string | null;
  queued_ms: number | null;
  duration_ms: number;
  start_ms: number;
};

export type TaskView = {
  task_id: string;
  role: string;
  required: boolean;
  executor: string;
  reasons: { kind: string; detail: string }[];
  state: string;
  reason: string;
  duration_ms: number | null;
  cases: { id: string; path: string; outcome: string; detail: string }[];
  artifacts: { path: string; bytes: number }[];
  attempts: Attempt[];
};

export type RunView = {
  run_id: string;
  plan_id: string;
  state: string;
  verdict: string | null;
  mode: string;
  base: string;
  head: string;
  elapsed_ms: number;
  flags: { level: string; code: string; subject: string }[];
  explanations: { name: string; distance: number; reason: string; checks: string[]; steps: string[] }[];
  gaps: { kind: string; path?: string; detail?: string; component?: string }[];
  violations: { id: string; reason: string }[];
  blockers: string[];
  tasks: TaskView[];
};

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

function settings(): { base: string; token: string } {
  const base = process.env.CHANGESAFETY_COORDINATOR ?? "http://127.0.0.1:8765";
  const token = process.env.CHANGESAFETY_API_TOKEN ?? "";
  if (!token) throw new ApiError(500, "Set CHANGESAFETY_API_TOKEN before starting the dashboard.");
  return { base: base.replace(/\/$/, ""), token };
}

export async function api(path: string): Promise<Response> {
  const { base, token } = settings();
  const res = await fetch(`${base}${path}`, {
    headers: { Authorization: `Bearer ${token}` },
    cache: "no-store",
    redirect: "error",
  });
  if (!res.ok) {
    const body = (await res.json().catch(() => ({}))) as { message?: string };
    throw new ApiError(res.status, body.message ?? `coordinator answered ${res.status}`);
  }
  return res;
}

export async function getJson<T>(path: string): Promise<T> {
  return (await (await api(path)).json()) as T;
}

export const RUN_ID = /^run-[0-9a-f]{32}$/;
