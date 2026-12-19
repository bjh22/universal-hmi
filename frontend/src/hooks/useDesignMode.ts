/**
 * useDesignMode — State machine for the drag-and-drop screen designer/editor.
 *
 * This is the "brain" of the screen editor. It manages widget CRUD (create, read,
 * update, delete), selection, clipboard (copy/cut/paste), undo/redo history,
 * alignment/distribution, z-ordering (which widget is on top), zoom, and locking.
 *
 * All widget mutations flow through `commitWidgets`, which automatically saves
 * undo history before applying changes — the "single source of truth" pattern.
 */

import { useState, useCallback, useMemo, useRef } from 'react';
import type { Widget, LayoutMode } from '../types';
import { clampDelta, distributeEvenly, MIN_ABS_SIZE, type Bounds, type Box } from '../lib/absoluteGeometry';

export interface GridSettings {
  cellSize: number;
  visible: boolean;
  snap: boolean;
  canvasWidth: number;
  canvasHeight: number;
}

// HistoryEntry stores a snapshot of the entire widget array at a point in time.
// Undo/redo works by swapping between these snapshots rather than trying to
// reverse individual operations (which would be much more complex and error-prone).
interface HistoryEntry {
  widgets: Widget[];
  description: string;
}

export interface DesignModeState {
  editing: boolean;
  layoutMode: LayoutMode;
  widgets: Widget[];
  selectedIds: Set<string>;
  clipboard: Widget[];
  gridSettings: GridSettings;
  dirty: boolean;
  zoom: number;

  // Mode toggle
  enterEditMode: (widgets: Widget[], mode?: LayoutMode) => void;
  exitEditMode: () => void;

  // Selection
  select: (id: string, additive?: boolean) => void;
  selectMultiple: (ids: string[]) => void;
  selectAll: () => void;
  clearSelection: () => void;

  // Widget CRUD
  addWidget: (widget: Widget) => void;
  updateWidget: (id: string, patch: Partial<Widget>) => void;
  updateWidgetProps: (id: string, props: Record<string, unknown>) => void;
  deleteSelected: () => void;
  moveWidget: (id: string, x: number, y: number) => void;
  resizeWidget: (id: string, w: number, h: number) => void;
  /** Set several widgets' positions at once (a group drag). Positions are used as
   *  given: children of a moved container must be listed too. */
  moveWidgets: (positions: Array<{ id: string; x: number; y: number }>) => void;
  /** Set a widget's position and size in one step (resizing from an edge). */
  setWidgetBounds: (id: string, box: Box) => void;
  /** Move the selection with the arrow keys. On fixed resolution screens dx/dy are
   *  pixels and the move stays inside bounds. On grid screens top-level widgets
   *  move one cell in the direction of dx/dy, and container children move dx/dy px.
   *  Presses close together make one undo step. */
  nudgeSelected: (dx: number, dy: number, bounds?: Bounds | null) => void;
  /** Put a widget into a container (parentId set) or take it out (parentId undefined),
   *  at a new position (and optionally a new size and carousel page). */
  reparentWidget: (id: string, parentId: string | undefined, place: ReparentPlacement) => void;

  // Interactions: a drag or resize calls beginInteraction on press and endInteraction
  // on release, so all the changes in between make a single undo step.
  beginInteraction: () => void;
  endInteraction: () => void;

  // Clipboard
  copySelected: () => void;
  cutSelected: () => void;
  paste: () => void;
  duplicateSelected: () => void;

  // Z-order
  bringToFront: () => void;
  sendToBack: () => void;
  bringForward: () => void;
  sendBackward: () => void;

  // Alignment
  align: (direction: 'left' | 'right' | 'top' | 'bottom' | 'center-h' | 'center-v') => void;
  distribute: (direction: 'horizontal' | 'vertical') => void;

  // Undo/Redo
  undo: () => void;
  redo: () => void;
  canUndo: boolean;
  canRedo: boolean;

  // Grid & zoom
  setGridSettings: (settings: Partial<GridSettings>) => void;
  setZoom: (zoom: number) => void;

  // Lock
  lockedIds: Set<string>;
  toggleLock: (id: string) => void;

  // Dirty flag
  markDirty: () => void;
}

export interface ReparentPlacement {
  x: number;
  y: number;
  w?: number;
  h?: number;
  /** Carousel page (0-based) when the new parent is a carousel container. */
  page?: number;
}

const DEFAULT_GRID: GridSettings = {
  cellSize: 20,
  visible: true,
  snap: true,
  canvasWidth: 1920,
  canvasHeight: 1080,
};

// Fine-grained snap grid (in pixels) for widgets placed inside containers in grid mode
export const CONTAINER_INNER_GRID = 8;

// MAX_HISTORY caps the undo stack to prevent unbounded memory growth.
// Each entry stores a full copy of the widget array, so 50 entries is a
// reasonable balance between undo depth and memory usage.
const MAX_HISTORY = 50;

/** Arrow-key nudges this close together (ms) share one undo step. */
const NUDGE_MERGE_MS = 1000;

/** Offset (px on fixed resolution screens) for pasted and duplicated widgets. */
const PASTE_OFFSET = 20;

/** The given widgets plus the children of any containers among them, in the
 *  order they appear in the widget list (so drawing order is kept). */
export function withContainerChildren(all: Widget[], ids: Set<string>): Widget[] {
  const containerIds = new Set(all.filter(w => ids.has(w.id) && w.type === 'container').map(w => w.id));
  return all.filter(w => ids.has(w.id) || (w.parentId !== undefined && containerIds.has(w.parentId)));
}

/**
 * On fixed resolution screens, children are stored in canvas pixels, so when a
 * container moves its children must move with it. For every container whose
 * position changed between `before` and `after`, shift its children by the same
 * amount, unless the child was itself repositioned in the same change.
 */
export function carryContainerChildren(before: Widget[], after: Widget[]): Widget[] {
  const old = new Map(before.map(w => [w.id, w]));
  const shifts = new Map<string, { dx: number; dy: number }>();
  for (const w of after) {
    if (w.type !== 'container') continue;
    const o = old.get(w.id);
    if (o && (o.x !== w.x || o.y !== w.y)) shifts.set(w.id, { dx: w.x - o.x, dy: w.y - o.y });
  }
  if (shifts.size === 0) return after;
  return after.map(w => {
    const shift = w.parentId ? shifts.get(w.parentId) : undefined;
    const o = old.get(w.id);
    if (!shift || !o || o.x !== w.x || o.y !== w.y) return w;
    return { ...w, x: w.x + shift.dx, y: w.y + shift.dy };
  });
}

/**
 * Copies of widgets with new ids, offset so they don't sit exactly on top of the
 * originals. A child copied along with its container goes into the new container.
 * `steps` multiplies the offset, so pasting several times cascades the copies.
 */
export function cloneWidgets(source: Widget[], layoutMode: LayoutMode, steps = 1): Widget[] {
  const idMap = new Map(source.map(w => [w.id, generateWidgetId()]));
  return source.map(w => {
    const parentCopied = w.parentId !== undefined && idMap.has(w.parentId);
    let offset: number;
    if (layoutMode === 'absolute') offset = PASTE_OFFSET;
    // Grid screens: children are stored relative to their container, so a child
    // copied with its container keeps its place inside it.
    else if (parentCopied) offset = 0;
    else offset = w.parentId ? PASTE_OFFSET : 1;
    return {
      ...w,
      id: idMap.get(w.id)!,
      parentId: parentCopied ? idMap.get(w.parentId!) : w.parentId,
      x: w.x + offset * steps,
      y: w.y + offset * steps,
    };
  });
}

let nextWidgetId = 1;
export function generateWidgetId(): string {
  return `w_${Date.now()}_${nextWidgetId++}`;
}

export function useDesignMode(): DesignModeState {
  const [editing, setEditing] = useState(false);
  const [layoutMode, setLayoutMode] = useState<LayoutMode>('absolute');
  const [widgets, setWidgets] = useState<Widget[]>([]);
  // Selection uses Set<string> for O(1) lookups — checking "is this widget selected?"
  // with Set.has() is instant, whereas Array.includes() would scan the entire list.
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [clipboard, setClipboard] = useState<Widget[]>([]);
  const [gridSettings, setGridSettingsState] = useState<GridSettings>(DEFAULT_GRID);
  const [dirty, setDirty] = useState(false);
  const [zoom, setZoomState] = useState(1);
  const [lockedIds, setLockedIds] = useState<Set<string>>(new Set());

  // Undo/redo stacks stored as state (not refs) so canUndo/canRedo trigger re-renders
  // when they change, keeping the UI toolbar buttons enabled/disabled correctly.
  const [undoStack, setUndoStack] = useState<HistoryEntry[]>([]);
  const [redoStack, setRedoStack] = useState<HistoryEntry[]>([]);

  // While a drag or resize is in progress, only the first change pushes an undo
  // snapshot; the rest of the gesture folds into that one step.
  const interactionRef = useRef<{ active: boolean; pushed: boolean }>({ active: false, pushed: false });
  // Last arrow-key nudge, so a run of presses folds into one undo step
  const lastNudgeRef = useRef<{ key: string; at: number } | null>(null);
  // How many times the clipboard has been pasted, so repeat pastes cascade
  const pasteCountRef = useRef(0);

  // pushHistory saves a widget snapshot to the undo stack and clears the redo stack.
  // Redo is cleared because once you make a new change after undoing, the old
  // "future" no longer makes sense — this matches how undo/redo works in every editor.
  const pushHistory = useCallback((ws: Widget[], description: string) => {
    setUndoStack(prev => {
      const next = [...prev, { widgets: ws, description }];
      return next.length > MAX_HISTORY ? next.slice(1) : next;
    });
    setRedoStack([]);
  }, []);

  // commitWidgets wraps EVERY widget mutation. It saves the current state to the undo
  // stack before applying the change, then marks the screen as dirty (unsaved).
  // This guarantees that every change is undoable and that the save indicator is accurate.
  const commitWidgets = useCallback((updater: (prev: Widget[]) => Widget[], description: string, mergeKey?: string) => {
    // Decide now (not inside the updater, which React may run later) whether this
    // change starts a new undo step.
    const interaction = interactionRef.current;
    let startsUndoStep = !interaction.active || !interaction.pushed;
    if (interaction.active) interaction.pushed = true;
    // Repeated changes with the same merge key in quick succession (arrow-key
    // nudges) share one undo step.
    const now = Date.now();
    const last = lastNudgeRef.current;
    if (mergeKey && last && last.key === mergeKey && now - last.at < NUDGE_MERGE_MS) startsUndoStep = false;
    lastNudgeRef.current = mergeKey ? { key: mergeKey, at: now } : null;
    setWidgets(prev => {
      if (startsUndoStep) pushHistory(prev, description);
      const next = updater(prev);
      setDirty(true);
      return next;
    });
  }, [pushHistory]);

  // Mode toggle
  const enterEditMode = useCallback((ws: Widget[], mode: LayoutMode = 'absolute') => {
    setWidgets(ws);
    setLayoutMode(mode);
    setEditing(true);
    setDirty(false);
    setSelectedIds(new Set());
    setUndoStack([]);
    setRedoStack([]);
    setLockedIds(new Set());
  }, []);

  const exitEditMode = useCallback(() => {
    setEditing(false);
    setSelectedIds(new Set());
  }, []);

  // Selection — additive mode (Shift+click) toggles individual items in/out of the
  // selection set; non-additive mode replaces the selection with a single item.
  const select = useCallback((id: string, additive = false) => {
    setSelectedIds(prev => {
      if (additive) {
        const next = new Set(prev);
        if (next.has(id)) next.delete(id); else next.add(id);
        return next;
      }
      return new Set([id]);
    });
  }, []);

  const selectAll = useCallback(() => {
    setSelectedIds(new Set(widgets.map(w => w.id)));
  }, [widgets]);

  const selectMultiple = useCallback((ids: string[]) => {
    setSelectedIds(new Set(ids));
  }, []);

  const clearSelection = useCallback(() => {
    setSelectedIds(new Set());
  }, []);

  // Widget CRUD
  const addWidget = useCallback((widget: Widget) => {
    commitWidgets(prev => [...prev, widget], 'Add widget');
  }, [commitWidgets]);

  const updateWidget = useCallback((id: string, patch: Partial<Widget>) => {
    commitWidgets(prev => {
      const next = prev.map(w => w.id === id ? { ...w, ...patch } : w);
      // Typing a new X/Y for a container on a fixed resolution screen takes its children along
      return layoutMode === 'absolute' ? carryContainerChildren(prev, next) : next;
    }, 'Update widget');
  }, [commitWidgets, layoutMode]);

  const updateWidgetProps = useCallback((id: string, props: Record<string, unknown>) => {
    commitWidgets(prev => prev.map(w =>
      w.id === id ? { ...w, props: { ...w.props, ...props } } : w
    ), 'Update widget props');
  }, [commitWidgets]);

  const deleteSelected = useCallback(() => {
    const deletingIds = new Set([...selectedIds].filter(id => !lockedIds.has(id)));
    commitWidgets(prev => prev
      // Remove selected (non-locked) widgets AND their children
      .filter(w => !deletingIds.has(w.id) && !(w.parentId && deletingIds.has(w.parentId))),
    'Delete widgets');
    setSelectedIds(new Set());
  }, [commitWidgets, selectedIds, lockedIds]);

  const moveWidget = useCallback((id: string, x: number, y: number) => {
    if (lockedIds.has(id)) return;
    commitWidgets(prev => {
      const target = prev.find(w => w.id === id);
      if (!target) return prev;
      const dx = x - target.x;
      const dy = y - target.y;
      return prev.map(w => {
        if (w.id === id) return { ...w, x, y };
        // Move children along with the container on fixed resolution screens, where
        // children are stored in canvas pixels. On grid screens children are stored
        // relative to the container, so they already move with it.
        if (layoutMode === 'absolute' && target.type === 'container' && w.parentId === id) {
          return { ...w, x: w.x + dx, y: w.y + dy };
        }
        return w;
      });
    }, 'Move widget');
  }, [commitWidgets, lockedIds, layoutMode]);

  const reparentWidget = useCallback((id: string, parentId: string | undefined, place: ReparentPlacement) => {
    if (lockedIds.has(id)) return;
    commitWidgets(prev => {
      const target = prev.find(w => w.id === id);
      if (!target) return prev;
      // Containers stay at the top level (one level of nesting only).
      if (parentId && target.type === 'container') return prev;
      const parent = parentId ? prev.find(w => w.id === parentId) : undefined;
      if (parentId && (!parent || parent.type !== 'container')) return prev;
      const isCarousel = (parent?.props as Record<string, unknown> | undefined)?.containerMode === 'carousel';
      const props = { ...target.props };
      if (isCarousel) props.page = place.page ?? 0;
      else delete props.page;
      const updated: Widget = {
        ...target,
        parentId,
        x: place.x,
        y: place.y,
        w: place.w ?? target.w,
        h: place.h ?? target.h,
        props,
      };
      const next = prev.map(w => (w.id === id ? updated : w));
      // Widgets draw in array order. Keep a widget that joins a container in front
      // of that container, or it would be hidden behind it.
      if (parent) {
        const childIdx = next.findIndex(w => w.id === id);
        const parentIdx = next.findIndex(w => w.id === parent.id);
        if (childIdx < parentIdx) {
          next.splice(childIdx, 1);
          next.push(updated);
        }
      }
      return next;
    }, parentId ? 'Move into container' : 'Move out of container');
  }, [commitWidgets, lockedIds]);

  const beginInteraction = useCallback(() => {
    interactionRef.current = { active: true, pushed: false };
  }, []);

  const endInteraction = useCallback(() => {
    interactionRef.current = { active: false, pushed: false };
  }, []);

  const resizeWidget = useCallback((id: string, w: number, h: number) => {
    if (lockedIds.has(id)) return;
    commitWidgets(prev => {
      const target = prev.find(wi => wi.id === id);
      // Container children in grid mode use pixel sizes (min 40px)
      const isChildInGrid = layoutMode === 'grid' && target?.parentId;
      const minSize = (layoutMode === 'absolute' || isChildInGrid) ? 40 : 1;
      return prev.map(wi => wi.id === id ? { ...wi, w: Math.max(minSize, w), h: Math.max(minSize, h) } : wi);
    }, 'Resize widget');
  }, [commitWidgets, lockedIds, layoutMode]);

  const moveWidgets = useCallback((positions: Array<{ id: string; x: number; y: number }>) => {
    const byId = new Map(positions.map(p => [p.id, p]));
    commitWidgets(prev => prev.map(w => {
      const p = byId.get(w.id);
      if (!p || (p.x === w.x && p.y === w.y)) return w;
      return { ...w, x: p.x, y: p.y };
    }), 'Move widgets');
  }, [commitWidgets]);

  const setWidgetBounds = useCallback((id: string, box: Box) => {
    if (lockedIds.has(id)) return;
    commitWidgets(prev => prev.map(w => w.id === id
      ? { ...w, x: Math.round(box.x), y: Math.round(box.y), w: Math.max(MIN_ABS_SIZE, Math.round(box.w)), h: Math.max(MIN_ABS_SIZE, Math.round(box.h)) }
      : w), 'Resize widget');
  }, [commitWidgets, lockedIds]);

  const nudgeSelected = useCallback((dx: number, dy: number, bounds?: Bounds | null) => {
    const ids = new Set([...selectedIds].filter(id => !lockedIds.has(id)));
    if (ids.size === 0) return;
    const mergeKey = `nudge:${[...ids].sort().join(',')}`;
    commitWidgets(prev => {
      if (layoutMode === 'absolute') {
        const moving = withContainerChildren(prev, ids);
        // Keep the selected widgets on the canvas (children ride along with their container)
        const anchors = moving.filter(w => ids.has(w.id));
        const d = clampDelta(anchors, dx, dy, bounds);
        if (d.dx === 0 && d.dy === 0) return prev;
        const movingIds = new Set(moving.map(w => w.id));
        return prev.map(w => movingIds.has(w.id) ? { ...w, x: w.x + d.dx, y: w.y + d.dy } : w);
      }
      // Grid screens: top-level widgets move by whole cells, container children by pixels
      return prev.map(w => {
        if (!ids.has(w.id)) return w;
        const stepX = w.parentId ? dx : Math.sign(dx);
        const stepY = w.parentId ? dy : Math.sign(dy);
        return { ...w, x: Math.max(0, w.x + stepX), y: Math.max(0, w.y + stepY) };
      });
    }, 'Nudge widgets', mergeKey);
  }, [commitWidgets, selectedIds, lockedIds, layoutMode]);

  // Clipboard
  // Copy, cut, paste and duplicate take a container's children along with it.
  const copySelected = useCallback(() => {
    setClipboard(withContainerChildren(widgets, selectedIds));
    pasteCountRef.current = 0;
  }, [widgets, selectedIds]);

  const cutSelected = useCallback(() => {
    const cutIds = new Set([...selectedIds].filter(id => !lockedIds.has(id)));
    const cut = withContainerChildren(widgets, cutIds);
    if (cut.length === 0) return;
    setClipboard(cut);
    // Pasting a cut puts it back where it was
    pasteCountRef.current = -1;
    const removeIds = new Set(cut.map(w => w.id));
    commitWidgets(prev => prev.filter(w => !removeIds.has(w.id)), 'Cut widgets');
    setSelectedIds(new Set());
  }, [widgets, selectedIds, commitWidgets, lockedIds]);

  const paste = useCallback(() => {
    if (clipboard.length === 0) return;
    pasteCountRef.current += 1;
    const pasted = cloneWidgets(clipboard, layoutMode, pasteCountRef.current);
    commitWidgets(prev => [...prev, ...pasted], 'Paste widgets');
    // Select the pasted top-level widgets (their children follow them)
    const pastedIds = new Set(pasted.map(w => w.id));
    setSelectedIds(new Set(pasted.filter(w => !w.parentId || !pastedIds.has(w.parentId)).map(w => w.id)));
  }, [clipboard, commitWidgets, layoutMode]);

  const duplicateSelected = useCallback(() => {
    const source = withContainerChildren(widgets, selectedIds);
    if (source.length === 0) return;
    const duped = cloneWidgets(source, layoutMode);
    commitWidgets(prev => [...prev, ...duped], 'Duplicate widgets');
    const dupedIds = new Set(duped.map(w => w.id));
    setSelectedIds(new Set(duped.filter(w => !w.parentId || !dupedIds.has(w.parentId)).map(w => w.id)));
  }, [widgets, selectedIds, commitWidgets, layoutMode]);

  // Z-order: widgets render in array order — later index = visually on top.
  // bringToFront moves selected widgets to the END of the array so they render last (on top).
  // sendToBack moves them to the START so they render first (behind everything).
  const bringToFront = useCallback(() => {
    commitWidgets(prev => {
      const sel = prev.filter(w => selectedIds.has(w.id));
      const rest = prev.filter(w => !selectedIds.has(w.id));
      return [...rest, ...sel];
    }, 'Bring to front');
  }, [commitWidgets, selectedIds]);

  const sendToBack = useCallback(() => {
    commitWidgets(prev => {
      const sel = prev.filter(w => selectedIds.has(w.id));
      const rest = prev.filter(w => !selectedIds.has(w.id));
      return [...sel, ...rest];
    }, 'Send to back');
  }, [commitWidgets, selectedIds]);

  // bringForward/sendBackward swap adjacent elements one position at a time,
  // like bubble sort — moving a widget one layer up or down in the stack.
  const bringForward = useCallback(() => {
    commitWidgets(prev => {
      const arr = [...prev];
      const ids = new Set(selectedIds);
      for (let i = arr.length - 2; i >= 0; i--) {
        if (ids.has(arr[i].id) && !ids.has(arr[i + 1].id)) {
          [arr[i], arr[i + 1]] = [arr[i + 1], arr[i]];
        }
      }
      return arr;
    }, 'Bring forward');
  }, [commitWidgets, selectedIds]);

  const sendBackward = useCallback(() => {
    commitWidgets(prev => {
      const arr = [...prev];
      const ids = new Set(selectedIds);
      for (let i = 1; i < arr.length; i++) {
        if (ids.has(arr[i].id) && !ids.has(arr[i - 1].id)) {
          [arr[i], arr[i - 1]] = [arr[i - 1], arr[i]];
        }
      }
      return arr;
    }, 'Send backward');
  }, [commitWidgets, selectedIds]);

  // Alignment
  const align = useCallback((direction: 'left' | 'right' | 'top' | 'bottom' | 'center-h' | 'center-v') => {
    if (selectedIds.size < 2) return;
    commitWidgets(prev => {
      const selected = prev.filter(w => selectedIds.has(w.id));
      const minX = Math.min(...selected.map(w => w.x));
      const maxX = Math.max(...selected.map(w => w.x + w.w));
      const minY = Math.min(...selected.map(w => w.y));
      const maxY = Math.max(...selected.map(w => w.y + w.h));
      const next = prev.map(w => {
        if (!selectedIds.has(w.id) || lockedIds.has(w.id)) return w;
        switch (direction) {
          case 'left': return { ...w, x: minX };
          case 'right': return { ...w, x: maxX - w.w };
          case 'top': return { ...w, y: minY };
          case 'bottom': return { ...w, y: maxY - w.h };
          case 'center-h': return { ...w, x: Math.round(minX + (maxX - minX - w.w) / 2) };
          case 'center-v': return { ...w, y: Math.round(minY + (maxY - minY - w.h) / 2) };
          default: return w;
        }
      });
      return layoutMode === 'absolute' ? carryContainerChildren(prev, next) : next;
    }, `Align ${direction}`);
  }, [commitWidgets, selectedIds, lockedIds, layoutMode]);

  const distribute = useCallback((direction: 'horizontal' | 'vertical') => {
    if (selectedIds.size < 3) return;
    commitWidgets(prev => {
      const selected = prev.filter(w => selectedIds.has(w.id) && !lockedIds.has(w.id));
      if (selected.length < 3) return prev;
      // Equal gaps between neighbours, so widgets of different sizes look evenly spaced
      const axis = direction === 'horizontal' ? 'x' : 'y';
      const updates = distributeEvenly(selected, axis);
      const next = prev.map(w => updates.has(w.id) ? { ...w, [axis]: updates.get(w.id)! } : w);
      return layoutMode === 'absolute' ? carryContainerChildren(prev, next) : next;
    }, `Distribute ${direction}`);
  }, [commitWidgets, selectedIds, lockedIds, layoutMode]);

  // Undo: pop the most recent snapshot from undoStack, save current state to redoStack,
  // then restore the snapshot. Redo does the exact reverse.
  const undo = useCallback(() => {
    setUndoStack(prev => {
      if (prev.length === 0) return prev;
      const entry = prev[prev.length - 1];
      setWidgets(current => {
        setRedoStack(rs => [...rs, { widgets: current, description: entry.description }]);
        return entry.widgets;
      });
      setDirty(true);
      return prev.slice(0, -1);
    });
  }, []);

  const redo = useCallback(() => {
    setRedoStack(prev => {
      if (prev.length === 0) return prev;
      const entry = prev[prev.length - 1];
      setWidgets(current => {
        setUndoStack(us => [...us, { widgets: current, description: entry.description }]);
        return entry.widgets;
      });
      setDirty(true);
      return prev.slice(0, -1);
    });
  }, []);

  // Grid & zoom
  const setGridSettings = useCallback((patch: Partial<GridSettings>) => {
    setGridSettingsState(prev => ({ ...prev, ...patch }));
  }, []);

  const setZoom = useCallback((z: number) => {
    setZoomState(Math.max(0.25, Math.min(2, Math.round(z * 100) / 100)));
  }, []);

  // Lock
  const toggleLock = useCallback((id: string) => {
    setLockedIds(prev => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id); else next.add(id);
      return next;
    });
  }, []);

  const canUndo = undoStack.length > 0;
  const canRedo = redoStack.length > 0;

  const markDirty = useCallback(() => setDirty(true), []);

  // useMemo creates a stable object reference that only changes when its dependencies
  // change. Without this, returning a new object literal `{ editing, widgets, ... }`
  // every render would cause every component consuming this hook to re-render, even
  // if none of the actual values changed.
  return useMemo(() => ({
    editing, layoutMode, widgets, selectedIds, clipboard, gridSettings, dirty, zoom,
    enterEditMode, exitEditMode,
    select, selectMultiple, selectAll, clearSelection,
    addWidget, updateWidget, updateWidgetProps, deleteSelected, moveWidget, resizeWidget,
    moveWidgets, setWidgetBounds, nudgeSelected,
    reparentWidget, beginInteraction, endInteraction,
    copySelected, cutSelected, paste, duplicateSelected,
    bringToFront, sendToBack, bringForward, sendBackward,
    align, distribute,
    undo, redo,
    canUndo, canRedo,
    setGridSettings, setZoom,
    lockedIds, toggleLock,
    markDirty,
  }), [
    editing, layoutMode, widgets, selectedIds, clipboard, gridSettings, dirty, zoom,
    enterEditMode, exitEditMode,
    select, selectMultiple, selectAll, clearSelection,
    addWidget, updateWidget, updateWidgetProps, deleteSelected, moveWidget, resizeWidget,
    moveWidgets, setWidgetBounds, nudgeSelected,
    reparentWidget, beginInteraction, endInteraction,
    copySelected, cutSelected, paste, duplicateSelected,
    bringToFront, sendToBack, bringForward, sendBackward,
    align, distribute,
    undo, redo,
    canUndo, canRedo,
    setGridSettings, setZoom,
    lockedIds, toggleLock,
    markDirty,
  ]);
}
