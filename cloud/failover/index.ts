// Failover Worker served on os.andrewb.site: tries the home origin (homeos.andrewb.site via the tunnel) first, cloud Worker if home is down.
// The Worker is NOT bound to the origin hostname, so there is no fetch loop.
import { handleAuthRoutes, isLoggedIn } from "../shared/auth";
export interface Env { HOME_ORIGIN: string; CLOUD_ORIGIN: string; TIMEOUT_MS?: string; DB: D1Database; HOMEOS_USER?: string; HOMEOS_PASSWORD?: string; SESSION_SECRET?: string }

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const auth = await handleAuthRoutes(req, env);
    if (auth) return auth;
    if (!(await isLoggedIn(req, env.SESSION_SECRET))) {
      const wantsPage = req.method === "GET" && !new URL(req.url).pathname.startsWith("/api/");
      return wantsPage ? Response.redirect(new URL("/login", req.url).toString(), 302) : new Response("login required", { status: 401 });
    }
    const hasBody = req.method !== "GET" && req.method !== "HEAD";
    const body = hasBody ? await req.arrayBuffer() : undefined;
    const send = (origin: string, signal?: AbortSignal) => {
      const u = new URL(req.url); const o = new URL(origin);
      u.protocol = o.protocol; u.host = o.host; // Host header follows the URL, so the tunnel route matches
      return fetch(new Request(u, { method: req.method, headers: req.headers, body, signal }));
    };
    const forceCloud = new URL(req.url).searchParams.get("force") === "cloud"; // test hook: simulates home down
    try {
      if (forceCloud) throw new Error("forced");
      const res = await send(env.HOME_ORIGIN, AbortSignal.timeout(Number(env.TIMEOUT_MS ?? 2000)));
      if (res.status < 500) { const r = new Response(res.body, res); r.headers.set("x-homeos-origin", "home"); return r; }
    } catch { /* home unreachable: fall through */ }
    const res = await send(env.CLOUD_ORIGIN);
    const r = new Response(res.body, res); r.headers.set("x-homeos-origin", "cloud"); return r;
  },
};
