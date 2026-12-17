/**
 * Default color for a new tag label (#200).
 *
 * Picks the palette color that the fewest existing labels use. When several
 * are tied, it takes the one that looks most different from the colors already
 * in use (custom colors included), so new labels are easy to tell apart.
 * Remaining ties go to palette order.
 */

function hexToRgb(hex: string): [number, number, number] | null {
  const m = /^#?([0-9a-f]{6}|[0-9a-f]{3})$/i.exec(hex.trim());
  if (!m) return null;
  let h = m[1];
  if (h.length === 3) h = h.split('').map(c => c + c).join('');
  const n = parseInt(h, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

/** Perceptual-ish distance between two colors ("redmean" weighted RGB). */
export function colorDistance(a: string, b: string): number {
  const ca = hexToRgb(a);
  const cb = hexToRgb(b);
  if (!ca || !cb) return Infinity;
  const rMean = (ca[0] + cb[0]) / 2;
  const dr = ca[0] - cb[0];
  const dg = ca[1] - cb[1];
  const db = ca[2] - cb[2];
  return Math.sqrt((2 + rMean / 256) * dr * dr + 4 * dg * dg + (2 + (255 - rMean) / 256) * db * db);
}

export function pickLabelColor(palette: readonly string[], usedColors: readonly (string | null | undefined)[]): string {
  const used = usedColors.filter((c): c is string => !!c && hexToRgb(c) != null).map(c => c.toLowerCase());
  const counts = new Map<string, number>();
  for (const c of used) counts.set(c, (counts.get(c) ?? 0) + 1);

  let best = palette[0];
  let bestCount = Infinity;
  let bestDistance = -1;
  for (const color of palette) {
    const count = counts.get(color.toLowerCase()) ?? 0;
    const distance = used.length ? Math.min(...used.map(u => colorDistance(color, u))) : 0;
    if (count < bestCount || (count === bestCount && distance > bestDistance)) {
      best = color;
      bestCount = count;
      bestDistance = distance;
    }
  }
  return best;
}
