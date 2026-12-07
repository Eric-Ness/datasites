// The keys page's Turnstile settings (src/routes/keys.astro, apps/api/src/signup.ts).

export const TURNSTILE_ORIGIN = "https://challenges.cloudflare.com";
export const TURNSTILE_SCRIPT = `${TURNSTILE_ORIGIN}/turnstile/v0/api.js`;

/**
 * Cloudflare's public test site key, which always passes. Builds use it until PUBLIC_TURNSTILE_SITE_KEY (the real
 * widget's site key, which is public) is set; the API's TURNSTILE_SECRET must then be the matching secret.
 */
export const TEST_SITE_KEY = "1x00000000000000000000AA";

export function turnstileSiteKey(fromEnv: string | undefined): string {
  const key = fromEnv?.trim();
  return key ? key : TEST_SITE_KEY;
}

/** The pages that load Turnstile, which alone get a CSP allowing its script and frame. */
export const TURNSTILE_PAGES = ["/keys/"];
