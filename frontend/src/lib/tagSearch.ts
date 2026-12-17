import type { Tag } from '../types';

/** The name people see for a tag: its display name, or the tag name if it has none. */
export function tagLabel(tag: Pick<Tag, 'name' | 'display_name'>): string {
  return tag.display_name || tag.name;
}

/**
 * Tags whose tag name or display name contains the query (case-insensitive).
 * Exact matches come first, then names that start with the query, then the rest,
 * each group sorted by the name people see. An empty query returns every tag.
 */
export function searchTags<T extends Pick<Tag, 'name' | 'display_name'>>(tags: T[], query: string): T[] {
  const q = query.trim().toLowerCase();
  const rank = (t: T): number => {
    if (!q) return 2;
    const name = t.name.toLowerCase();
    const display = (t.display_name || '').toLowerCase();
    if (name === q || display === q) return 0;
    if (name.startsWith(q) || display.startsWith(q)) return 1;
    if (name.includes(q) || display.includes(q)) return 2;
    return -1;
  };
  return tags
    .map(t => ({ t, r: rank(t) }))
    .filter(x => x.r >= 0)
    .sort((a, b) => a.r - b.r || tagLabel(a.t).localeCompare(tagLabel(b.t)))
    .map(x => x.t);
}

/** The tag whose tag name or display name is exactly what was typed (case-insensitive). */
export function findTypedTag<T extends Pick<Tag, 'name' | 'display_name'>>(tags: T[], typed: string): T | undefined {
  const q = typed.trim().toLowerCase();
  if (!q) return undefined;
  return tags.find(t => t.name.toLowerCase() === q) ?? tags.find(t => (t.display_name || '').toLowerCase() === q);
}
