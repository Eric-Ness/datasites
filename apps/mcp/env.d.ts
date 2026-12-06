// This Worker reuses the API's code, so it shares the API's Env (../api/worker-configuration.d.ts) and adds its own
// bindings here. The API bindings it doesn't have (STRIPE_*, RL_ANON) are never read by the code it imports.
interface Env {
  /** Keyless callers, per IP address: 120 tool calls a minute. */
  MCP_ANON: RateLimit;
  /** Keyless callers from a shared vendor range (Claude's connectors), all together: 300 tool calls a minute. */
  MCP_SHARED: RateLimit;
  /** Overrides where data links point (links then get ?site=<id>). Unset in production and on staging. */
  API_BASE?: string;
}
