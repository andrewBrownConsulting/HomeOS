// Failover Worker served on os.andrewb.site: tries the home origin (homeos.andrewb.site via the tunnel) first, cloud Worker if home is down.
// The Worker is NOT bound to the origin hostname, so there is no fetch loop.
export interface Env { HOME_ORIGIN: string; CLOUD_ORIGIN: string; TIMEOUT_MS?: string }

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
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
