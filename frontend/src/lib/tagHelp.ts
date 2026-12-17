import type { Tag } from '../types';

/**
 * Help text for a tag: the tag's description from the tag database, the same
 * text the dashboard's help (info) icons show. Null when the tag has none.
 */
export function tagHelpText(tag: Pick<Tag, 'description'> | null | undefined): string | null {
  const text = tag?.description?.trim();
  return text ? text : null;
}
