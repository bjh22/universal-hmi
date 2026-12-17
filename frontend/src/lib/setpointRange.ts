import type { Tag } from '../types';

// Job setpoints must stay inside their tag's min_value/max_value (issue #201).
// The backend runs the same check on save and before a download.

type RangedTag = Pick<Tag, 'name' | 'display_name' | 'min_value' | 'max_value' | 'engineering_units'>;

function fmt(n: number): string {
  return String(Number(n.toPrecision(6)));
}

/** The setpoint as a number, or null when it isn't one (bool, text, blank). */
export function numericSetpoint(value: unknown): number | null {
  if (typeof value === 'boolean') return null;
  if (typeof value === 'number') return Number.isFinite(value) ? value : null;
  if (typeof value === 'string' && value.trim() !== '') {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

/** "50 to 250 °C", "at least 0", "at most 10", or null when the tag has no limits. */
export function tagRangeText(tag: RangedTag | undefined): string | null {
  if (!tag) return null;
  const lo = tag.min_value ?? null;
  const hi = tag.max_value ?? null;
  let text: string;
  if (lo !== null && hi !== null) text = `${fmt(lo)} to ${fmt(hi)}`;
  else if (lo !== null) text = `at least ${fmt(lo)}`;
  else if (hi !== null) text = `at most ${fmt(hi)}`;
  else return null;
  return tag.engineering_units ? `${text} ${tag.engineering_units}` : text;
}

/** True when the value is a number outside the tag's limits. */
export function isOutOfRange(tag: RangedTag | undefined, value: unknown): boolean {
  if (!tag) return false;
  const n = numericSetpoint(value);
  if (n === null) return false;
  const lo = tag.min_value ?? null;
  const hi = tag.max_value ?? null;
  return (lo !== null && n < lo) || (hi !== null && n > hi);
}

/** One message per setpoint outside its tag's limits. */
export function findOutOfRangeSetpoints(setpoints: Record<string, unknown>, tags: RangedTag[]): string[] {
  const tagMap = new Map(tags.map(t => [t.name, t]));
  const errors: string[] = [];
  for (const [name, value] of Object.entries(setpoints)) {
    const tag = tagMap.get(name);
    if (!isOutOfRange(tag, value)) continue;
    errors.push(`${tag!.display_name || name} = ${fmt(numericSetpoint(value)!)} is outside its range (${tagRangeText(tag)})`);
  }
  return errors;
}
