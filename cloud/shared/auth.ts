// Simple login: signed session cookie (HMAC-SHA256). Credentials and secret come from Worker secrets only.
const enc = new TextEncoder();
const COOKIE = "homeos_session";
const MAX_AGE = 60 * 60 * 24 * 7;

const b64u = (b: ArrayBuffer | Uint8Array) =>
  btoa(String.fromCharCode(...new Uint8Array(b as ArrayBuffer))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

async function hmac(secret: string, data: string): Promise<Uint8Array> {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", key, enc.encode(data)));
}

// Constant-time compare: HMAC both sides (fixed length), then XOR-accumulate.
export async function safeEqual(a: string, b: string, secret: string): Promise<boolean> {
  const [x, y] = await Promise.all([hmac(secret, a), hmac(secret, b)]);
  let d = 0; for (let i = 0; i < x.length; i++) d |= x[i] ^ y[i];
  return d === 0;
}

export async function makeCookie(secret: string, user: string): Promise<string> {
  const payload = b64u(enc.encode(JSON.stringify({ u: user, exp: Math.floor(Date.now() / 1000) + MAX_AGE })));
  const sig = b64u(await hmac(secret, payload));
  return `${COOKIE}=${payload}.${sig}; Path=/; Max-Age=${MAX_AGE}; HttpOnly; Secure; SameSite=Lax`;
}
export const clearCookie = () => `${COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax`;

export async function isLoggedIn(req: Request, secret?: string): Promise<boolean> {
  if (!secret) return false;
  const m = (req.headers.get("cookie") ?? "").match(new RegExp(`(?:^|; )${COOKIE}=([^;]+)`));
  if (!m) return false;
  const [payload, sig] = m[1].split(".");
  if (!payload || !sig) return false;
  if (!(await safeEqual(sig, b64u(await hmac(secret, payload)), secret))) return false;
  try {
    const { exp } = JSON.parse(atob(payload.replace(/-/g, "+").replace(/_/g, "/")));
    return typeof exp === "number" && exp > Date.now() / 1000;
  } catch { return false; }
}

export const loginPage = (error = "") => new Response(
`<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>HomeOS login</title>
<style>body{font:16px system-ui;max-width:320px;margin:20vh auto;padding:0 1rem}input,button{display:block;width:100%;margin:.5rem 0;padding:.6rem;box-sizing:border-box}.e{color:#b00}</style>
<h2>HomeOS</h2><p class=e>${error}</p>
<form method=post action=/login><input name=username placeholder=Username autocomplete=username autofocus>
<input name=password type=password placeholder=Password autocomplete=current-password><button>Sign in</button></form>`,
  { status: error ? 401 : 200, headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" } });

// Failed-login rate limit stored in D1: 5 failures / 15 min / IP.
export async function tooManyFailures(db: D1Database, ip: string): Promise<boolean> {
  const r = await db.prepare("SELECT COUNT(*) AS n FROM login_failures WHERE ip=? AND ts > unixepoch()-900").bind(ip).first<{ n: number }>();
  return (r?.n ?? 0) >= 5;
}
export const recordFailure = (db: D1Database, ip: string) =>
  db.batch([db.prepare("INSERT INTO login_failures (ip, ts) VALUES (?, unixepoch())").bind(ip),
            db.prepare("DELETE FROM login_failures WHERE ts < unixepoch()-86400")]);

export async function handleAuthRoutes(req: Request, env: { DB: D1Database; HOMEOS_USER?: string; HOMEOS_PASSWORD?: string; SESSION_SECRET?: string }): Promise<Response | null> {
  const url = new URL(req.url);
  if (url.pathname === "/logout") return new Response(null, { status: 302, headers: { location: "/login", "set-cookie": clearCookie() } });
  if (url.pathname !== "/login") return null;
  if (req.method !== "POST") return loginPage();
  if (!env.HOMEOS_USER || !env.HOMEOS_PASSWORD || !env.SESSION_SECRET) return new Response("login not configured", { status: 503 });
  const ip = req.headers.get("cf-connecting-ip") ?? "unknown";
  if (await tooManyFailures(env.DB, ip)) return new Response("Too many attempts, try again in 15 minutes.", { status: 429, headers: { "retry-after": "900" } });
  const form = await req.formData();
  const u = String(form.get("username") ?? ""), p = String(form.get("password") ?? "");
  const okU = await safeEqual(u, env.HOMEOS_USER, env.SESSION_SECRET);
  const okP = await safeEqual(p, env.HOMEOS_PASSWORD, env.SESSION_SECRET);
  if (!(okU && okP)) { await recordFailure(env.DB, ip); return loginPage("Wrong username or password."); }
  return new Response(null, { status: 302, headers: { location: "/", "set-cookie": await makeCookie(env.SESSION_SECRET, "owner") } });
}
