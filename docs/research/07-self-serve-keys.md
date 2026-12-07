# Self-serve API keys (phase 4 of the MCP plan)

Plan, 7 December 2026. Phase 4 of [06-mcp-server.md](06-mcp-server.md): anyone can get a free key for every site's API and the
MCP server without writing to us. Decision 3 of that plan is settled: **people sign in with either an email address or GitHub.**
Not everyone has a GitHub account, and email alone would make our new sending domain the only way in.

Facts marked [V] were checked on the day; [U] is unchecked.

## What exists

- **Keys:** `dk_live_` plus 32 base32 characters. KV (`datasites-api-keys`, binding `KEYS`) stores only each key's SHA-256,
  so we can never send an existing key again. Records are `<hash> -> KeyRecord {account, plan, status}` and
  `acct:<account> -> AccountRecord {plan, status}`. `apps/api/scripts/keys.mjs` issues and revokes them by hand.
- **Limits:** anonymous 120 a minute, free 600, pro 6,000 (rate-limit bindings in `apps/api/wrangler.jsonc`). The MCP server
  already takes the same keys in a header (phase 2), so a key from this phase works there with no change.
- **Mail:** every domain receives mail at hello@ and sends none, with DMARC `p=reject; adkim=s; aspf=s`.
- **Staging** has no KEYS namespace, so every staging caller is anonymous.

## The two ways in

### Email
1. **The form:** the page at `visualizedata.dev/keys` has an email field and a Cloudflare Turnstile check. It posts to
   `POST https://api.visualizedata.dev/keys/email`.
2. **The Worker** checks Turnstile, normalizes the address (trim, lowercase), and derives the account
   `em-<first 32 hex of HMAC-SHA256(EMAIL_PEPPER, address)>`.
3. **It issues a key,** revokes the account's previous key if there is one, and emails the new key through Resend's API
   from `keys@notify.visualizedata.dev`, with replies to `hello@visualizedata.dev`.
4. **The page only says "check your inbox".** The key is never shown on the page, so receiving it is what proves the address.
   Signing up again with the same address is how a lost key is replaced.

### GitHub
1. **"Sign in with GitHub"** links to `GET https://api.visualizedata.dev/keys/github`. It sets a random `state` in a
   ten-minute `__Host-` cookie and redirects to GitHub's authorize page with no scopes. With no scopes, GitHub grants read access to
   the public profile only, which is all we need.
2. **The callback** `GET /keys/github/callback` checks that `state` matches the cookie, exchanges the code for a token, reads `GET /user` for the
   numeric user id, and then revokes the token with GitHub.
3. **The account is `gh-<numeric id>`.** The id survives a renamed username.
4. **The key is shown once** on a `Cache-Control: no-store` page, in a box that selects as a whole (the page runs no script). GitHub has already proven who the
   person is. Signing in again replaces the key, as with email.

### Shared by both
- **One active key per account.** A new record `key:<account> -> <hash of the current key>` lets a new key revoke the old one.
  Revocation takes effect within five minutes, like today.
- **Free plan only.** Pro stays on the Stripe path that already exists, and a pro account keeps its plan when it gets a new
  key, because the account record overrides the plan stored on the key.
- **Suspension** works as now (`keys.mjs set-plan <account> free --status suspended`). An email account is found by hashing
  the address, with `keys.mjs account-for --email <address>`, a new subcommand that reads the pepper from the environment
  (`--github <user id>` for the other kind).

## Abuse and cost

The key itself is low-stakes: it raises a caller from 120 to 600 requests a minute on free, public data. The real risk is
the form being used to send our mail to people who never asked for it, which would damage the new sending domain's reputation.

- **Turnstile on the email form,** verified server-side by calling `siteverify`. The GitHub path has no form to abuse.
- **Per address:** at most 3 emails a day (UTC), kept in KV as `mailed:<account>`, which expires after two days.
- **Per IP:** a new rate-limit binding, `RL_SIGNUP`, set to 5 a minute.
- **Daily cap below Resend's quota.** Resend's free plan allows 100 emails a day and 3,000 a month, shared by up to three
  domains [V]. The Worker stops at 80 a day, counted in the existing UsageCounter Durable Object. Past the cap, the page asks
  people to try tomorrow or use GitHub. If Resend itself answers 429 (`daily_quota_exceeded`), the page says the same.
- **Disposable addresses** are allowed. Blocking them is not worth the upkeep at a 600-a-minute free plan.
- **Cost:** nothing at today's scale. Resend Pro ($20 a month, no daily cap) is needed only past about 3,000 signups a month.

## Privacy

- **No address is stored.** Only the HMAC with a secret pepper is, so a leaked KV namespace would not reveal addresses, and
  there is no mailing list. The cost is that we can't email key holders about changes; notices go on the sites instead.
- **Resend receives each address** to deliver the key, and keeps its own send logs. The privacy page says so and links to
  Resend's policy.
- **GitHub:** we keep only the numeric user id, inside the account name.
- **Cookies:** the GitHub path sets one short-lived `state` cookie on `api.visualizedata.dev`, so the privacy page's
  "sets no cookies" line changes for that page.

## Sending domain

- **`notify.visualizedata.dev`** is the sending domain, verified in Resend (set up by the owner, 7 December 2026). Checked
  with `nslookup` the same day [V]:
  - DKIM TXT at `resend._domainkey.notify.visualizedata.dev`.
  - `send.notify.visualizedata.dev` is a CNAME to Resend's bounce host, which carries the SPF record and the MX.

  A subdomain keeps the main domain's records untouched, and any reputation damage from abuse stays off visualizedata.dev.
- **DMARC passes** under strict alignment because the DKIM signature's domain (`notify.visualizedata.dev`) equals the
  From domain; `sp=reject` on visualizedata.dev applies to it. SPF on the `send`
  subdomain doesn't need to align, since DMARC passes if either one aligns. The root SPF, the MX records and hello@
  forwarding stay as they are.
- **Replies** go to `hello@visualizedata.dev` (`Reply-To`).

## What the user does (no one else can)

1. **Resend:** done 7 December 2026, with `notify.visualizedata.dev` as the domain. Create an API key with sending access
   to that domain only.
2. **Turnstile:** create a widget for `visualizedata.dev` in the Cloudflare dashboard. The site key is public and goes in the
   repo; the secret is not.
3. **GitHub:** create an OAuth App with homepage `https://visualizedata.dev` and callback
   `https://api.visualizedata.dev/keys/github/callback`, plus a second app for staging's workers.dev callback.
4. **Secrets,** typed at wrangler's hidden prompt (`pnpm exec wrangler secret put <NAME>` in `apps/api`, plus `--env staging`):
   `RESEND_API_KEY`, `TURNSTILE_SECRET`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` and `EMAIL_PEPPER`. The pepper is a
   random value; keep a copy in a user environment variable so `keys.mjs account-for` can use it (docs/SETUP.md).
   (A `STATE_SECRET` turned out unnecessary: the state is compared with its cookie, which no other site can set.)
5. **Staging KV:** approve creating `datasites-api-keys-staging`, so keys can be tried on staging before production.

## Build

1. **`apps/api/src/signup.ts`:** the three routes, Turnstile verification, the GitHub exchange, the Resend send and the key
   issue/rotate logic. Each external call goes through a function that tests replace. The routes sit outside `/v1/` (like
   `/billing/webhook`), so they can't clash with dataset ids. Without the secrets, the routes answer 503 and the page hides
   the form, which keeps them inert like billing.
2. **`apps/web`:** a `/keys` page on visualizedata.dev in the collection's design, with the email form, the GitHub button,
   what the key does, the limits, and how to send it (`Authorization: Bearer` or `X-API-Key`). Each site's docs link to it.
   The privacy page gets a "Keys" section.
3. **"Connect an assistant":** a docs page on each site with the MCP URL and steps for Claude, VS Code and ChatGPT, and
   where a key goes.
4. **`keys.mjs`:** `account-for --email` and `list --account` for support work.
5. **Tests (vitest, Workers runtime):**
   - Turnstile failure.
   - Each limit: per address, per IP and the daily cap.
   - Rotation revokes the old key, and a pro account stays pro.
   - The email body holds the key and the response doesn't.
   - GitHub `state` mismatch, a replayed code, and the callback page sending `no-store`.
   - Missing secrets give 503.
6. **`scripts/verify/keys-signup.mjs`:**
   - Staging: the GitHub path end to end is a manual check by the user.
   - Locally (no email sent): status, the GitHub redirect and its state cookie, a forged callback, address checks, the
     preflight, and that a failed send leaves no key.
   - With `--staging <url>`: the same, then a send to Resend's test inbox `delivered@resend.dev` and a check in the staging
     KV that its account holds one active key. Whether an emailed key works is checked by the owner signing up with their
     own address (G3).
   - Negative control: with the failed-send cleanup removed, it fails ("a failed send left a key behind").

## Gates (for the build)

- G1: typecheck and all Workers tests pass, including the signup tests.
- G2: the tests cover every limit, rotation, and that the key is never in the email path's HTTP response.
- G3: on staging, an emailed key authenticates against the API (`X-Plan: free`) and the MCP server.
- G4: `nslookup` shows Resend's DKIM, SPF and MX records, and Resend reports the domain verified.
- G5: the user signs in with GitHub on staging and the shown key works (manual).
- G6: production passes the same check after deploy; the privacy page and docs describe the new flow.

## Open points

- **Whether to keep addresses after all,** for change notices. Default: no.
- **The daily cap of 80,** and whether GitHub sign-ins also need one. Default: no, because they send no mail.
- **ChatGPT OAuth (decision 4)** would reuse these accounts: the OAuth sign-in page would offer the same two ways in.
