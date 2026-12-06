// The two Node features the tests use to load fixtures. Vitest runs them in Node, but the package's types are the
// Workers runtime's, which Node's own type definitions would clash with.
declare module "node:fs" {
  export function readFileSync(path: URL | string): Uint8Array;
  export function readFileSync(path: URL | string, encoding: "utf8"): string;
}
interface ImportMeta {
  readonly url: string;
}
