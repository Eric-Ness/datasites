// Self-serve keys (apps/api/src/signup.ts), checked against a running API.
//
//   node scripts/verify/keys-signup.mjs
//     Local: starts `wrangler dev` on port 8798 with Cloudflare's always-pass Turnstile test secret and a Resend key
//     that Resend refuses, so no email is sent. Checks the status route, the GitHub redirect and its state cookie, a
//     refused callback, address validation, the CORS preflight, and that a failed send leaves no key behind.
//
//   EMAIL_PEPPER=<the staging secret> node scripts/verify/keys-signup.mjs --staging https://datasites-api-staging.<account>.workers.dev
//     Staging, once its secrets are set (its TURNSTILE_SECRET must be the always-pass test secret): the same checks,
//     then a real sign-up for Resend's test inbox delivered@resend.dev (one email of the day's quota), and a check in
//     the staging KV that the address's account now has one active key.
//
// Prints KEYS SIGNUP VERIFIED.
import { createHmac } from "node:crypto";
import { join } from "node:path";
import { ROOT, check, fail, run, startServer, waitForHttp } from "./lib.mjs";

const apiDir = join(ROOT, "apps", "api");
const args = process.argv.slice(2);
const stagingAt = args.indexOf("--staging");
const staging = stagingAt >= 0 ? args[stagingAt + 1]?.replace(/\/+$/, "") : null;
if (stagingAt >= 0 && !staging?.startsWith("https://")) fail("--staging needs the staging API's https URL");
const base = staging ?? "http://127.0.0.1:8798";
const DUMMY_TOKEN = "XXXX.DUMMY.TOKEN.XXXX"; // what Turnstile's test site keys produce
const TEST_ADDRESS = "verify-keys@example.org";
const KEY = /dk_live_[a-z2-7]{32}/;

const kvTarget = staging ? ["--remote", "--env", "staging"] : ["--local"];
// keys.mjs inherits this process's environment, EMAIL_PEPPER included.
function keys(cmd) {
  const { stdout } = run("node", [join(apiDir, "scripts", "keys.mjs"), ...cmd, ...kvTarget, "--json"], { cwd: apiDir });
  return JSON.parse(stdout.trim().split(/\r?\n/).pop());
}

function accountOf(pepper, address) {
  return `em-${createHmac("sha256", pepper.trim()).update(address.trim().toLowerCase(), "utf8").digest("hex").slice(0, 32)}`;
}

async function postEmail(email, token = DUMMY_TOKEN) {
  const res = await fetch(`${base}/keys/email`, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ email, "cf-turnstile-response": token }),
  });
  const text = await res.text();
  return { res, text, body: JSON.parse(text) };
}

const PEPPER = staging ? process.env.EMAIL_PEPPER : "verify-pepper";
if (staging && !PEPPER) fail("set EMAIL_PEPPER to the staging Worker's secret");

const server = staging
  ? null
  : startServer(
      "pnpm",
      [
        "exec", "wrangler", "dev", "--port", "8798", "--ip", "127.0.0.1",
        "--local-upstream", "127.0.0.1:8798",
        "--var", "ENV:development",
        "--var", "TURNSTILE_SECRET:1x0000000000000000000000000000000AA",
        "--var", `EMAIL_PEPPER:${PEPPER}`,
        "--var", "RESEND_API_KEY:re_verify_not_a_key",
        "--var", "GITHUB_CLIENT_ID:verify-client",
        "--var", "GITHUB_CLIENT_SECRET:verify-secret",
      ],
      { cwd: apiDir },
    );
const stop = () => server?.stop();
process.on("exit", stop);

try {
  if (server) await waitForHttp(`${base}/keys`, { server });

  // 1. both ways in are switched on
  const status = await (await fetch(`${base}/keys`)).json();
  check(status.email === true && status.github === true, `GET /keys: ${JSON.stringify(status)}`);

  // 2. GitHub: a scope-less redirect to this host's callback, with a state cookie that matches
  const start = await fetch(`${base}/keys/github`, { redirect: "manual" });
  check(start.status === 302, `GET /keys/github: HTTP ${start.status}`);
  const to = new URL(start.headers.get("location"));
  check(to.origin === "https://github.com" && to.pathname === "/login/oauth/authorize", `redirect to ${to.href}`);
  check(to.searchParams.get("redirect_uri") === `${base}/keys/github/callback`, `redirect_uri ${to.searchParams.get("redirect_uri")}`);
  check(!to.searchParams.has("scope"), "the GitHub redirect asks for scopes");
  const state = to.searchParams.get("state");
  const cookie = start.headers.get("set-cookie") ?? "";
  check(state && cookie.includes(`__Host-key_state=${state}`) && /HttpOnly/i.test(cookie) && /Secure/i.test(cookie), `state cookie: ${cookie}`);

  // 3. a callback whose state doesn't match its cookie makes no key, and calls nothing
  const forged = await fetch(`${base}/keys/github/callback?code=x&state=${state}`, { headers: { cookie: "__Host-key_state=other" } });
  const forgedText = await forged.text();
  check(forged.status === 400 && !KEY.test(forgedText), `forged callback: HTTP ${forged.status}`);
  check(forged.headers.get("cache-control") === "no-store", "callback page is cacheable");

  // 4. not an address, and the CORS preflight
  const bad = await postEmail("not an address");
  check(bad.res.status === 400 && /#bad-email$/.test(bad.body.type), `bad address: ${bad.text}`);
  const pre = await fetch(`${base}/keys/email`, { method: "OPTIONS", headers: { origin: "https://visualizedata.dev", "access-control-request-method": "POST" } });
  check(pre.status === 204 && /POST/.test(pre.headers.get("access-control-allow-methods") ?? ""), `preflight: HTTP ${pre.status}`);

  if (!staging) {
    // 5. Resend refuses the key: 502, and the issued key is removed again
    const account = accountOf(PEPPER, TEST_ADDRESS);
    const before = keys(["list", "--account", account]).length;
    const failed = await postEmail(TEST_ADDRESS);
    check(failed.res.status === 502 && /#send-failed$/.test(failed.body.type) && !KEY.test(failed.text), `failed send: ${failed.text}`);
    check(keys(["list", "--account", account]).length === before, "a failed send left a key behind");
    stop();
    console.log("KEYS SIGNUP VERIFIED (local: status, GitHub redirect and state, forged callback refused, address check, preflight, failed send leaves no key)");
  } else {
    // 5. a real send to Resend's test inbox, and the key it made is the account's active one
    const sent = await postEmail("delivered@resend.dev");
    check(sent.res.status === 202 && sent.body.status === "sent" && !KEY.test(sent.text), `send: ${sent.text}`);
    const who = keys(["account-for", "--email", "delivered@resend.dev"]);
    check(who.current_key && who.key_status === "active" && who.plan === "free", `account: ${JSON.stringify(who)}`);
    console.log(`KEYS SIGNUP VERIFIED (staging ${base}: status, GitHub redirect and state, forged callback refused, address check, preflight, a key emailed to delivered@resend.dev is active for ${who.account})`);
  }
} catch (err) {
  fail(`${err instanceof Error ? err.stack : err}${server ? `\n${server.log().slice(-2000)}` : ""}`);
} finally {
  stop();
}
