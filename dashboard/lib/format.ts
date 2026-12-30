export function ms(v: number | null | undefined): string {
  if (v === null || v === undefined) return "";
  if (v < 1000) return `${v} ms`;
  if (v < 60_000) return `${(v / 1000).toFixed(1)} s`;
  const m = Math.floor(v / 60_000);
  return `${m} min ${Math.round((v % 60_000) / 1000)} s`;
}

export function when(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" });
}

export function short(id: string, n = 10): string {
  return id.length > n ? `${id.slice(0, n)}…` : id;
}

export function shortRun(id: string): string {
  return id.startsWith("run-") ? `run-${id.slice(4, 12)}` : short(id, 12);
}

export function label(state: string): string {
  return state.charAt(0) + state.slice(1).toLowerCase().replace(/_/g, " ");
}

// Labels for what the coordinator stored. Nothing here decides a verdict.
export function verdictTitle(verdict: string | null, state = "RUNNING"): string {
  if (!verdict) return state === "RUNNING" ? "Running" : label(state);
  if (state === "CANCELED") return "Canceled";
  if (verdict === "PASS") return "Passed";
  if (verdict === "FAIL") return "Failed";
  return label(verdict);
}

export function runPill(verdict: string | null, state: string): { text: string; tone: string } {
  if (state === "CANCELED") return { text: "CANCELED", tone: "CANCELED" };
  if (verdict) return { text: verdict, tone: verdict };
  return state === "RUNNING" ? { text: "Running", tone: "pending" } : { text: state, tone: state };
}

// What to say when a run has no flags, violations, or blockers.
export function quietPolicy(verdict: string | null): string {
  if (!verdict) return "The policy result appears when the run finishes.";
  if (verdict === "PASS") return "Every required check passed and nothing was flagged.";
  return "No policy flags were recorded.";
}

const FLAG_TONES = new Set(["FAIL", "ERROR", "INCONCLUSIVE", "INFO"]);

export function flagTone(level: string): string {
  return FLAG_TONES.has(level) ? level : "INCONCLUSIVE";
}

export function modeName(mode: string): string {
  return mode.charAt(0).toUpperCase() + mode.slice(1);
}

export function cause(text: string): string {
  const trimmed = text.trim();
  if (!trimmed) return "";
  return trimmed.charAt(0).toUpperCase() + trimmed.slice(1);
}

// "module:src/greenhouse/lighting.py" -> "lighting.py"
export function nodeName(node: string): string {
  const at = node.indexOf(":");
  const value = at < 0 ? node : node.slice(at + 1);
  if (node.startsWith("component:")) return value;
  return value.split("/").pop() || value;
}

// Hops are drawn from cause to effect, so each label reads in that direction.
export function hopLabel(kind: string, relation = ""): string {
  if (kind === "import") return !relation || relation === "IMPORTS" ? "imported by" : "used by";
  if (kind === "owns") return "part of";
  if (kind === "member") return "includes";
  if (kind === "declared") return "needed by";
  return kind;
}

export function artifactHref(run: string, path: string): string {
  return `/artifact/${encodeURIComponent(run)}/${path.split("/").map(encodeURIComponent).join("/")}`;
}

export function bytes(n: number): string {
  return n < 1024 ? `${n} B` : `${(n / 1024).toFixed(1)} KB`;
}

export function taskTitle(id: string): string {
  return id === "@full-suite" ? "Full suite" : id;
}
