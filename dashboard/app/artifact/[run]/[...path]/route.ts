import { api, ApiError, RUN_ID } from "../../../../lib/api";

function filename(name: string): string {
  return name.replace(/[^A-Za-z0-9._-]/g, "_").replace(/^\.+/, "").slice(0, 100) || "artifact";
}

// Pass an artifact through without interpreting it. It is always a download.
export async function GET(_: Request, ctx: { params: Promise<{ run: string; path: string[] }> }) {
  const { run, path } = await ctx.params;
  if (!RUN_ID.test(run) || path.some((p) => p === "" || p === "." || p === "..")) {
    return new Response("bad request", { status: 400 });
  }
  let upstream: Response;
  try {
    upstream = await api(`/v1/runs/${run}/artifacts/${path.map(encodeURIComponent).join("/")}`);
  } catch (e) {
    const status = e instanceof ApiError && (e.status < 500 || e.status === 504) ? e.status : 502;
    return new Response(e instanceof ApiError ? e.message : "coordinator unavailable", { status });
  }
  return new Response(upstream.body, {
    headers: {
      "Content-Type": "application/octet-stream",
      "Content-Disposition": `attachment; filename="${filename(path[path.length - 1] ?? "")}"`,
      "X-Content-Type-Options": "nosniff",
      "Cache-Control": "no-store",
    },
  });
}
