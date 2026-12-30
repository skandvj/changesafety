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

export type Hop = { cause: string; node: string; kind: string; relation: string; text: string };

export type RunView = {
  schema: string;
  run_id: string;
  plan_id: string;
  state: string;
  verdict: string | null;
  cancel_requested?: boolean;
  mode: string;
  base: string;
  head: string;
  elapsed_ms: number;
  flags: { level: string; code: string; subject: string }[];
  explanations: {
    name: string;
    distance: number;
    reason: string;
    checks: string[];
    steps: string[];
    path?: Hop[];
  }[];
  gaps: { kind: string; path?: string; line?: number; detail?: string; component?: string }[];
  fallback_gaps?: { component: string; covered_by: { check: string }[] }[];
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

const DEFAULT_TIMEOUT_SECONDS = 15;

function loopback(host: string): boolean {
  return host === "localhost" || host === "[::1]" || /^127(\.\d{1,3}){3}$/.test(host);
}

// The same rule as `changesafety summary --coordinator`: plain HTTP only to
// this machine. The returned address is rebuilt from what was checked.
function coordinator(raw: string): string {
  let u: URL;
  try {
    u = new URL(raw);
  } catch {
    throw new ApiError(500, "CHANGESAFETY_COORDINATOR is not a valid URL.");
  }
  if (u.protocol !== "http:" && u.protocol !== "https:") {
    throw new ApiError(500, "CHANGESAFETY_COORDINATOR must start with http:// or https://.");
  }
  if (u.username || u.password || u.search || u.hash) {
    throw new ApiError(500, "CHANGESAFETY_COORDINATOR cannot include credentials, a query, or a fragment.");
  }
  if (u.protocol === "http:" && !loopback(u.hostname)) {
    throw new ApiError(500, "Refusing to send the API token over plain HTTP beyond localhost. Use https://.");
  }
  return `${u.origin}${u.pathname.replace(/(?<!\/)\/+$/, "")}`;
}

function timeoutSeconds(): number {
  const raw = process.env.CHANGESAFETY_TIMEOUT_SECONDS;
  if (!raw) return DEFAULT_TIMEOUT_SECONDS;
  const n = Number(raw);
  if (!Number.isFinite(n) || n <= 0 || n > 600) {
    throw new ApiError(500, "CHANGESAFETY_TIMEOUT_SECONDS must be a number above 0 and at most 600.");
  }
  return n;
}

function settings(): { base: string; token: string; seconds: number } {
  const token = process.env.CHANGESAFETY_API_TOKEN ?? "";
  if (!token) throw new ApiError(500, "Set CHANGESAFETY_API_TOKEN before starting the dashboard.");
  const base = coordinator(process.env.CHANGESAFETY_COORDINATOR || "http://127.0.0.1:8765");
  return { base, token, seconds: timeoutSeconds() };
}

function unreachable(e: unknown, seconds: number): ApiError {
  const name = e instanceof Error ? e.name : "";
  return name === "TimeoutError" || name === "AbortError"
    ? new ApiError(504, `The coordinator did not answer within ${seconds} seconds.`)
    : new ApiError(502, "Cannot reach the coordinator.");
}

export async function api(path: string): Promise<Response> {
  const { base, token, seconds } = settings();
  let res: Response;
  try {
    res = await fetch(`${base}${path}`, {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(Math.ceil(seconds * 1000)), // covers the body too
    });
  } catch (e) {
    throw unreachable(e, seconds);
  }
  if (!res.ok) {
    const body = (await res.json().catch(() => ({}))) as { message?: string } | null;
    throw new ApiError(res.status, body?.message ?? `coordinator answered ${res.status}`);
  }
  return res;
}

export async function getJson<T>(path: string): Promise<T> {
  const res = await api(path);
  try {
    return (await res.json()) as T;
  } catch (e) {
    if (e instanceof SyntaxError) throw new ApiError(502, "The coordinator sent an unreadable answer.");
    throw unreachable(e, timeoutSeconds());
  }
}

export const RUN_ID = /^run-[0-9a-f]{32}$/;
