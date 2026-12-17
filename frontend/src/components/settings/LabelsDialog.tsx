/**
 * LabelsDialog — add, edit and delete tag labels (#199).
 *
 * Opened from the Labels button in the Tags screen's toolbar, which stays at the
 * top while the tag list scrolls, so labels are one tap away from anywhere in the
 * list. Users who can't manage tags see the labels but no edit controls.
 */
import { useState, useCallback, useMemo } from 'react';
import { Plus, Pencil, Trash2, X, Tag as TagIcon } from 'lucide-react';
import { api } from '../../lib/api';
import { pickLabelColor } from '../../lib/labelColor';
import { DeleteConfirmDialog, Field, inputCls, LABEL_COLORS } from './shared';
import type { Tag, TagLabel } from '../../types';

type LabelDraft = { id?: number; name: string; color: string; description: string };

export interface LabelsDialogProps {
  allLabels: TagLabel[];
  /** Used to show how many tags carry each label. */
  tags: Tag[];
  canManage: boolean;
  loadLabels: () => void;
  loadTags: () => void;
  onClose: () => void;
}

export function LabelsDialog({ allLabels, tags, canManage, loadLabels, loadTags, onClose }: LabelsDialogProps) {
  const [editLabel, setEditLabel] = useState<LabelDraft | null>(null);
  const [deleteLabelTarget, setDeleteLabelTarget] = useState<TagLabel | null>(null);

  const tagCounts = useMemo(() => {
    const counts = new Map<number, number>();
    for (const t of tags) for (const l of t.labels || []) counts.set(l.id, (counts.get(l.id) ?? 0) + 1);
    return counts;
  }, [tags]);

  const sortedLabels = useMemo(
    () => [...allLabels].sort((a, b) => a.name.localeCompare(b.name)),
    [allLabels],
  );

  const handleSaveLabel = useCallback(async (data: LabelDraft) => {
    try {
      if (data.id != null) {
        await api.updateTagLabel(data.id, data);
      } else {
        await api.createTagLabel(data);
      }
      setEditLabel(null);
      loadLabels();
      if (data.id != null) loadTags(); // tags carry a copy of the label's name and color
    } catch (err) {
      alert(err instanceof Error ? err.message : String(err));
    }
  }, [loadLabels, loadTags]);

  const handleDeleteLabel = useCallback(async () => {
    if (!deleteLabelTarget) return;
    try {
      await api.deleteTagLabel(deleteLabelTarget.id);
      setDeleteLabelTarget(null);
      loadLabels();
      loadTags(); // refresh tags to reflect removed labels
    } catch (err) {
      alert(err instanceof Error ? err.message : String(err));
    }
  }, [deleteLabelTarget, loadLabels, loadTags]);

  const iconBtn = 'min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-[var(--hmi-text-muted)] hover:bg-[var(--hmi-bg-input)]';

  return (
    <>
      <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50" onClick={onClose}>
        <div
          role="dialog"
          aria-label="Labels"
          className="bg-[var(--hmi-bg-elevated)] rounded-xl border border-[var(--hmi-border)] w-full max-w-md max-h-[85vh] flex flex-col"
          onClick={e => e.stopPropagation()}
        >
          <div className="flex items-center justify-between px-5 pt-4 pb-3 border-b border-[var(--hmi-border)]">
            <h2 className="text-lg font-semibold text-[var(--hmi-text-primary)] flex items-center gap-2"><TagIcon size={18} /> Labels</h2>
            <div className="flex items-center gap-2">
              {canManage && (
                <button
                  onClick={() => setEditLabel({ name: '', color: pickLabelColor(LABEL_COLORS, allLabels.map(l => l.color)), description: '' })}
                  className="flex items-center gap-1.5 px-3 min-h-[44px] bg-[var(--hmi-accent)] hover:bg-[var(--hmi-accent-dark)] text-white rounded-lg text-sm font-medium"
                >
                  <Plus size={16} /> New Label
                </button>
              )}
              <button onClick={onClose} aria-label="Close" className={iconBtn}><X size={20} /></button>
            </div>
          </div>
          <ul className="overflow-y-auto px-2 py-2">
            {sortedLabels.map(l => {
              const count = tagCounts.get(l.id) ?? 0;
              return (
                <li key={l.id} className="flex items-center gap-3 px-3 py-1.5 rounded-lg hover:bg-[var(--hmi-bg-input)]/40">
                  <span className="inline-flex items-center px-2.5 py-1 rounded-full text-xs text-white shrink-0"
                    style={{ backgroundColor: l.color || '#3b82f6' }}>
                    {l.name}
                  </span>
                  <div className="flex-1 min-w-0">
                    {l.description && <div className="text-xs text-[var(--hmi-text-secondary)] truncate">{l.description}</div>}
                    <div className="text-[11px] text-[var(--hmi-text-muted)]">{count} {count === 1 ? 'tag' : 'tags'}</div>
                  </div>
                  {canManage && (
                    <>
                      <button
                        onClick={() => setEditLabel({ id: l.id, name: l.name, color: l.color || '#3b82f6', description: l.description || '' })}
                        className={`${iconBtn} hover:text-blue-400`} aria-label={`Edit ${l.name}`} title="Edit">
                        <Pencil size={16} />
                      </button>
                      <button onClick={() => setDeleteLabelTarget(l)}
                        className={`${iconBtn} hover:text-red-400`} aria-label={`Delete ${l.name}`} title="Delete">
                        <Trash2 size={16} />
                      </button>
                    </>
                  )}
                </li>
              );
            })}
            {allLabels.length === 0 && <li className="px-3 py-6 text-center text-[var(--hmi-text-muted)] text-sm">No labels defined yet</li>}
          </ul>
        </div>
      </div>

      {/* Label Edit Dialog */}
      {editLabel && (
        <div className="fixed inset-0 bg-black/60 flex items-center justify-center z-50" onClick={() => setEditLabel(null)}>
          <div className="bg-[var(--hmi-bg-elevated)] rounded-xl border border-[var(--hmi-border)] w-full max-w-sm p-6" onClick={e => e.stopPropagation()}>
            <div className="flex items-center justify-between mb-4">
              <h2 className="text-lg font-semibold text-[var(--hmi-text-primary)]">{editLabel.id != null ? 'Edit Label' : 'New Label'}</h2>
              <button onClick={() => setEditLabel(null)} aria-label="Close" className="text-[var(--hmi-text-secondary)] hover:text-[var(--hmi-text-primary)]"><X size={20} /></button>
            </div>
            <div className="space-y-3">
              <Field label="Name *">
                <input value={editLabel.name} onChange={e => setEditLabel(l => l ? { ...l, name: e.target.value } : l)} className={inputCls} placeholder="e.g. Process" />
              </Field>
              <Field label="Color">
                <div className="flex items-center gap-2">
                  <input type="color" value={editLabel.color} onChange={e => setEditLabel(l => l ? { ...l, color: e.target.value } : l)}
                    className="w-8 h-8 rounded border border-[var(--hmi-border-subtle)] cursor-pointer bg-transparent" />
                  <div className="flex gap-1">
                    {LABEL_COLORS.map(c => (
                      <button key={c} type="button" onClick={() => setEditLabel(l => l ? { ...l, color: c } : l)}
                        className={`w-5 h-5 rounded-full border-2 ${editLabel.color === c ? 'border-white' : 'border-transparent'}`}
                        style={{ backgroundColor: c }} />
                    ))}
                  </div>
                </div>
              </Field>
              <Field label="Description">
                <input value={editLabel.description} onChange={e => setEditLabel(l => l ? { ...l, description: e.target.value } : l)} className={inputCls} />
              </Field>
              <div className="flex justify-end gap-2 pt-2">
                <button onClick={() => setEditLabel(null)} className="px-4 py-2 bg-[var(--hmi-bg-input)] rounded-lg text-sm text-[var(--hmi-text-secondary)] hover:bg-[var(--hmi-border-subtle)]">Cancel</button>
                <button onClick={() => editLabel.name.trim() && handleSaveLabel(editLabel)} className="px-4 py-2 bg-[var(--hmi-accent)] rounded-lg text-sm text-white hover:bg-[var(--hmi-accent-dark)]">
                  {editLabel.id != null ? 'Save' : 'Create'}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
      {deleteLabelTarget && <DeleteConfirmDialog title="Delete Label" name={deleteLabelTarget.name} onConfirm={handleDeleteLabel} onCancel={() => setDeleteLabelTarget(null)} />}
    </>
  );
}
