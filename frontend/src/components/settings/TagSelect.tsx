/**
 * TagSelect — a searchable single-tag picker for settings forms.
 *
 * Replaces a plain <select>: you can type to filter by tag name or display name,
 * press Enter to take the exact (or first) match, and pick "None" to clear it.
 *
 * The keyboard button opens the app's on-screen keyboard for touch panels with no
 * keyboard of their own. An exact tag name or display name is picked straight away;
 * anything else opens the list filtered by what was typed, so you tap the match.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { Keyboard } from 'lucide-react';
import type { Tag } from '../../types';
import { findTypedTag, searchTags, tagLabel } from '../../lib/tagSearch';
import { AlphaKeyboard } from '../widgets/TouchInput';

const MAX_VISIBLE = 50;

interface TagSelectProps {
  value: string | null;
  onChange: (tagName: string | null) => void;
  tags: Tag[];
  /** Text for the empty choice, e.g. "None". */
  noneLabel?: string;
  /** Accessible name for the field. */
  label?: string;
  className?: string;
}

export function TagSelect({ value, onChange, tags, noneLabel = 'None', label, className = '' }: TagSelectProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [keyboardOpen, setKeyboardOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const selected = value ? tags.find(t => t.name === value) : undefined;
  const results = useMemo(() => searchTags(tags, query), [tags, query]);
  const shown = results.slice(0, MAX_VISIBLE);

  const pick = (tagName: string | null) => {
    onChange(tagName);
    setQuery('');
    setOpen(false);
  };

  // The list can be opened from the on-screen keyboard with the input unfocused,
  // so close it on a tap anywhere outside this field too.
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent | TouchEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('touchstart', onDown);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('touchstart', onDown);
    };
  }, [open]);

  const handleKeyboardSubmit = (typed: string) => {
    setKeyboardOpen(false);
    const match = findTypedTag(tags, typed);
    if (match) {
      pick(match.name);
    } else {
      setQuery(typed);
      setOpen(true);
    }
  };

  const closedText = selected ? tagLabel(selected) : value || '';

  return (
    <div ref={containerRef} className="relative">
      <div className="flex items-stretch gap-1">
        <input
          type="text"
          role="combobox"
          aria-label={label}
          aria-expanded={open}
          aria-autocomplete="list"
          value={open ? query : closedText}
          placeholder={open ? 'Type a tag name or display name…' : noneLabel}
          onFocus={() => { setQuery(''); setOpen(true); }}
          onChange={e => { setQuery(e.target.value); setOpen(true); }}
          onBlur={() => setTimeout(() => setOpen(false), 150)}
          onKeyDown={e => {
            if (e.key === 'Enter') {
              e.preventDefault();
              const match = findTypedTag(tags, query) ?? (query.trim() ? results[0] : undefined);
              if (match) pick(match.name);
            } else if (e.key === 'Escape') {
              setOpen(false);
              e.currentTarget.blur();
            }
          }}
          className={`flex-1 min-w-0 ${className}`}
        />
        <button
          type="button"
          aria-label={label ? `On-screen keyboard for ${label}` : 'On-screen keyboard'}
          title="On-screen keyboard"
          onClick={() => { setOpen(false); setKeyboardOpen(true); }}
          className="shrink-0 min-w-[48px] min-h-[48px] flex items-center justify-center rounded-md bg-slate-700 border border-slate-600 text-slate-300 hover:bg-slate-600 active:scale-95"
        >
          <Keyboard size={20} />
        </button>
      </div>
      {keyboardOpen && (
        <AlphaKeyboard
          value={query}
          title={label}
          onSubmit={handleKeyboardSubmit}
          onClose={() => setKeyboardOpen(false)}
        />
      )}
      {!open && selected?.display_name && (
        <div className="text-[11px] text-slate-500 font-mono mt-0.5 px-1">{selected.name}</div>
      )}
      {open && (
        <ul
          role="listbox"
          className="absolute z-50 top-full left-0 right-0 mt-1 bg-slate-800 border border-slate-600 rounded-md shadow-lg max-h-64 overflow-y-auto"
        >
          <li
            role="option"
            aria-selected={!value}
            onMouseDown={e => { e.preventDefault(); pick(null); }}
            className="px-3 py-2 text-sm text-slate-400 italic cursor-pointer hover:bg-slate-700"
          >
            {noneLabel}
          </li>
          {shown.map(t => (
            <li
              key={t.id}
              role="option"
              aria-selected={t.name === value}
              onMouseDown={e => { e.preventDefault(); pick(t.name); }}
              className={`px-3 py-2 cursor-pointer hover:bg-slate-700 ${t.name === value ? 'bg-slate-700' : ''}`}
            >
              <div className={`text-sm ${t.name === value ? 'text-blue-400' : 'text-slate-200'}`}>{tagLabel(t)}</div>
              {t.display_name && <div className="text-[11px] text-slate-500 font-mono truncate">{t.name}</div>}
            </li>
          ))}
          {results.length === 0 && (
            <li className="px-3 py-2 text-sm text-slate-500">No matching tags</li>
          )}
          {results.length > MAX_VISIBLE && (
            <li className="px-3 py-2 text-[11px] text-slate-500 text-center">
              {results.length - MAX_VISIBLE} more, type to narrow the list
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
