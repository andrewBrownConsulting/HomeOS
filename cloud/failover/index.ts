// Failover Worker served on os.andrewb.site: tries the home origin (homeos.andrewb.site via the tunnel) first, cloud Worker if home is down.
// The Worker is NOT bound to the origin hostname, so there is no fetch loop.
export interface Env { HOME_ORIGIN: string; CLOUD_ORIGIN: string; CLOUD?: Fetcher; TIMEOUT_MS?: string }

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const hasBody = req.method !== "GET" && req.method !== "HEAD";
    const body = hasBody ? await req.arrayBuffer() : undefined;
    const send = (origin: string, signal?: AbortSignal) => {
      const u = new URL(req.url); const o = new URL(origin);
      u.protocol = o.protocol; u.host = o.host; // Host header follows the URL, so the tunnel route matches
      const r = new Request(u, { method: req.method, headers: req.headers, body, signal });
      // Cloud goes through a service binding when present (workers.dev disabled); home over the public tunnel hostname.
      return origin === env.CLOUD_ORIGIN && env.CLOUD ? env.CLOUD.fetch(r) : fetch(r);
    };
    const { pathname, searchParams } = new URL(req.url);
    // Paths the home landing page does not own are served by the cloud Worker directly.
    const cloudOwned = pathname === "/demo" || pathname === "/demo.html" || pathname.startsWith("/api/");
    const forceCloud = cloudOwned || searchParams.get("force") === "cloud"; // force=cloud simulates home down
    try {
      if (forceCloud) throw new Error("forced");
      const res = await send(env.HOME_ORIGIN, AbortSignal.timeout(Number(env.TIMEOUT_MS ?? 2000)));
      if (res.status < 500 && res.status !== 404) { const r = new Response(res.body, res); r.headers.set("x-homeos-origin", "home"); return r; }
    } catch { /* home unreachable: fall through */ }
    const res = await send(env.CLOUD_ORIGIN);
    const r = new Response(res.body, res); r.headers.set("x-homeos-origin", "cloud"); return r;
  },
};
