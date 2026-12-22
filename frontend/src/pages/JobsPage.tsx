import { useEffect, useState, useCallback, useMemo } from 'react';
import { ClipboardList, Download, Plus, Trash2, Edit, Copy, Upload, Save, X, Search, History, Shield, ChevronDown, ChevronRight, Tag as TagIcon, ArrowLeft } from 'lucide-react';
import { api } from '../lib/api';
import { getTagDisplayName, buildTagDisplayNameMap } from '../lib/tagDisplayName';
import { isTagVisible, withJobValues } from '../lib/tagVisibility';
import { findOutOfRangeSetpoints, isOutOfRange, tagRangeText } from '../lib/setpointRange';
import type { TagVisibilityMap } from '../lib/tagVisibility';
import { NumericKeypad, AlphaKeyboard } from '../components/widgets/TouchInput';
import { TouchTextInput } from '../components/widgets/TouchTextInput';
import { InlineInfoButton } from '../components/widgets/InfoButton';
import { tagHelpText } from '../lib/tagHelp';
import type { JobData, JobHistoryEntry, Tag, TagValue, UserData } from '../types';

interface Props {
  user: UserData | null;
  tagVisibilityMap?: TagVisibilityMap;
  tagValues?: Record<string, TagValue>;
}

const inputCls = 'w-full bg-slate-700 border border-slate-600 rounded-md px-3 py-3 text-sm text-white outline-none focus:border-blue-500 min-h-[48px]';

// ─── Custom Confirm Dialog ───
function ConfirmDialog({ title, message, confirmLabel, cancelLabel, variant, onConfirm, onCancel }: {
  title: string;
  message: string;
  confirmLabel?: string;
  cancelLabel?: string;
  variant?: 'danger' | 'success' | 'default';
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const confirmColors = variant === 'danger'
    ? 'bg-red-600 hover:bg-red-700 text-white'
    : variant === 'success'
      ? 'bg-green-600 hover:bg-green-700 text-white'
      : 'bg-[var(--hmi-accent)] hover:bg-[var(--hmi-accent-dark)] text-white';

  return (
    <div className="fixed inset-0 bg-black/60 flex items-end sm:items-center justify-center z-50" onClick={onCancel}>
      <div className="bg-slate-800 rounded-t-2xl sm:rounded-xl border border-slate-700 w-full sm:max-w-md p-6" onClick={e => e.stopPropagation()}>
        <h2 className="text-lg font-bold text-slate-100 mb-3">{title}</h2>
        <div className="text-base text-slate-300 whitespace-pre-wrap mb-6 max-h-[50vh] overflow-y-auto">{message}</div>
        <div className="flex flex-col gap-3">
          <button
            onClick={onConfirm}
            className={`w-full py-4 min-h-[56px] rounded-lg text-base font-medium active:scale-95 transition-transform ${confirmColors}`}
          >
            {confirmLabel || 'Confirm'}
          </button>
          <button
            onClick={onCancel}
            className="w-full py-4 min-h-[56px] bg-slate-700 hover:bg-slate-600 rounded-lg text-base text-slate-300 active:scale-95 transition-transform"
          >
            {cancelLabel || 'Cancel'}
          </button>
        </div>
      </div>
    </div>
  );
}

// ─── Custom Alert Dialog (single button) ───
function AlertDialog({ title, message, variant, onClose }: {
  title: string;
  message: string;
  variant?: 'success' | 'error';
  onClose: () => void;
}) {
  const iconColor = variant === 'success' ? 'text-green-400' : variant === 'error' ? 'text-red-400' : 'text-slate-300';

  return (
    <div className="fixed inset-0 bg-black/60 flex items-end sm:items-center justify-center z-50" onClick={onClose}>
      <div className="bg-slate-800 rounded-t-2xl sm:rounded-xl border border-slate-700 w-full sm:max-w-md p-6" onClick={e => e.stopPropagation()}>
        <h2 className={`text-lg font-bold mb-3 ${iconColor}`}>{title}</h2>
        <p className="text-base text-slate-300 whitespace-pre-wrap mb-6">{message}</p>
        <button
          onClick={onClose}
          className="w-full py-4 min-h-[56px] bg-slate-700 hover:bg-slate-600 rounded-lg text-base text-slate-300 active:scale-95 transition-transform"
        >
          OK
        </button>
      </div>
    </div>
  );
}

// ─── Helper: parse a string into a typed value ───
function parseTypedValue(val: string): unknown {
  if (val === 'true') return true;
  if (val === 'false') return false;
  const num = Number(val);
  if (!isNaN(num) && val.trim() !== '') return num;
  return val;
}

// ─── Helper: format a tag value for read-only display (enum labels, decimals, units) ───
function formatTagValue(tag: Tag | undefined, value: unknown): string {
  if (value == null || value === '') return '—';
  if (tag?.enum_mapping) {
    let em: Record<string, string> = {};
    try { em = typeof tag.enum_mapping === 'string' ? JSON.parse(tag.enum_mapping) : tag.enum_mapping; } catch { /* ignore */ }
    const mapped = em[String(value)];
    if (mapped) return mapped;
  }
  const formatted = typeof value === 'number' && !Number.isInteger(value) ? value.toFixed(2) : String(value);
  if (tag?.engineering_units) return `${formatted} ${tag.engineering_units}`;
  return formatted;
}

// ─── Helper: group setpoint entries by tag label (excluding "Job Setpoint") ───
// Entries that `isVisible` rejects are left out; the rest keep their original index.
function groupEntries(
  entries: [string, unknown][],
  tags: Tag[],
  isVisible: (key: string) => boolean = () => true,
): { group: string; items: [string, unknown, number][] }[] {
  const tagMap = new Map(tags.map(t => [t.name, t]));
  const groups = new Map<string, [string, unknown, number][]>();
  entries.forEach(([key, val], idx) => {
    if (key && !isVisible(key)) return;
    const tag = tagMap.get(key);
    const labelNames = tag?.labels?.filter(l => l.name !== 'Job Setpoint').map(l => l.name).sort() || [];
    const group = labelNames.length > 0 ? labelNames.join(', ') : 'Other';
    if (!groups.has(group)) groups.set(group, []);
    groups.get(group)!.push([key, val, idx]);
  });
  return Array.from(groups.entries())
    .sort(([a], [b]) => a === 'Other' ? 1 : b === 'Other' ? -1 : a.localeCompare(b))
    .map(([group, items]) => ({ group, items }));
}

// ─── Visibility of job settings (issue #203) ───
// Tag visibility rules decide which job settings show. They are checked against
// the job's own values first (see withJobValues), then live values.
function useJobSettingVisibility(
  jobValues: Record<string, unknown>,
  tagVisibilityMap: TagVisibilityMap = {},
  tagValues: Record<string, TagValue> = {},
) {
  const effective = useMemo(() => withJobValues(tagValues, jobValues), [tagValues, jobValues]);
  return useCallback(
    (name: string) => isTagVisible(name, tagVisibilityMap, effective),
    [tagVisibilityMap, effective],
  );
}

function HiddenSettingsNote({ count }: { count: number }) {
  if (count === 0) return null;
  return (
    <p className="text-xs text-slate-500 italic">
      {count === 1 ? '1 setting is' : `${count} settings are`} hidden by tag visibility rules.
    </p>
  );
}

// ─── Setpoint Editor (structured tag picker, grouped) ───
// `tags` is the full tag list, used to look up a setting's group, name, type and
// limits (issue #196). Tag visibility rules, checked against this job's own values
// first, hide settings and keep hidden tags out of the picker (issue #203). A hidden
// setting keeps its value in the job.
export function SetpointEditor({ value, onChange, tags, tagVisibilityMap, tagValues }: {
  value: Record<string, unknown>;
  onChange: (v: Record<string, unknown>) => void;
  tags: Tag[];
  tagVisibilityMap?: TagVisibilityMap;
  tagValues?: Record<string, TagValue>;
}) {
  const entries = Object.entries(value);
  const [keypad, setKeypad] = useState<{ key: string; kind: 'numeric' | 'alpha' } | null>(null);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const tagMap = useMemo(() => new Map(tags.map(t => [t.name, t])), [tags]);

  const tagDisplayName = (name: string) => tagMap.get(name)?.display_name || name;
  const isBoolTag = (name: string) => tagMap.get(name)?.data_type === 'bool';

  const addRow = () => {
    onChange({ ...value, '': '' });
  };

  const updateKey = (_oldKey: string, newKey: string, idx: number) => {
    const newObj: Record<string, unknown> = {};
    Object.entries(value).forEach(([k, v], i) => {
      newObj[i === idx ? newKey : k] = v;
    });
    onChange(newObj);
  };

  const updateValue = (key: string, val: string) => {
    onChange({ ...value, [key]: parseTypedValue(val) });
  };

  const removeRow = (key: string) => {
    const copy = { ...value };
    delete copy[key];
    onChange(copy);
  };

  const openKeypad = (key: string) => {
    const current = value[key];
    const isNumeric = typeof current === 'number' || (typeof current === 'string' && current !== '' && !isNaN(Number(current)));
    setKeypad({ key, kind: isNumeric || current === '' ? 'numeric' : 'alpha' });
  };

  const toggleGroup = (group: string) => {
    setCollapsed(prev => {
      const next = new Set(prev);
      if (next.has(group)) next.delete(group); else next.add(group);
      return next;
    });
  };

  // Only show writable tags labeled "Job Setpoint", grouped by other labels
  const isVisible = useJobSettingVisibility(value, tagVisibilityMap, tagValues);
  const jobSetpointTags = tags.filter(t =>
    t.access_mode !== 'read' && !t.name.startsWith('$') && isVisible(t.name) &&
    t.labels?.some(l => l.name === 'Job Setpoint')
  );
  const tagGroups = useMemo(() => {
    const groups = new Map<string, Tag[]>();
    for (const t of jobSetpointTags) {
      const labelNames = t.labels?.filter(l => l.name !== 'Job Setpoint').map(l => l.name).sort() || [];
      const g = labelNames.length > 0 ? labelNames.join(', ') : 'Other';
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g)!.push(t);
    }
    return Array.from(groups.entries())
      .sort(([a], [b]) => a === 'Other' ? 1 : b === 'Other' ? -1 : a.localeCompare(b));
  }, [jobSetpointTags]);

  const grouped = groupEntries(entries, tags, isVisible);
  const hiddenCount = entries.filter(([k]) => k && !isVisible(k)).length;

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <label className="text-xs text-slate-400 font-medium">Setpoints</label>
        <button type="button" onClick={addRow} className="text-sm text-blue-400 hover:text-blue-300 min-h-[48px] px-2 active:scale-95 transition-transform">+ Add setpoint</button>
      </div>
      {entries.length === 0 && <p className="text-xs text-slate-500 italic">No setpoints defined</p>}
      <HiddenSettingsNote count={hiddenCount} />
      {grouped.map(({ group, items }) => (
        <div key={group}>
          {grouped.length > 1 && (
            <button
              type="button"
              onClick={() => toggleGroup(group)}
              className="flex items-center gap-2 w-full py-3 px-4 min-h-[48px] text-sm font-medium text-slate-400 hover:text-slate-200 active:bg-slate-700 rounded-lg cursor-pointer transition-colors"
            >
              {collapsed.has(group) ? <ChevronRight size={20} /> : <ChevronDown size={20} />}
              {group}
              <span className="text-slate-600 ml-1">({items.length})</span>
            </button>
          )}
          {!collapsed.has(group) && items.map(([key, val, idx]) => {
            const tagDef = tagMap.get(key);
            let enumMap: Record<string, string> | null = null;
            if (tagDef?.enum_mapping) {
              try { enumMap = typeof tagDef.enum_mapping === 'string' ? JSON.parse(tagDef.enum_mapping) : tagDef.enum_mapping; } catch { /* ignore */ }
            }
            const hasEnum = enumMap && Object.keys(enumMap).length > 0;
            const help = tagHelpText(tagDef);
            return (
            <div key={idx} className="flex gap-2 items-center mb-2">
              <div className="flex-1">
                <select
                  value={key}
                  onChange={e => updateKey(key, e.target.value, idx)}
                  className={inputCls}
                >
                  <option value="">Select tag…</option>
                  {tagDef && !jobSetpointTags.includes(tagDef) && (
                    <option value={tagDef.name}>{tagDef.display_name || tagDef.name}</option>
                  )}
                  {tagGroups.map(([gName, gTags]) => (
                    <optgroup key={gName} label={gName}>
                      {gTags.map(t => (
                        <option key={t.id} value={t.name}>{t.display_name || t.name}</option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </div>
              {help && <InlineInfoButton description={help} title={tagDisplayName(key)} size="touch" />}
              {isBoolTag(key) ? (
                <button
                  type="button"
                  onClick={() => onChange({ ...value, [key]: !val })}
                  className="w-24 sm:w-32 min-h-[48px] flex items-center gap-2 px-3 py-2"
                >
                  <div className={`w-10 h-5 rounded-full transition-colors relative flex-shrink-0 ${val ? 'bg-green-500' : 'bg-slate-600'}`}>
                    <span className="absolute top-0.5 w-4 h-4 bg-white rounded-full transition-transform shadow-sm"
                      style={{ left: val ? '1.25rem' : '0.125rem' }} />
                  </div>
                  <span className={`text-xs font-medium ${val ? 'text-green-400' : 'text-slate-500'}`}>
                    {val ? 'ON' : 'OFF'}
                  </span>
                </button>
              ) : hasEnum ? (
                <select
                  value={String(val ?? '')}
                  onChange={e => updateValue(key, e.target.value)}
                  className="w-24 sm:w-32 min-h-[48px] bg-slate-700 border border-slate-600 rounded-md px-3 py-2 text-sm text-white hover:border-blue-500 transition-all"
                >
                  <option value="">Select…</option>
                  {Object.entries(enumMap!).map(([k, label]) => (
                    <option key={k} value={k}>{label}</option>
                  ))}
                </select>
              ) : (() => {
                const rangeText = tagRangeText(tagDef);
                const outOfRange = isOutOfRange(tagDef, val);
                return (
                  <div className="w-24 sm:w-32 flex flex-col">
                    <button
                      type="button"
                      onClick={() => openKeypad(key)}
                      aria-invalid={outOfRange}
                      className={`w-full min-h-[48px] bg-slate-700 border rounded-md px-3 py-2 text-sm text-white text-left active:scale-95 transition-all ${outOfRange ? 'border-red-500' : 'border-slate-600 hover:border-blue-500'}`}
                    >
                      {val !== '' && val != null ? (
                        <span>{String(val)}</span>
                      ) : (
                        <span className="text-slate-500">Tap to set</span>
                      )}
                    </button>
                    {rangeText && (
                      <span className={`text-[11px] mt-0.5 px-1 ${outOfRange ? 'text-red-400' : 'text-slate-500'}`}>
                        {outOfRange ? 'Out of range: ' : ''}{rangeText}
                      </span>
                    )}
                  </div>
                );
              })()}
              <button type="button" onClick={() => removeRow(key)} className="p-2 min-h-[48px] min-w-[48px] flex items-center justify-center text-slate-500 hover:text-red-400 active:scale-95 transition-transform">
                <X size={18} />
              </button>
            </div>
            );
          })}
        </div>
      ))}
      {keypad?.kind === 'numeric' && (
        <NumericKeypad
          value={String(value[keypad.key] ?? '')}
          title={tagDisplayName(keypad.key) || 'Setpoint Value'}
          units={tagMap.get(keypad.key)?.engineering_units ?? undefined}
          min={tagMap.get(keypad.key)?.min_value ?? undefined}
          max={tagMap.get(keypad.key)?.max_value ?? undefined}
          onSubmit={val => { updateValue(keypad.key, val); setKeypad(null); }}
          onClose={() => setKeypad(null)}
        />
      )}
      {keypad?.kind === 'alpha' && (
        <AlphaKeyboard
          value={String(value[keypad.key] ?? '')}
          title={tagDisplayName(keypad.key) || 'Setpoint Value'}
          onSubmit={val => { updateValue(keypad.key, val); setKeypad(null); }}
          onClose={() => setKeypad(null)}
        />
      )}
    </div>
  );
}

// ─── Read-only Setpoint Display (grouped, collapsible) ───
export function JobSetpointDisplay({ setpoints, tags, tagVisibilityMap, tagValues }: {
  setpoints: string | null;
  tags: Tag[];
  tagVisibilityMap?: TagVisibilityMap;
  tagValues?: Record<string, TagValue>;
}) {
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const sp = useMemo<Record<string, unknown>>(() => {
    try { return JSON.parse(setpoints || '{}'); } catch { return {}; /* ignore malformed */ }
  }, [setpoints]);
  const isVisible = useJobSettingVisibility(sp, tagVisibilityMap, tagValues);
  const entries = Object.entries(sp);
  if (entries.length === 0) return <p className="text-xs text-slate-500 italic mb-3">No setpoints</p>;
  const grouped = groupEntries(entries, tags, isVisible);
  const hiddenCount = entries.filter(([k]) => k && !isVisible(k)).length;

  const toggleGroup = (group: string) => {
    setCollapsed(prev => {
      const next = new Set(prev);
      if (next.has(group)) next.delete(group); else next.add(group);
      return next;
    });
  };

  return (
    <div className="space-y-2 mb-3">
      <HiddenSettingsNote count={hiddenCount} />
      {grouped.map(({ group, items }) => (
        <div key={group}>
          {grouped.length > 1 && (
            <button
              onClick={() => toggleGroup(group)}
              className="flex items-center gap-2 w-full py-3 px-4 min-h-[48px] text-sm font-medium text-slate-400 hover:text-slate-200 active:bg-slate-700 rounded-lg cursor-pointer transition-colors"
            >
              {collapsed.has(group) ? <ChevronRight size={20} /> : <ChevronDown size={20} />}
              {group}
              <span className="text-slate-600 ml-1">({items.length})</span>
            </button>
          )}
          {!collapsed.has(group) && (
            <div className="bg-slate-900 rounded-lg border border-slate-700 overflow-hidden">
              <table className="w-full text-base">
                <tbody>
                  {items.map(([k, v]) => {
                    const tag = tags.find(t => t.name === k);
                    const isBool = tag?.data_type === 'bool';
                    const help = tagHelpText(tag);
                    return (
                      <tr key={k} className="border-b border-slate-700/50">
                        <td className="px-4 py-0 text-slate-300 text-base">
                          <span className="inline-flex items-center gap-1 min-h-[48px]">
                            {getTagDisplayName(k, tags)}
                            {help && <InlineInfoButton description={help} title={getTagDisplayName(k, tags)} size="touch" />}
                          </span>
                        </td>
                        <td className="px-4 py-3 text-right text-base">
                          {isBool ? (
                            <span className={`font-medium ${v ? 'text-green-400' : 'text-slate-500'}`}>
                              {v ? 'ON' : 'OFF'}
                            </span>
                          ) : isOutOfRange(tag, v) ? (
                            <span className="text-red-400" title={`Outside its range (${tagRangeText(tag)})`}>
                              {formatTagValue(tag, v)}
                              <span className="block text-xs">Out of range: {tagRangeText(tag)}</span>
                            </span>
                          ) : (
                            <span className="text-slate-200">{formatTagValue(tag, v)}</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      ))}
    </div>
  );
}

// ─── Download Conditions Editor ───
function ConditionsEditor({ value, onChange, tags }: {
  value: { guards: { tag: string; value: unknown }[] };
  onChange: (v: { guards: { tag: string; value: unknown }[] }) => void;
  tags: Tag[];
}) {
  const guards = value.guards || [];
  const [keypad, setKeypad] = useState<{ idx: number; kind: 'numeric' | 'alpha' } | null>(null);

  const tagDisplayName = (name: string) => {
    const t = tags.find(t => t.name === name);
    return t?.display_name || name;
  };

  const addGuard = () => {
    onChange({ guards: [...guards, { tag: '', value: '' }] });
  };

  const updateGuard = (idx: number, field: 'tag' | 'value', val: string) => {
    const updated = guards.map((g, i) => {
      if (i !== idx) return g;
      if (field === 'tag') return { ...g, tag: val };
      return { ...g, value: parseTypedValue(val) };
    });
    onChange({ guards: updated });
  };

  const removeGuard = (idx: number) => {
    onChange({ guards: guards.filter((_, i) => i !== idx) });
  };

  const openKeypad = (idx: number) => {
    const current = guards[idx].value;
    const isNumeric = typeof current === 'number' || (typeof current === 'string' && current !== '' && !isNaN(Number(current)));
    setKeypad({ idx, kind: isNumeric || current === '' ? 'numeric' : 'alpha' });
  };

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <label className="text-xs text-slate-400 font-medium">Download Conditions</label>
        <button type="button" onClick={addGuard} className="text-sm text-blue-400 hover:text-blue-300 min-h-[48px] px-2 active:scale-95 transition-transform">+ Add guard</button>
      </div>
      <p className="text-[10px] text-slate-500">Tag must equal value before download is allowed</p>
      {guards.length === 0 && <p className="text-xs text-slate-500 italic">No conditions (always allowed)</p>}
      {guards.map((g, idx) => (
        <div key={idx} className="flex gap-2 items-center">
          <div className="flex-1">
            <select
              value={g.tag}
              onChange={e => updateGuard(idx, 'tag', e.target.value)}
              className={inputCls}
            >
              <option value="">Select tag…</option>
              {tags.filter(t => !t.name.startsWith('$')).map(t => (
                <option key={t.id} value={t.name}>{t.display_name || t.name}</option>
              ))}
            </select>
          </div>
          <span className="text-sm text-slate-500">=</span>
          <button
            type="button"
            onClick={() => openKeypad(idx)}
            className="w-28 min-h-[48px] bg-slate-700 border border-slate-600 rounded-md px-3 py-2 text-sm text-white text-left hover:border-blue-500 active:scale-95 transition-all"
          >
            {g.value !== '' && g.value != null ? (
              <span>{String(g.value)}</span>
            ) : (
              <span className="text-slate-500">Tap to set</span>
            )}
          </button>
          <button type="button" onClick={() => removeGuard(idx)} className="p-2 min-h-[48px] min-w-[48px] flex items-center justify-center text-slate-500 hover:text-red-400 active:scale-95 transition-transform">
            <X size={18} />
          </button>
        </div>
      ))}
      {keypad?.kind === 'numeric' && (
        <NumericKeypad
          value={String(guards[keypad.idx].value ?? '')}
          title={tagDisplayName(guards[keypad.idx].tag) || 'Guard Value'}
          onSubmit={val => { updateGuard(keypad.idx, 'value', val); setKeypad(null); }}
          onClose={() => setKeypad(null)}
        />
      )}
      {keypad?.kind === 'alpha' && (
        <AlphaKeyboard
          value={String(guards[keypad.idx].value ?? '')}
          title={tagDisplayName(guards[keypad.idx].tag) || 'Guard Value'}
          onSubmit={val => { updateGuard(keypad.idx, 'value', val); setKeypad(null); }}
          onClose={() => setKeypad(null)}
        />
      )}
    </div>
  );
}

// ─── Version History Dialog ───
function HistoryDialog({ jobId, jobName, onRestore, onClose }: {
  jobId: number;
  jobName: string;
  onRestore: (setpoints: string) => void;
  onClose: () => void;
}) {
  const [history, setHistory] = useState<JobHistoryEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [expanded, setExpanded] = useState<number | null>(null);

  useEffect(() => {
    api.getJobHistory(jobId)
      .then(h => { setHistory(h); setLoading(false); })
      .catch(() => setLoading(false));
  }, [jobId]);

  return (
    <div className="fixed inset-0 bg-black/60 flex items-end sm:items-center justify-center z-50" onClick={onClose}>
      <div className="bg-slate-800 rounded-t-2xl sm:rounded-xl border border-slate-700 w-full sm:max-w-2xl max-h-[80vh] overflow-y-auto p-6" onClick={e => e.stopPropagation()}>
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-lg font-semibold text-slate-100">Version History: {jobName}</h2>
          <button onClick={onClose} className="p-2 min-h-[48px] min-w-[48px] flex items-center justify-center text-slate-400 hover:text-white active:scale-95 transition-transform"><X size={22} /></button>
        </div>
        {loading && <p className="text-slate-400 text-sm py-4 text-center">Loading...</p>}
        {!loading && history.length === 0 && (
          <p className="text-slate-500 text-sm py-4 text-center">No previous versions</p>
        )}
        <div className="space-y-2">
          {history.map(h => (
            <div key={h.id} className="bg-slate-900 rounded-lg border border-slate-700">
              <button
                onClick={() => setExpanded(expanded === h.id ? null : h.id)}
                className="w-full flex items-center gap-3 px-4 py-3 min-h-[48px] text-left active:scale-[0.98] transition-transform"
              >
                {expanded === h.id ? <ChevronDown size={16} className="text-slate-400" /> : <ChevronRight size={16} className="text-slate-400" />}
                <span className="text-sm text-slate-200 font-medium">v{h.version}</span>
                <span className="text-xs text-slate-500">{h.job_name}</span>
                <span className="text-xs text-slate-500 ml-auto">{h.changed_by || 'unknown'} &middot; {new Date(h.changed_at).toLocaleString()}</span>
              </button>
              {expanded === h.id && (
                <div className="px-4 pb-3 border-t border-slate-700 pt-2">
                  <pre className="text-xs text-slate-400 bg-slate-950 rounded p-2 max-h-48 overflow-auto mb-2">
                    {(() => { try { return JSON.stringify(JSON.parse(h.setpoints || '{}'), null, 2); } catch { return h.setpoints || '{}'; } })()}
                  </pre>
                  <button
                    onClick={() => { onRestore(h.setpoints); onClose(); }}
                    className="px-4 py-3 min-h-[48px] bg-[var(--hmi-accent)] hover:bg-[var(--hmi-accent-dark)] text-white rounded-lg text-sm active:scale-95 transition-transform"
                  >
                    Restore this version
                  </button>
                </div>
              )}
            </div>
          ))}
        </div>
        <div className="flex justify-end mt-4">
          <button onClick={onClose} className="px-5 py-3 min-h-[48px] bg-slate-700 rounded-lg text-sm text-slate-300 active:scale-95 transition-transform">Close</button>
        </div>
      </div>
    </div>
  );
}

// ─── Capture from Machine Dialog ───
function UploadDialog({ tags, onClose, onUploaded }: {
  tags: Tag[];
  onClose: () => void;
  onUploaded: () => void;
}) {
  const [name, setName] = useState('');
  const [selectedTags, setSelectedTags] = useState<Set<string>>(new Set());
  const [tagSearch, setTagSearch] = useState('');
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);

  const writableTags = useMemo(() =>
    tags.filter(t => t.access_mode !== 'read' && !t.name.startsWith('$')),
    [tags]
  );

  // Auto-select tags labeled "Job Setpoint" on open
  useEffect(() => {
    const jobSetpointNames = new Set(
      writableTags
        .filter(t => t.labels?.some(l => l.name === 'Job Setpoint'))
        .map(t => t.name)
    );
    if (jobSetpointNames.size > 0) {
      setSelectedTags(jobSetpointNames);
    }
  }, [writableTags]);

  const filteredTags = useMemo(() => {
    if (!tagSearch) return writableTags;
    const q = tagSearch.toLowerCase();
    return writableTags.filter(t => t.name.toLowerCase().includes(q) || (t.display_name || '').toLowerCase().includes(q) || (t.labels || []).some(l => l.name.toLowerCase().includes(q)));
  }, [writableTags, tagSearch]);

  const toggleAll = () => {
    if (selectedTags.size === filteredTags.length) {
      setSelectedTags(new Set());
    } else {
      setSelectedTags(new Set(filteredTags.map(t => t.name)));
    }
  };

  const handleUpload = async () => {
    if (!name.trim() || selectedTags.size === 0) return;
    setUploading(true);
    setUploadError(null);
    try {
      await api.uploadJobFromMachine(name, Array.from(selectedTags));
      onUploaded();
      onClose();
    } catch (err: unknown) {
      setUploadError(err instanceof Error ? err.message : String(err));
    } finally {
      setUploading(false);
    }
  };

  return (
    <div className="fixed inset-0 bg-black/60 flex items-end sm:items-center justify-center z-50" onClick={onClose}>
      <div className="bg-slate-800 rounded-t-2xl sm:rounded-xl border border-slate-700 w-full sm:max-w-lg max-h-[80vh] overflow-y-auto p-6" onClick={e => e.stopPropagation()}>
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-lg font-semibold text-slate-100">Capture from Machine</h2>
          <button onClick={onClose} className="p-2 min-h-[48px] min-w-[48px] flex items-center justify-center text-slate-400 hover:text-white active:scale-95 transition-transform"><X size={22} /></button>
        </div>
        <div className="space-y-3">
          <div>
            <label className="text-sm text-slate-400">Job Name *</label>
            <TouchTextInput value={name} onChange={setName} className={inputCls + ' mt-1'} placeholder="e.g. Current Setup" title="Job Name" />
          </div>
          <div>
            <div className="flex items-center justify-between mb-1">
              <label className="text-sm text-slate-400">Select tags to capture ({selectedTags.size} selected)</label>
              <button type="button" onClick={toggleAll} className="text-sm text-blue-400 hover:text-blue-300 min-h-[48px] px-2 active:scale-95 transition-transform">
                {selectedTags.size === filteredTags.length ? 'Deselect all' : 'Select all'}
              </button>
            </div>
            <div className="relative mb-2">
              <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-500" />
              <TouchTextInput
                value={tagSearch}
                onChange={setTagSearch}
                placeholder="Filter tags..."
                title="Filter Tags"
                className="w-full bg-slate-700 border border-slate-600 rounded-md pl-8 pr-3 py-3 text-sm text-white min-h-[48px]"
              />
            </div>
            <div className="max-h-60 overflow-auto bg-slate-900 rounded-lg border border-slate-700 p-2 space-y-0.5">
              {filteredTags.map(t => (
                <label key={t.id} className="flex items-center gap-3 px-3 py-2.5 rounded hover:bg-slate-800 cursor-pointer text-sm min-h-[48px] active:bg-slate-700 transition-colors select-none">
                  <input
                    type="checkbox"
                    checked={selectedTags.has(t.name)}
                    onChange={() => {
                      const next = new Set(selectedTags);
                      if (next.has(t.name)) { next.delete(t.name); } else { next.add(t.name); }
                      setSelectedTags(next);
                    }}
                    className="accent-blue-500 w-5 h-5"
                  />
                  <span className="text-slate-300">{t.display_name || t.name}</span>
                  {t.labels?.map(l => (
                    <span key={l.id} className="px-1.5 py-0.5 rounded text-[10px] font-medium" style={{ backgroundColor: (l.color || '#6b7280') + '20', color: l.color || '#6b7280' }}>{l.name}</span>
                  ))}
                  {t.engineering_units && <span className="text-slate-600 ml-auto">{t.engineering_units}</span>}
                </label>
              ))}
              {filteredTags.length === 0 && <p className="text-slate-600 text-center py-2">No writable tags found</p>}
            </div>
          </div>
          {uploadError && (
            <div className="bg-red-600/20 border border-red-600/30 rounded-lg px-4 py-3 text-sm text-red-400">{uploadError}</div>
          )}
          <div className="flex justify-end gap-3 pt-2">
            <button onClick={onClose} className="px-5 py-3 min-h-[48px] bg-slate-700 rounded-lg text-sm text-slate-300 active:scale-95 transition-transform">Cancel</button>
            <button
              onClick={handleUpload}
              disabled={uploading || !name.trim() || selectedTags.size === 0}
              className="px-5 py-3 min-h-[48px] bg-green-600 hover:bg-green-700 disabled:opacity-50 rounded-lg text-sm text-white active:scale-95 transition-transform"
            >
              {uploading ? 'Capturing...' : 'Capture'}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

// ─── Main JobsPage ───
export function JobsPage({ user, tagVisibilityMap = {}, tagValues = {} }: Props) {
  const [jobs, setJobs] = useState<JobData[]>([]);
  const [tags, setTags] = useState<Tag[]>([]);
  const [selectedJob, setSelectedJob] = useState<JobData | null>(null);
  const [showCreate, setShowCreate] = useState(false);
  const [showUpload, setShowUpload] = useState(false);
  const [showHistory, setShowHistory] = useState(false);
  const [newName, setNewName] = useState('');
  const [newDescription, setNewDescription] = useState('');
  const [editMode, setEditMode] = useState(false);
  const [editSetpoints, setEditSetpoints] = useState<Record<string, unknown>>({});
  const [editName, setEditName] = useState('');
  const [editDescription, setEditDescription] = useState('');
  const [editConditions, setEditConditions] = useState<{ guards: { tag: string; value: unknown }[] }>({ guards: [] });
  const [jobSearch, setJobSearch] = useState('');
  const [confirmDialog, setConfirmDialog] = useState<{ title: string; message: string; confirmLabel?: string; variant?: 'danger' | 'success'; onConfirm: () => void } | null>(null);
  const [alertDialog, setAlertDialog] = useState<{ title: string; message: string; variant?: 'success' | 'error' } | null>(null);

  const userRole = user?.role || '';
  const canEdit = ['supervisor', 'engineer', 'designer'].includes(userRole);
  const canDelete = ['engineer', 'designer'].includes(userRole);

  const loadJobs = useCallback(() => {
    api.getJobs().then(setJobs).catch(() => {});
  }, []);

  useEffect(() => { loadJobs(); }, [loadJobs]);
  useEffect(() => { api.getTags().then(setTags).catch(() => {}); }, []);

  // Filter out tags whose visibility conditions are not met
  const visibleTags = useMemo(
    () => tags.filter(t => isTagVisible(t.name, tagVisibilityMap, tagValues)),
    [tags, tagVisibilityMap, tagValues],
  );

  const filteredJobs = useMemo(() => {
    if (!jobSearch) return jobs;
    const q = jobSearch.toLowerCase();
    return jobs.filter(j =>
      j.name.toLowerCase().includes(q) ||
      (j.description || '').toLowerCase().includes(q)
    );
  }, [jobs, jobSearch]);

  const handleDownload = useCallback((id: number) => {
    const job = jobs.find(j => j.id === id);
    if (!job) return;
    const setpoints = JSON.parse(job.setpoints || '{}');
    const rangeErrors = findOutOfRangeSetpoints(setpoints, tags);
    if (rangeErrors.length > 0) {
      setAlertDialog({
        title: "Can't download this job",
        message: `These setpoints are outside their tag limits. Edit the job first.\n\n${rangeErrors.join('\n')}`,
        variant: 'error',
      });
      return;
    }
    const displayMap = buildTagDisplayNameMap(tags);
    const tagMap = new Map(tags.map(t => [t.name, t]));
    const params = Object.entries(setpoints).map(([k, v]) => `  ${displayMap[k] || k}: ${formatTagValue(tagMap.get(k), v)}`).join('\n');
    const conditions = job.download_conditions ? JSON.parse(job.download_conditions) : null;
    let msg = `Setpoints:\n${params || '(none)'}`;
    if (conditions?.guards?.length) {
      msg += `\n\nPre-conditions:\n${conditions.guards.map((g: { tag: string; value: unknown }) => `  ${displayMap[g.tag] || g.tag} = ${formatTagValue(tagMap.get(g.tag), g.value)}`).join('\n')}`;
    }
    setConfirmDialog({
      title: `Download "${job.name}" to machine?`,
      message: msg,
      confirmLabel: 'Download',
      variant: 'success',
      onConfirm: async () => {
        setConfirmDialog(null);
        try {
          await api.downloadJob(id);
          setAlertDialog({ title: 'Success', message: 'Job downloaded successfully', variant: 'success' });
        } catch (err: unknown) {
          setAlertDialog({ title: 'Error', message: err instanceof Error ? err.message : String(err), variant: 'error' });
        }
      },
    });
  }, [jobs, tags]);

  const handleDelete = useCallback((id: number) => {
    const job = jobs.find(j => j.id === id);
    setConfirmDialog({
      title: 'Delete Job',
      message: `Are you sure you want to delete "${job?.name || 'this job'}"? This cannot be undone.`,
      confirmLabel: 'Delete',
      variant: 'danger',
      onConfirm: async () => {
        setConfirmDialog(null);
        await api.deleteJob(id);
        loadJobs();
        if (selectedJob?.id === id) setSelectedJob(null);
      },
    });
  }, [jobs, selectedJob, loadJobs]);

  // Get default setpoints from tags labeled "Job Setpoint"
  const jobSetpointTags = useMemo(() =>
    tags.filter(t => t.labels?.some(l => l.name === 'Job Setpoint')),
    [tags]
  );

  const handleCreate = async () => {
    if (!newName.trim()) return;
    // Auto-populate setpoints from "Job Setpoint" labeled tags
    const defaultSetpoints: Record<string, unknown> = {};
    for (const t of jobSetpointTags) {
      defaultSetpoints[t.name] = '';
    }
    await api.createJob({ name: newName, description: newDescription, setpoints: defaultSetpoints });
    setNewName('');
    setNewDescription('');
    setShowCreate(false);
    loadJobs();
  };

  const handleClone = async (job: JobData) => {
    const name = `${job.name} (copy)`;
    const conditions = job.download_conditions ? JSON.parse(job.download_conditions) : null;
    try {
      await api.createJob({
        name,
        description: job.description,
        setpoints: JSON.parse(job.setpoints || '{}'),
        download_conditions: conditions,
      });
    } catch (err: unknown) {
      setAlertDialog({ title: "Couldn't copy job", message: err instanceof Error ? err.message : String(err), variant: 'error' });
      return;
    }
    loadJobs();
  };

  const startEdit = (job: JobData) => {
    setEditMode(true);
    setEditName(job.name);
    setEditSetpoints(JSON.parse(job.setpoints || '{}'));
    setEditDescription(job.description || '');
    const conditions = job.download_conditions ? JSON.parse(job.download_conditions) : { guards: [] };
    setEditConditions(conditions);
  };

  const handleSaveEdit = async () => {
    if (!selectedJob || !editName.trim()) return;
    const rangeErrors = findOutOfRangeSetpoints(editSetpoints, tags);
    if (rangeErrors.length > 0) {
      setAlertDialog({
        title: "Can't save this job",
        message: `These setpoints are outside their tag limits:\n\n${rangeErrors.join('\n')}`,
        variant: 'error',
      });
      return;
    }
    try {
      await api.updateJob(selectedJob.id, {
        name: editName.trim(),
        description: editDescription,
        setpoints: editSetpoints,
        download_conditions: editConditions.guards.length > 0 ? editConditions : null,
      });
    } catch (err: unknown) {
      setAlertDialog({ title: "Couldn't save job", message: err instanceof Error ? err.message : String(err), variant: 'error' });
      return;
    }
    setEditMode(false);
    loadJobs();
    const updated = await api.getJob(selectedJob.id);
    setSelectedJob(updated);
  };

  const handleRestore = async (setpoints: string) => {
    if (!selectedJob) return;
    try {
      await api.updateJob(selectedJob.id, {
        name: selectedJob.name,
        description: selectedJob.description,
        setpoints: JSON.parse(setpoints),
      });
    } catch (err: unknown) {
      setAlertDialog({ title: "Couldn't restore version", message: err instanceof Error ? err.message : String(err), variant: 'error' });
      return;
    }
    loadJobs();
    const updated = await api.getJob(selectedJob.id);
    setSelectedJob(updated);
  };

  const handleExportJson = useCallback(() => {
    if (!selectedJob) return;
    const data: Record<string, unknown> = {
      name: selectedJob.name,
      description: selectedJob.description,
      version: selectedJob.version,
      setpoints: JSON.parse(selectedJob.setpoints || '{}'),
    };
    if (selectedJob.download_conditions) {
      data.download_conditions = JSON.parse(selectedJob.download_conditions);
    }
    const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `${selectedJob.name.replace(/\s+/g, '_')}_v${selectedJob.version}.json`;
    link.click();
    URL.revokeObjectURL(url);
  }, [selectedJob]);

  return (
    <div>
      <div className="flex items-center justify-between mb-4">
        <h1 className="text-2xl font-bold text-slate-100">Jobs</h1>
        {canEdit && (
          <div className="flex gap-2">
            <button
              onClick={() => setShowUpload(true)}
              className="flex items-center gap-2 px-4 py-3 min-h-[48px] bg-green-600 hover:bg-green-700 text-white rounded-lg text-sm font-medium active:scale-95 transition-transform"
            >
              <Upload size={18} /> Capture from Machine
            </button>
            <button
              onClick={() => setShowCreate(true)}
              className="flex items-center gap-2 px-4 py-3 min-h-[48px] bg-[var(--hmi-accent)] hover:bg-[var(--hmi-accent-dark)] text-white rounded-lg text-sm font-medium active:scale-95 transition-transform"
            >
              <Plus size={18} /> New Job
            </button>
          </div>
        )}
      </div>

      {showCreate && (
        <div className="bg-slate-800 border border-slate-700 rounded-xl p-4 mb-4">
          <div className="space-y-2">
            <TouchTextInput
              value={newName}
              onChange={setNewName}
              placeholder="Job name"
              title="Job Name"
              className={inputCls}
            />
            <TouchTextInput
              value={newDescription}
              onChange={setNewDescription}
              placeholder="Description (optional)"
              title="Description"
              className={inputCls}
            />
            {jobSetpointTags.length > 0 && (
              <div className="flex items-start gap-1.5 text-xs text-slate-400 bg-slate-900 rounded-md px-3 py-2">
                <TagIcon size={12} className="mt-0.5 text-blue-400 flex-shrink-0" />
                <span>
                  Default setpoints from <span className="text-blue-400 font-medium">Job Setpoint</span> tags:{' '}
                  {jobSetpointTags.map(t => t.display_name || t.name).join(', ')}
                </span>
              </div>
            )}
            <div className="flex gap-3">
              <button onClick={handleCreate} className="px-5 py-3 min-h-[48px] bg-[var(--hmi-accent)] rounded-lg text-sm text-white active:scale-95 transition-transform">Create</button>
              <button onClick={() => setShowCreate(false)} className="px-5 py-3 min-h-[48px] bg-slate-700 rounded-lg text-sm text-slate-300 active:scale-95 transition-transform">Cancel</button>
            </div>
          </div>
        </div>
      )}

      <div className="flex flex-col lg:flex-row gap-4">
        {/* Job list — hidden on mobile when a job is selected */}
        <div className={`w-full lg:w-96 flex-shrink-0 ${selectedJob ? 'hidden lg:block' : ''}`}>
          <div className="relative mb-3">
            <Search size={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-500" />
            <TouchTextInput
              placeholder="Search jobs..."
              value={jobSearch}
              onChange={setJobSearch}
              title="Search Jobs"
              className={`w-full bg-slate-800 border border-slate-700 rounded-lg pl-9 py-3 min-h-[48px] text-sm text-white ${jobSearch ? 'pr-10' : 'pr-3'}`}
            />
            {jobSearch && (
              <button
                onClick={() => setJobSearch('')}
                className="absolute right-1 top-1/2 -translate-y-1/2 p-2 min-h-[48px] min-w-[48px] flex items-center justify-center text-slate-400 hover:text-white active:scale-95 transition-transform"
              >
                <X size={16} />
              </button>
            )}
          </div>
          <div className="space-y-2">
            {filteredJobs.map((job) => (
              <div
                key={job.id}
                onClick={() => { setSelectedJob(job); setEditMode(false); }}
                className={`p-5 rounded-xl border cursor-pointer transition-colors active:scale-[0.98] ${
                  selectedJob?.id === job.id
                    ? 'bg-[var(--hmi-accent-bg)] border-[var(--hmi-accent)]/30'
                    : 'bg-slate-800 border-slate-700 hover:border-slate-600'
                }`}
              >
                <div className="flex items-center justify-between">
                  <div className="font-medium text-slate-200 text-base truncate">{job.name}</div>
                  <span className="text-sm text-slate-500 flex-shrink-0 ml-2">v{job.version}</span>
                </div>
                {job.description && (
                  <div className="text-sm text-slate-400 mt-1 truncate">{job.description}</div>
                )}
                <div className="flex gap-3 mt-3 flex-wrap">
                  <button
                    onClick={(e) => { e.stopPropagation(); handleDownload(job.id); }}
                    className="flex items-center gap-1.5 px-3 py-2.5 min-h-[48px] bg-green-600/20 text-green-400 rounded-lg text-sm hover:bg-green-600/30 active:scale-95 transition-transform"
                  >
                    <Download size={16} /> Download
                  </button>
                  {canEdit && (
                    <button
                      onClick={(e) => { e.stopPropagation(); handleClone(job); }}
                      className="flex items-center gap-1.5 px-3 py-2.5 min-h-[48px] bg-[var(--hmi-accent-bg)] text-[var(--hmi-accent-text)] rounded-lg text-sm hover:bg-[var(--hmi-accent)]/30 active:scale-95 transition-transform"
                    >
                      <Copy size={16} /> Clone
                    </button>
                  )}
                </div>
              </div>
            ))}
            {filteredJobs.length === 0 && jobs.length > 0 && (
              <p className="text-center text-slate-500 py-4 text-sm">No matching jobs</p>
            )}
            {jobs.length === 0 && (
              <div className="text-center text-slate-500 py-12">
                <ClipboardList size={32} className="mx-auto mb-2 opacity-50" />
                <p>No jobs created</p>
              </div>
            )}
          </div>
        </div>

        {/* Job detail */}
        {selectedJob && (
          <div className="flex-1 bg-slate-800 rounded-xl p-4 border border-slate-700">
            {/* Mobile back button */}
            <button
              onClick={() => { setSelectedJob(null); setEditMode(false); }}
              className="lg:hidden flex items-center gap-2 min-h-[48px] text-sm text-slate-400 hover:text-slate-200 mb-3 active:scale-95 transition-transform"
            >
              <ArrowLeft size={18} /> Back to Jobs
            </button>

            <div className="flex items-center justify-between mb-1">
              <h2 className="text-xl font-bold text-slate-100">{selectedJob.name}</h2>
              <div className="flex gap-2 flex-wrap justify-end">
                <button
                  onClick={() => setShowHistory(true)}
                  className="flex items-center gap-1.5 px-3 py-2.5 min-h-[48px] bg-slate-700 hover:bg-slate-600 rounded-lg text-sm text-slate-300 active:scale-95 transition-transform"
                  title="Version history"
                >
                  <History size={16} /> History
                </button>
                {canEdit && !editMode && (
                  <button
                    onClick={() => startEdit(selectedJob)}
                    className="flex items-center gap-1.5 px-3 py-2.5 min-h-[48px] bg-slate-700 hover:bg-slate-600 rounded-lg text-sm text-slate-300 active:scale-95 transition-transform"
                  >
                    <Edit size={16} /> Edit
                  </button>
                )}
                <button
                  onClick={handleExportJson}
                  className="flex items-center gap-1.5 px-3 py-2.5 min-h-[48px] bg-slate-700 hover:bg-slate-600 rounded-lg text-sm text-slate-300 active:scale-95 transition-transform"
                >
                  <Upload size={16} /> Export JSON
                </button>
                {canDelete && !editMode && (
                  <button
                    onClick={() => handleDelete(selectedJob.id)}
                    className="flex items-center gap-1.5 px-3 py-2.5 min-h-[48px] bg-red-600/20 text-red-400 rounded-lg text-sm hover:bg-red-600/30 active:scale-95 transition-transform"
                  >
                    <Trash2 size={16} /> Delete
                  </button>
                )}
              </div>
            </div>
            <div className="text-sm text-slate-400 mb-4">
              Version {selectedJob.version} &middot; Created by {selectedJob.created_by || 'unknown'} &middot; {new Date(selectedJob.created_at).toLocaleString()}
            </div>

            {editMode ? (
              <div className="space-y-4">
                <div>
                  <label className="text-sm text-slate-400 font-medium">Name</label>
                  <TouchTextInput
                    value={editName}
                    onChange={setEditName}
                    className={inputCls + ' mt-1'}
                    placeholder="Job name"
                    title="Job Name"
                  />
                </div>
                <div>
                  <label className="text-sm text-slate-400 font-medium">Description</label>
                  <TouchTextInput
                    value={editDescription}
                    onChange={setEditDescription}
                    className={inputCls + ' mt-1'}
                    title="Description"
                  />
                </div>
                <SetpointEditor value={editSetpoints} onChange={setEditSetpoints} tags={tags} tagVisibilityMap={tagVisibilityMap} tagValues={tagValues} />
                <ConditionsEditor value={editConditions} onChange={setEditConditions} tags={visibleTags} />
                <div className="flex gap-3 pt-2">
                  <button
                    onClick={handleSaveEdit}
                    className="flex items-center gap-1.5 px-5 py-3 min-h-[48px] bg-[var(--hmi-accent)] hover:bg-[var(--hmi-accent-dark)] rounded-lg text-sm text-white active:scale-95 transition-transform"
                  >
                    <Save size={16} /> Save
                  </button>
                  <button
                    onClick={() => setEditMode(false)}
                    className="flex items-center gap-1.5 px-5 py-3 min-h-[48px] bg-slate-700 rounded-lg text-sm text-slate-300 active:scale-95 transition-transform"
                  >
                    <X size={16} /> Cancel
                  </button>
                </div>
              </div>
            ) : (
              <>
                {selectedJob.description && (
                  <p className="text-sm text-slate-400 mb-3">{selectedJob.description}</p>
                )}

                <h3 className="text-base font-medium text-slate-300 mb-2">Setpoints</h3>
                <JobSetpointDisplay setpoints={selectedJob.setpoints} tags={tags} tagVisibilityMap={tagVisibilityMap} tagValues={tagValues} />

                {selectedJob.download_conditions && (() => {
                  const conds = JSON.parse(selectedJob.download_conditions);
                  const guards = conds?.guards || [];
                  if (guards.length === 0) return null;
                  return (
                    <>
                      <h3 className="text-base font-medium text-slate-300 mb-2 flex items-center gap-1.5">
                        <Shield size={16} className="text-yellow-400" /> Download Conditions
                      </h3>
                      <div className="bg-slate-900 rounded-lg border border-slate-700 mb-3 overflow-hidden">
                        <table className="w-full text-base">
                          <tbody>
                            {guards.map((g: { tag: string; value: unknown }, i: number) => {
                              const guardTag = tags.find(t => t.name === g.tag);
                              return (
                                <tr key={i} className="border-b border-slate-700/50">
                                  <td className="px-4 py-3 text-slate-300">{getTagDisplayName(g.tag, tags)}</td>
                                  <td className="px-4 py-3 text-slate-500">=</td>
                                  <td className="px-4 py-3 text-slate-200">{formatTagValue(guardTag, g.value)}</td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    </>
                  );
                })()}

                {/* Prominent download button */}
                <button
                  onClick={() => handleDownload(selectedJob.id)}
                  className="w-full flex items-center justify-center gap-2 py-4 min-h-[56px] bg-green-600 hover:bg-green-700 text-white rounded-lg text-base font-medium mt-4 active:scale-95 transition-transform"
                >
                  <Download size={20} /> Download to Machine
                </button>
              </>
            )}
          </div>
        )}
      </div>

      {/* Dialogs */}
      {showUpload && <UploadDialog tags={visibleTags} onClose={() => setShowUpload(false)} onUploaded={loadJobs} />}
      {showHistory && selectedJob && (
        <HistoryDialog jobId={selectedJob.id} jobName={selectedJob.name} onRestore={handleRestore} onClose={() => setShowHistory(false)} />
      )}
      {confirmDialog && (
        <ConfirmDialog
          title={confirmDialog.title}
          message={confirmDialog.message}
          confirmLabel={confirmDialog.confirmLabel}
          variant={confirmDialog.variant}
          onConfirm={confirmDialog.onConfirm}
          onCancel={() => setConfirmDialog(null)}
        />
      )}
      {alertDialog && (
        <AlertDialog
          title={alertDialog.title}
          message={alertDialog.message}
          variant={alertDialog.variant}
          onClose={() => setAlertDialog(null)}
        />
      )}
    </div>
  );
}
