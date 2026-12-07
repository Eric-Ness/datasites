// Secrets set with `wrangler secret put` are not in wrangler.jsonc, so `wrangler types` can't see them.
interface Env {
  /** tickharbor ping URL (https://ping.tickharbor.net/<uuid>) for the freshness check. Optional. */
  HEALTHCHECK_URL?: string;
  /** Stripe secret key (sk_live_... or rk_live_... with meter-event write access). Without it, no usage is reported. */
  STRIPE_SECRET_KEY?: string;
  /** Signing secret of the Stripe webhook endpoint (whsec_...). Without it, POST /billing/webhook answers 404. */
  STRIPE_WEBHOOK_SECRET?: string;
  // Self-serve keys (signup.ts). Each route answers 503 until its secrets are set.
  /** Resend API key (re_...) with sending access for visualizedata.dev. Email sign-up needs it. */
  RESEND_API_KEY?: string;
  /** Secret key of the Turnstile widget on visualizedata.dev/keys/. Email sign-up needs it. */
  TURNSTILE_SECRET?: string;
  /** A long random value that turns an address into its account id. Changing it orphans every email account. */
  EMAIL_PEPPER?: string;
  /** The GitHub OAuth App's client id and secret. GitHub sign-in needs both. */
  GITHUB_CLIENT_ID?: string;
  GITHUB_CLIENT_SECRET?: string;
}
