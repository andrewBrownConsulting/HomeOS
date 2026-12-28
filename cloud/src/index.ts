export interface Env {
  ASSETS: Fetcher; DB: D1Database; IMAGES: R2Bucket;
  ANTHROPIC_API_KEY?: string; ANTHROPIC_MODEL: string; MODEL_MODE?: string;
  ANTHROPIC_BASE_URL?: string; MAX_REAL_CALLS_PER_DAY?: string;
}
const json = (b: unknown, status = 200) =>
  new Response(JSON.stringify(b), { status, headers: { "content-type": "application/json" } });

type Msg = { role: "user" | "assistant"; content: string };

// The one swap point: MODEL_MODE="stub" (default) returns canned replies, no key or network.
// Set MODEL_MODE="anthropic" + ANTHROPIC_API_KEY to call the real API.
async function callModel(env: Env, messages: Msg[]): Promise<string> {
  if ((env.MODEL_MODE ?? "stub") === "stub") {
    const last = messages[messages.length - 1].content;
    return `[stub] I heard "${last}". This is a canned reply; ${messages.length} message(s) of context were in play.`;
  }
  if (!env.ANTHROPIC_API_KEY) throw new Error("ANTHROPIC_API_KEY not set");
  const r = await fetch(`${env.ANTHROPIC_BASE_URL ?? "https://api.anthropic.com"}/v1/messages`, {
    method: "POST",
    headers: { "x-api-key": env.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json" },
    body: JSON.stringify({ model: env.ANTHROPIC_MODEL, max_tokens: 512, messages }),
  });
  if (!r.ok) throw new Error(`anthropic ${r.status}`);
  const data = (await r.json()) as { content: { text?: string }[] };
  return data.content.map(c => c.text ?? "").join("");
}

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const url = new URL(req.url);
    const path = url.pathname;

    if (path === "/api/history") {
      const { results } = await env.DB.prepare("SELECT role, content FROM messages ORDER BY id").all();
      const imgs = await env.DB.prepare("SELECT r2_key AS key FROM images ORDER BY id").all();
      return json({ messages: results, images: imgs.results });
    }
    if (path === "/api/health") return json({ ok: true });

    // Ask the model (key stays server-side), store both turns in D1.
    if (path === "/api/ask" && req.method === "POST") {
      const { prompt } = (await req.json()) as { prompt?: string };
      if (!prompt) return json({ error: "prompt required" }, 400);
      const { results } = await env.DB.prepare(
        "SELECT role, content FROM messages ORDER BY id DESC LIMIT 10").all<{ role: string; content: string }>();
      const history = results.reverse().map(r => ({ role: r.role as "user" | "assistant", content: r.content }));
      // Spend guard: real mode only, hard daily cap on assistant replies (D1 count, last 24h).
      if ((env.MODEL_MODE ?? "stub") !== "stub") {
        const cap = Number(env.MAX_REAL_CALLS_PER_DAY ?? 50);
        const n = await env.DB.prepare(
          "SELECT COUNT(*) AS n FROM messages WHERE role='assistant' AND created_at > datetime('now','-1 day')").first<{ n: number }>();
        if ((n?.n ?? 0) >= cap) return json({ error: "daily cap reached" }, 429);
      }
      let text: string;
      try { text = await callModel(env, [...history, { role: "user", content: prompt }]); }
      catch (e) { return json({ error: String(e) }, 502); }
      await env.DB.batch([
        env.DB.prepare("INSERT INTO messages (role, content) VALUES ('user', ?)").bind(prompt),
        env.DB.prepare("INSERT INTO messages (role, content) VALUES ('assistant', ?)").bind(text),
      ]);
      return json({ text });
    }

    // Image upload to R2, metadata in D1.
    if (path === "/api/images" && req.method === "POST") {
      const type = req.headers.get("content-type") ?? "application/octet-stream";
      if (!type.startsWith("image/")) return json({ error: "image/* required" }, 415);
      const body = await req.arrayBuffer();
      if (body.byteLength > 10_000_000) return json({ error: "too large" }, 413);
      const key = `${crypto.randomUUID()}`;
      await env.IMAGES.put(key, body, { httpMetadata: { contentType: type } });
      await env.DB.prepare("INSERT INTO images (r2_key, content_type, bytes) VALUES (?,?,?)")
        .bind(key, type, body.byteLength).run();
      return json({ key }, 201);
    }
    if (path.startsWith("/api/images/") && req.method === "GET") {
      const obj = await env.IMAGES.get(path.slice("/api/images/".length));
      if (!obj) return json({ error: "not found" }, 404);
      return new Response(obj.body, { headers: { "content-type": obj.httpMetadata?.contentType ?? "application/octet-stream" } });
    }
    return json({ error: "not found" }, 404);
  },
};
