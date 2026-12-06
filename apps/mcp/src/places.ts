// Place names and place search, with the shared geo registry. Datasets name counties without their state (three
// different "Cook County"), so a county is shown and searched with its state; state partitions such as EJScreen's
// "CA" are searchable by the state's name.
import { location, type Location } from "@datasites/geo";

function geo(id: string): Location | undefined {
  return location(id) ?? (/^[A-Za-z]{2}$/.test(id) ? location(`us-${id.toLowerCase()}`) : undefined);
}

/** A place's display name: the dataset's name, or the registry's, plus the state for a county. */
export function placeName(id: string, name?: string | null): string {
  const loc = geo(id);
  const base = name && name !== id ? name : (loc?.name ?? id);
  if (loc?.level === "us-county" && loc.parent) {
    const state = location(loc.parent);
    if (state && !base.includes(state.name)) return `${base}, ${state.name}`;
  }
  return base;
}

function searchText(id: string, name?: string | null): string {
  const loc = geo(id);
  const parts = [id, placeName(id, name)];
  if (loc?.level === "us-state") parts.push(loc.name, loc.usps ?? "");
  if (loc?.level === "us-county" && loc.parent) {
    const state = location(loc.parent);
    if (state) parts.push(state.usps ?? "");
  }
  return parts.join(" ").toLowerCase();
}

const has = (text: string, word: string) =>
  word.length <= 3 ? new RegExp(`(^|[^a-z0-9])${word}($|[^a-z0-9])`).test(text) : text.includes(word);

/**
 * The places that match a query: an exact id first; otherwise those containing every word; failing that, those
 * containing the most words (exact = false), so "Cook Illinois" finds Cook County, Illinois and a misspelled
 * second word still finds something.
 */
export function findPlaces(ids: readonly string[], names: ReadonlyMap<string, string>, query: string): { ids: string[]; exact: boolean } {
  const q = query.trim().toLowerCase();
  const direct = ids.find((id) => id.toLowerCase() === q);
  if (direct) return { ids: [direct], exact: true };
  const words = q.match(/[a-z0-9]+/g) ?? [];
  if (words.length === 0) return { ids: [...ids], exact: true };
  const scored = ids.map((id) => {
    const text = searchText(id, names.get(id));
    return { id, score: words.filter((w) => has(text, w)).length };
  });
  const full = scored.filter((s) => s.score === words.length).map((s) => s.id);
  if (full.length) return { ids: full, exact: true };
  const best = Math.max(0, ...scored.map((s) => s.score));
  return { ids: best > 0 ? scored.filter((s) => s.score === best).map((s) => s.id) : [], exact: false };
}
