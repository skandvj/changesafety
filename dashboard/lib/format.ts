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

export function verdictTitle(verdict: string | null): string {
  if (!verdict) return "Running";
  if (verdict === "PASS") return "Passed";
  if (verdict === "FAIL") return "Failed";
  return label(verdict);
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
export function stepName(step: string): string {
  const tail = step.split(" ").pop() ?? step;
  const value = tail.includes(":") ? tail.slice(tail.indexOf(":") + 1) : tail;
  return value.split("/").pop() || value;
}

export function stepKind(step: string): string {
  const words = step.split(" ");
  return words.length > 1 ? words.slice(0, -1).join(" ") : "";
}

export function bytes(n: number): string {
  return n < 1024 ? `${n} B` : `${(n / 1024).toFixed(1)} KB`;
}

export function taskTitle(id: string): string {
  return id === "@full-suite" ? "Full suite" : id;
}
