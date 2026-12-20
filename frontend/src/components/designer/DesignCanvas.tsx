/**
 * DesignCanvas — the main canvas area for the drag-and-drop screen designer.
 *
 * This is the interactive surface where designers place, move, and resize widgets.
 * It handles: widget rendering in their configured positions, drag-to-move,
 * resize handles (bottom-right corner), marquee (rubber-band) selection for
 * selecting multiple widgets by dragging on empty space, right-click context
 * menus, and alignment/distribution tools for multi-selection.
 *
 * On fixed resolution (absolute) screens the designer also supports: dragging a
 * multi-selection as a group, resizing from any edge or corner, holding Alt to
 * move or resize without snapping, a live position/size readout while dragging,
 * and widgets kept inside the canvas.
 *
 * Two layout modes are supported:
 *   - Grid mode: uses a 12-column responsive CSS grid (like Bootstrap/Tailwind
 *     grid), where widget positions are in column/row units. Good for layouts
 *     that adapt to different screen sizes.
 *   - Absolute mode: allows free pixel positioning anywhere on a fixed-size
 *     canvas (e.g. 1920x1080). Good for precise control panel layouts that
 *     target a specific display resolution.
 *
 * Widgets can be dragged into and out of containers: the container under the
 * pointer is highlighted, and on release the widget is placed where it was
 * dropped. The widget palette uses the same drop logic through a ref handle.
 *
 * Pointer events (mouse, touch and pen) use requestAnimationFrame for
 * throttling to ensure smooth dragging even with many widgets on screen.
 */
import { useRef, useState, useCallback, useEffect, useMemo, useImperativeHandle, type Ref } from 'react';
import { Lock, ChevronLeft, ChevronRight } from 'lucide-react';
import type { Widget, TagValue, AlarmData, LayoutMode, ScreenResolution } from '../../types';
import type { GridSettings } from '../../hooks/useDesignMode';
import { CONTAINER_INNER_GRID } from '../../hooks/useDesignMode';
import type { ReparentPlacement } from '../../hooks/useDesignMode';
import { withContainerChildren } from '../../hooks/useDesignMode';
import {
  groupDragDelta, resizeBox, resizeCursor, RESIZE_DIRS, type Box, type ResizeDir,
} from '../../lib/absoluteGeometry';
import {
  findDropContainer, placeInContainer, placeInGrid, pxToSpan, snapTo,
  type DropContainer, type GridMetrics,
} from '../../lib/designerDrop';
import { WidgetRenderer } from '../widgets/WidgetRenderer';
import { FALLBACK_ABSOLUTE_RESOLUTION } from './resolutionPresets';

interface ContextMenuState {
  x: number;
  y: number;
  widgetId: string | null; // null = canvas background
}

interface DragState {
  id: string;
  startX: number;
  startY: number;
  origCol: number;
  origRow: number;
  /** Where the widget was grabbed, from its top-left corner (canvas px) */
  grabX: number;
  grabY: number;
  /** Size of the widget on screen when the drag started (canvas px) */
  wPx: number;
  hPx: number;
  pointerId: number;
  /** Fixed resolution screens: every widget that moves with this drag (the
   *  selection plus children of selected containers), at its starting position. */
  group: Array<Box & { id: string }>;
  /** Ids of the selected widgets in the drag (kept on the canvas) */
  anchorIds: Set<string>;
  /** Pressed on a widget that was already part of a multi-selection: a click
   *  without dragging selects just that widget. */
  selectOnClick: boolean;
}

interface ResizeState {
  id: string;
  startX: number;
  startY: number;
  origX: number;
  origY: number;
  origW: number;
  origH: number;
  pointerId: number;
  dir: ResizeDir;
}

/** Size of a widget being dropped from the palette. */
export interface DropSize {
  isContainer: boolean;
  /** Size in pixels, used on fixed resolution screens and inside containers */
  wPx: number;
  hPx: number;
  /** Size in grid cells, used on the grid of a grid screen */
  wCols: number;
  hRows: number;
}

/** Where a dropped widget lands. parentId is set when it lands in a container. */
export interface DropLocation {
  parentId?: string;
  x: number;
  y: number;
  w: number;
  h: number;
  page?: number;
}

/** Lets the widget palette preview and place drops on the canvas. */
export interface DesignCanvasHandle {
  previewDrop: (clientX: number, clientY: number, isContainer: boolean) => void;
  clearDrop: () => void;
  /** Returns null when the pointer is outside the canvas */
  locateDrop: (clientX: number, clientY: number, size: DropSize) => DropLocation | null;
  /** Zoom that fits the whole fixed resolution canvas in view, or null */
  fitZoom: () => number | null;
}

interface MarqueeState {
  startX: number;
  startY: number;
  currentX: number;
  currentY: number;
}

interface Props {
  widgets: Widget[];
  tagValues: Record<string, TagValue>;
  alarms?: AlarmData[];
  selectedIds: Set<string>;
  lockedIds: Set<string>;
  gridSettings: GridSettings;
  zoom: number;
  layoutMode: LayoutMode;
  targetResolution: ScreenResolution | null;
  onSelect: (id: string, additive?: boolean) => void;
  onSelectMultiple: (ids: string[]) => void;
  onClearSelection: () => void;
  onMoveWidget: (id: string, x: number, y: number) => void;
  onResizeWidget: (id: string, w: number, h: number) => void;
  /** Fixed resolution screens: move several widgets at once (group drag) */
  onMoveWidgets?: (positions: Array<{ id: string; x: number; y: number }>) => void;
  /** Fixed resolution screens: set position and size together (edge resize) */
  onSetWidgetBounds?: (id: string, box: Box) => void;
  /** Move a widget into a container (parentId) or out of one (undefined) */
  onReparentWidget?: (id: string, parentId: string | undefined, place: ReparentPlacement) => void;
  /** A drag or resize starts / ends, so it can be undone as one step */
  onBeginInteraction?: () => void;
  onEndInteraction?: () => void;
  ref?: Ref<DesignCanvasHandle>;
  // Context menu actions
  onCopy: () => void;
  onCut: () => void;
  onPaste: () => void;
  onDuplicate: () => void;
  onDelete: () => void;
  onBringToFront: () => void;
  onSendToBack: () => void;
  onBringForward: () => void;
  onSendBackward: () => void;
  onToggleLock: (id: string) => void;
  onSelectAll: () => void;
  onSaveAsTemplate?: (widgetId: string) => void;
  // Alignment
  onAlign: (direction: 'left' | 'right' | 'top' | 'bottom' | 'center-h' | 'center-v') => void;
  onDistribute: (direction: 'horizontal' | 'vertical') => void;
}

const COL_COUNT = 12;
const ROW_HEIGHT = 80;
const GAP = 16;
/** Padding around the grid (Tailwind p-4) */
const GRID_PADDING = 16;
/** Pointer movement (px) before a press on a widget becomes a drag */
const DRAG_THRESHOLD = 4;
/** Where a palette widget is held, from its top-left corner (px) */
const PALETTE_GRAB = 20;
/** Outline on the container a dragged widget would drop into */
const DROP_TARGET_CLASS = 'border-dashed border-emerald-400 bg-emerald-400/10';

/** Corner handle for resizing. The 16px square sits inside a larger
 *  invisible area so it is easy to hit with a finger or pen. */
function ResizeHandle({ onPointerDown }: { onPointerDown: (e: React.PointerEvent) => void }) {
  return (
    <div
      data-resize-handle
      className="absolute bottom-0 right-0 w-7 h-7 flex items-end justify-end cursor-se-resize"
      style={{ zIndex: 20, touchAction: 'none' }}
      onPointerDown={onPointerDown}
    >
      <div className="w-4 h-4 bg-blue-500 rounded-tl-md" />
    </div>
  );
}

/** Where each edge/corner handle sits, and how its visible square is placed in
 *  its touch area (handles sit inside the widget, which clips its content). */
const HANDLE_LAYOUT: Record<ResizeDir, { box: React.CSSProperties; dot: string }> = {
  n: { box: { top: 0, left: '50%', marginLeft: -12, width: 24, height: 16 }, dot: 'items-start justify-center' },
  s: { box: { bottom: 0, left: '50%', marginLeft: -12, width: 24, height: 16 }, dot: 'items-end justify-center' },
  e: { box: { right: 0, top: '50%', marginTop: -12, width: 16, height: 24 }, dot: 'items-center justify-end' },
  w: { box: { left: 0, top: '50%', marginTop: -12, width: 16, height: 24 }, dot: 'items-center justify-start' },
  ne: { box: { top: 0, right: 0, width: 24, height: 24 }, dot: 'items-start justify-end' },
  nw: { box: { top: 0, left: 0, width: 24, height: 24 }, dot: 'items-start justify-start' },
  se: { box: { bottom: 0, right: 0, width: 28, height: 28 }, dot: 'items-end justify-end' },
  sw: { box: { bottom: 0, left: 0, width: 24, height: 24 }, dot: 'items-end justify-start' },
};

/** Edge and corner handles for resizing on fixed resolution screens. */
function ResizeHandles({ onPointerDown }: { onPointerDown: (e: React.PointerEvent, dir: ResizeDir) => void }) {
  // Edges first so the corners win where they overlap on small widgets
  const order: ResizeDir[] = ['n', 's', 'e', 'w', ...RESIZE_DIRS.filter(d => d.length === 2)];
  return (
    <>
      {order.map(dir => (
        <div
          key={dir}
          data-resize-handle={dir}
          className={`absolute flex ${HANDLE_LAYOUT[dir].dot}`}
          style={{ ...HANDLE_LAYOUT[dir].box, zIndex: 20, touchAction: 'none', cursor: resizeCursor(dir) }}
          onPointerDown={e => onPointerDown(e, dir)}
        >
          <div className={`bg-blue-500 ring-1 ring-slate-900 ${dir === 'se' ? 'w-3.5 h-3.5' : 'w-2.5 h-2.5'}`} />
        </div>
      ))}
    </>
  );
}

/** Page arrows shown on a carousel container while designing. */
function CarouselPager({ page, pageCount, onChange }: { page: number; pageCount: number; onChange: (page: number) => void }) {
  return (
    <div className="absolute bottom-1 left-1/2 -translate-x-1/2 z-20 flex items-center gap-1.5 bg-slate-900/80 rounded-full px-2 py-1 pointer-events-auto"
      onPointerDown={e => e.stopPropagation()}>
      <button type="button" className="text-slate-400 hover:text-white" title="Previous page"
        onClick={e => { e.stopPropagation(); onChange((page - 1 + pageCount) % pageCount); }}>
        <ChevronLeft size={12} />
      </button>
      <span className="text-[10px] text-slate-300 select-none">
        {page + 1} / {pageCount}
      </span>
      <button type="button" className="text-slate-400 hover:text-white" title="Next page"
        onClick={e => { e.stopPropagation(); onChange((page + 1) % pageCount); }}>
        <ChevronRight size={12} />
      </button>
    </div>
  );
}

function pageOf(w: Widget): number {
  return ((w.props as Record<string, unknown>).page as number) ?? 0;
}

export function DesignCanvas({
  widgets, tagValues, alarms = [], selectedIds, lockedIds, gridSettings, zoom,
  layoutMode, targetResolution,
  onSelect, onSelectMultiple, onClearSelection, onMoveWidget, onResizeWidget,
  onMoveWidgets, onSetWidgetBounds, onReparentWidget, onBeginInteraction, onEndInteraction, ref,
  onCopy, onCut, onPaste, onDuplicate, onDelete,
  onBringToFront, onSendToBack, onBringForward, onSendBackward,
  onToggleLock, onSelectAll, onSaveAsTemplate, onAlign, onDistribute,
}: Props) {
  const isAbsolute = layoutMode === 'absolute';
  const canvasSize = targetResolution ?? FALLBACK_ABSOLUTE_RESOLUTION;
  const scrollRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLDivElement>(null);
  const gridRef = useRef<HTMLDivElement>(null);
  const absRef = useRef<HTMLDivElement>(null);
  // Elements of the container widgets on screen, for finding the drop target
  const containerEls = useRef<Map<string, HTMLDivElement>>(new Map());
  const [dragging, setDragging] = useState<DragState | null>(null);
  const [resizing, setResizing] = useState<ResizeState | null>(null);
  const [contextMenu, setContextMenu] = useState<ContextMenuState | null>(null);
  const [marquee, setMarquee] = useState<MarqueeState | null>(null);
  const [designerPageMap, setDesignerPageMap] = useState<Record<string, number>>({});
  // Container highlighted as the drop target while a widget is dragged over it
  const [dropTargetId, setDropTargetId] = useState<string | null>(null);

  const getColWidth = useCallback(() => {
    if (!canvasRef.current) return 80;
    return (canvasRef.current.clientWidth - GAP * (COL_COUNT - 1)) / COL_COUNT;
  }, []);

  const setContainerEl = useCallback((id: string, el: HTMLDivElement | null) => {
    if (el) containerEls.current.set(id, el);
    else containerEls.current.delete(id);
  }, []);

  /** Container under the pointer (excluding one widget), or null. */
  const containerAt = useCallback((clientX: number, clientY: number, excludeId?: string): string | null => {
    const containers: DropContainer[] = [];
    // Follow widget order so the container drawn on top wins
    for (const w of widgets) {
      if (w.type !== 'container' || w.id === excludeId) continue;
      const el = containerEls.current.get(w.id);
      if (el) containers.push({ id: w.id, rect: el.getBoundingClientRect() });
    }
    return findDropContainer(clientX, clientY, containers);
  }, [widgets]);

  const gridMetrics = useCallback((): GridMetrics | null => {
    const el = gridRef.current;
    if (!el) return null;
    const colWidth = (el.clientWidth - GRID_PADDING * 2 - GAP * (COL_COUNT - 1)) / COL_COUNT;
    return {
      gridRect: el.getBoundingClientRect(), zoom, padding: GRID_PADDING,
      colWidth: colWidth > 0 ? colWidth : getColWidth(), rowHeight: ROW_HEIGHT, gap: GAP, cols: COL_COUNT,
    };
  }, [zoom, getColWidth]);

  const carouselPageFor = useCallback((containerId: string): number | undefined => {
    const c = widgets.find(w => w.id === containerId);
    if ((c?.props as Record<string, unknown> | undefined)?.containerMode !== 'carousel') return undefined;
    return designerPageMap[containerId] ?? 0;
  }, [widgets, designerPageMap]);

  /** Where a widget would land if dropped at this pointer position. */
  const locateDrop = useCallback((clientX: number, clientY: number, opts: DropSize & { grabX?: number; grabY?: number }): DropLocation | null => {
    const surface = isAbsolute ? absRef.current : gridRef.current;
    if (!surface) return null;
    const r = surface.getBoundingClientRect();
    if (clientX < r.left || clientX > r.left + r.width || clientY < r.top || clientY > r.top + r.height) return null;
    const grabX = opts.grabX ?? Math.min(PALETTE_GRAB, opts.wPx / 2);
    const grabY = opts.grabY ?? Math.min(PALETTE_GRAB, opts.hPx / 2);
    const parentId = opts.isContainer ? null : containerAt(clientX, clientY);
    if (isAbsolute) {
      const step = gridSettings.snap ? gridSettings.cellSize : 1;
      // Keep the new widget on the canvas
      const x = Math.max(0, Math.min(canvasSize.width - opts.wPx, snapTo((clientX - r.left) / zoom - grabX, step)));
      const y = Math.max(0, Math.min(canvasSize.height - opts.hPx, snapTo((clientY - r.top) / zoom - grabY, step)));
      return { parentId: parentId ?? undefined, x, y, w: opts.wPx, h: opts.hPx, page: parentId ? carouselPageFor(parentId) : undefined };
    }
    if (parentId) {
      const el = containerEls.current.get(parentId)!;
      const place = placeInContainer({
        clientX, clientY, grabX, grabY, containerRect: el.getBoundingClientRect(), zoom,
        w: opts.wPx, h: opts.hPx, snap: CONTAINER_INNER_GRID,
      });
      return { parentId, ...place, page: carouselPageFor(parentId) };
    }
    const grid = gridMetrics();
    if (!grid) return null;
    const place = placeInGrid({ clientX, clientY, grabX, grabY, wCols: opts.wCols, hRows: opts.hRows, grid });
    return { parentId: undefined, ...place };
  }, [isAbsolute, containerAt, zoom, gridSettings, carouselPageFor, gridMetrics, canvasSize]);

  // Used by the widget palette while it drags a new widget over the canvas,
  // and by the toolbar's Fit button
  useImperativeHandle(ref, () => ({
    previewDrop: (clientX: number, clientY: number, isContainer: boolean) => {
      setDropTargetId(isContainer ? null : containerAt(clientX, clientY));
    },
    clearDrop: () => setDropTargetId(null),
    locateDrop,
    fitZoom: () => {
      const el = scrollRef.current;
      if (!el || !isAbsolute) return null;
      // Leave room for the scroll area's padding (p-4) and the align bar
      const availW = el.clientWidth - 40;
      const availH = el.clientHeight - 40 - (selectedIds.size > 1 ? 52 : 0);
      if (availW <= 0 || availH <= 0) return null;
      return Math.floor(Math.min(availW / canvasSize.width, availH / canvasSize.height, 2) * 100) / 100;
    },
  }), [containerAt, locateDrop, isAbsolute, canvasSize.width, canvasSize.height, selectedIds.size]);

  const handleCanvasPointerDown = (e: React.PointerEvent) => {
    if (e.button !== 0) return; // left click / touch / pen tip only
    if (e.target !== e.currentTarget && !(e.target as HTMLElement).closest('[data-canvas-grid]') && !(e.target as HTMLElement).closest('[data-canvas-absolute]')) return;
    onClearSelection();
    setContextMenu(null);
    // A finger on empty canvas scrolls the page instead of drawing a selection box
    if (e.pointerType === 'touch') return;
    // Start marquee selection
    const rect = canvasRef.current?.getBoundingClientRect();
    if (rect) {
      setMarquee({
        startX: (e.clientX - rect.left) / zoom,
        startY: (e.clientY - rect.top) / zoom,
        currentX: (e.clientX - rect.left) / zoom,
        currentY: (e.clientY - rect.top) / zoom,
      });
    }
  };

  const dragStartedRef = useRef(false);
  // Mirrors dragStartedRef for rendering (the position readout)
  const [dragMoved, setDragMoved] = useState(false);
  const handleWidgetPointerDown = (e: React.PointerEvent<HTMLDivElement>, widget: Widget) => {
    if (e.button !== 0) return;
    e.stopPropagation();
    setContextMenu(null);
    const additive = e.shiftKey || e.ctrlKey || e.metaKey;
    const alreadySelected = selectedIds.has(widget.id);
    // Pressing a widget that is already part of the selection keeps the
    // selection, so the whole group can be dragged on fixed resolution screens.
    const keepGroup = isAbsolute && alreadySelected && !additive && selectedIds.size > 1;
    let nextSelection: Set<string>;
    if (keepGroup) {
      nextSelection = selectedIds;
    } else {
      onSelect(widget.id, additive);
      if (additive) {
        nextSelection = new Set(selectedIds);
        if (alreadySelected) nextSelection.delete(widget.id); else nextSelection.add(widget.id);
      } else {
        nextSelection = new Set([widget.id]);
      }
    }
    // Shift/Ctrl-click that removed the widget from the selection: nothing to drag
    if (!nextSelection.has(widget.id)) return;
    if (lockedIds.has(widget.id)) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const movable = new Set([...nextSelection].filter(id => !lockedIds.has(id)));
    const group = isAbsolute
      ? withContainerChildren(widgets, movable).map(w => ({ id: w.id, x: w.x, y: w.y, w: w.w, h: w.h }))
      : [];
    onBeginInteraction?.();
    dragStartedRef.current = false;
    setDragging({
      id: widget.id, startX: e.clientX, startY: e.clientY, origCol: widget.x, origRow: widget.y,
      grabX: (e.clientX - rect.left) / zoom, grabY: (e.clientY - rect.top) / zoom,
      wPx: rect.width / zoom, hPx: rect.height / zoom, pointerId: e.pointerId,
      group, anchorIds: movable, selectOnClick: keepGroup,
    });
  };

  const handleResizePointerDown = (e: React.PointerEvent, widget: Widget, dir: ResizeDir = 'se') => {
    e.stopPropagation();
    e.preventDefault();
    if (lockedIds.has(widget.id)) return;
    onBeginInteraction?.();
    setResizing({
      id: widget.id, startX: e.clientX, startY: e.clientY,
      origX: widget.x, origY: widget.y, origW: widget.w, origH: widget.h, pointerId: e.pointerId, dir,
    });
  };

  // Context menu
  const handleContextMenu = (e: React.MouseEvent, widgetId: string | null) => {
    e.preventDefault();
    e.stopPropagation();
    if (widgetId && !selectedIds.has(widgetId)) {
      onSelect(widgetId);
    }
    setContextMenu({ x: e.clientX, y: e.clientY, widgetId });
  };

  // Close context menu on click elsewhere
  useEffect(() => {
    if (!contextMenu) return;
    const close = () => setContextMenu(null);
    window.addEventListener('click', close);
    return () => window.removeEventListener('click', close);
  }, [contextMenu]);

  // Drag/resize/marquee pointer events (throttled with requestAnimationFrame).
  // Pointer events cover mouse, touch and pen alike.
  useEffect(() => {
    if (!dragging && !resizing && !marquee) return;

    let rafId: number | null = null;
    let lastEvent: PointerEvent | null = null;
    const activePointer = dragging?.pointerId ?? resizing?.pointerId;

    const processMove = () => {
      rafId = null;
      const e = lastEvent;
      if (!e) return;

      if (dragging) {
        // Ignore tiny movement so a tap or click only selects
        if (!dragStartedRef.current) {
          if (Math.hypot(e.clientX - dragging.startX, e.clientY - dragging.startY) < DRAG_THRESHOLD) return;
          dragStartedRef.current = true;
          setDragMoved(true);
        }
        const dragWidget = widgets.find(w => w.id === dragging.id);
        if (isAbsolute) {
          // Hold Alt to place freely without snapping
          const step = gridSettings.snap && !e.altKey ? gridSettings.cellSize : 1;
          const anchor = dragging.group.find(g => g.id === dragging.id)
            ?? { x: dragging.origCol, y: dragging.origRow, w: dragging.wPx, h: dragging.hPx };
          const d = groupDragDelta({
            anchor, step,
            rawDx: (e.clientX - dragging.startX) / zoom,
            rawDy: (e.clientY - dragging.startY) / zoom,
            boxes: dragging.group.filter(g => dragging.anchorIds.has(g.id)),
            bounds: canvasSize,
          });
          if (onMoveWidgets && dragging.group.length > 0) {
            onMoveWidgets(dragging.group.map(g => ({ id: g.id, x: g.x + d.dx, y: g.y + d.dy })));
          } else {
            onMoveWidget(dragging.id, dragging.origCol + d.dx, dragging.origRow + d.dy);
          }
        } else {
          // Check if this is a container child — use pixel-based movement with fine snapping
          if (dragWidget?.parentId) {
            const dx = (e.clientX - dragging.startX) / zoom;
            const dy = (e.clientY - dragging.startY) / zoom;
            let newX = dragging.origCol + dx;
            let newY = dragging.origRow + dy;
            const snap = CONTAINER_INNER_GRID;
            newX = Math.max(0, Math.round(newX / snap) * snap);
            newY = Math.max(0, Math.round(newY / snap) * snap);
            onMoveWidget(dragging.id, newX, newY);
          } else {
            const colW = getColWidth() + GAP;
            const rowH = ROW_HEIGHT + GAP;
            const dx = (e.clientX - dragging.startX) / zoom;
            const dy = (e.clientY - dragging.startY) / zoom;
            const newCol = Math.max(0, Math.round(dragging.origCol + dx / colW));
            const newRow = Math.max(0, Math.round(dragging.origRow + dy / rowH));
            onMoveWidget(dragging.id, newCol, newRow);
          }
        }
        // Highlight the container the widget would drop into (single widget drags only)
        if (dragWidget && dragWidget.type !== 'container' && onReparentWidget && dragging.anchorIds.size <= 1) {
          const target = containerAt(e.clientX, e.clientY, dragWidget.id);
          setDropTargetId(target && target !== dragWidget.parentId ? target : null);
        }
      }
      if (resizing) {
        if (isAbsolute) {
          const step = gridSettings.snap && !e.altKey ? gridSettings.cellSize : 1;
          const box = resizeBox(
            { x: resizing.origX, y: resizing.origY, w: resizing.origW, h: resizing.origH },
            resizing.dir,
            (e.clientX - resizing.startX) / zoom,
            (e.clientY - resizing.startY) / zoom,
            step,
            canvasSize,
          );
          if (onSetWidgetBounds) onSetWidgetBounds(resizing.id, box);
          else onResizeWidget(resizing.id, box.w, box.h);
        } else {
          // Check if resizing a container child — use pixel-based resize
          const resizeWidget = widgets.find(w => w.id === resizing.id);
          if (resizeWidget?.parentId) {
            const dx = (e.clientX - resizing.startX) / zoom;
            const dy = (e.clientY - resizing.startY) / zoom;
            let newW = resizing.origW + dx;
            let newH = resizing.origH + dy;
            const snap = CONTAINER_INNER_GRID;
            newW = Math.max(40, Math.round(newW / snap) * snap);
            newH = Math.max(40, Math.round(newH / snap) * snap);
            onResizeWidget(resizing.id, newW, newH);
          } else {
            const colW = getColWidth() + GAP;
            const rowH = ROW_HEIGHT + GAP;
            const dx = (e.clientX - resizing.startX) / zoom;
            const dy = (e.clientY - resizing.startY) / zoom;
            const newW = Math.max(1, Math.min(12, Math.round(resizing.origW + dx / colW)));
            const newH = Math.max(1, Math.round(resizing.origH + dy / rowH));
            onResizeWidget(resizing.id, newW, newH);
          }
        }
      }
      if (marquee) {
        const rect = canvasRef.current?.getBoundingClientRect();
        if (rect) {
          setMarquee(prev => prev ? {
            ...prev,
            currentX: (e.clientX - rect.left) / zoom,
            currentY: (e.clientY - rect.top) / zoom,
          } : null);
        }
      }
    };

    const handlePointerMove = (e: PointerEvent) => {
      if (activePointer !== undefined && e.pointerId !== activePointer) return;
      lastEvent = e;
      if (rafId === null) {
        rafId = requestAnimationFrame(processMove);
      }
    };

    // On release, put the dragged widget into the container under the pointer,
    // or take it out of its container when dropped outside any container.
    const finishDrag = (e: PointerEvent) => {
      if (!dragging) return;
      // A click (no drag) on a widget of a multi-selection selects just that widget
      if (!dragStartedRef.current) {
        if (dragging.selectOnClick) onSelect(dragging.id);
        return;
      }
      if (!onReparentWidget || dragging.anchorIds.size > 1) return;
      const w = widgets.find(ww => ww.id === dragging.id);
      if (!w || w.type === 'container') return;
      const target = containerAt(e.clientX, e.clientY, w.id);
      if (target === (w.parentId ?? null)) return;
      if (isAbsolute) {
        // Fixed resolution screens keep canvas pixels, so only the parent changes
        const step = gridSettings.snap && !e.altKey ? gridSettings.cellSize : 1;
        const anchor = { x: dragging.origCol, y: dragging.origRow, w: w.w, h: w.h };
        const d = groupDragDelta({
          anchor, step,
          rawDx: (e.clientX - dragging.startX) / zoom,
          rawDy: (e.clientY - dragging.startY) / zoom,
          boxes: [anchor], bounds: canvasSize,
        });
        onReparentWidget(w.id, target ?? undefined, {
          x: anchor.x + d.dx, y: anchor.y + d.dy, page: target ? carouselPageFor(target) : undefined,
        });
        return;
      }
      if (target) {
        const el = containerEls.current.get(target);
        if (!el) return;
        const place = placeInContainer({
          clientX: e.clientX, clientY: e.clientY, grabX: dragging.grabX, grabY: dragging.grabY,
          containerRect: el.getBoundingClientRect(), zoom, w: dragging.wPx, h: dragging.hPx, snap: CONTAINER_INNER_GRID,
        });
        onReparentWidget(w.id, target, { ...place, page: carouselPageFor(target) });
        return;
      }
      const grid = gridMetrics();
      if (!grid) return;
      const place = placeInGrid({
        clientX: e.clientX, clientY: e.clientY, grabX: dragging.grabX, grabY: dragging.grabY,
        wCols: pxToSpan(dragging.wPx, grid.colWidth, GAP), hRows: pxToSpan(dragging.hPx, ROW_HEIGHT, GAP), grid,
      });
      onReparentWidget(w.id, undefined, place);
    };

    const handlePointerUp = (e: PointerEvent) => {
      if (activePointer !== undefined && e.pointerId !== activePointer) return;
      // Apply the last pointer position, so the result matches what was shown
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        processMove();
      }
      finishDrag(e);
      if (marquee) {
        // Calculate which widgets intersect the marquee
        const mx1 = Math.min(marquee.startX, marquee.currentX);
        const my1 = Math.min(marquee.startY, marquee.currentY);
        const mx2 = Math.max(marquee.startX, marquee.currentX);
        const my2 = Math.max(marquee.startY, marquee.currentY);
        // Only select if marquee is large enough (> 5px)
        if (mx2 - mx1 > 5 || my2 - my1 > 5) {
          let ids: string[];
          if (isAbsolute) {
            ids = widgets.filter(w => {
              const wx1 = w.x;
              const wy1 = w.y;
              const wx2 = w.x + w.w;
              const wy2 = w.y + w.h;
              return wx1 < mx2 && wx2 > mx1 && wy1 < my2 && wy2 > my1;
            }).map(w => w.id);
          } else {
            const colW = getColWidth() + GAP;
            const rowH = ROW_HEIGHT + GAP;
            ids = widgets.filter(w => {
              const wx1 = w.x * colW;
              const wy1 = w.y * rowH;
              const wx2 = wx1 + w.w * colW - GAP;
              const wy2 = wy1 + w.h * rowH - GAP;
              return wx1 < mx2 && wx2 > mx1 && wy1 < my2 && wy2 > my1;
            }).map(w => w.id);
          }
          if (ids.length > 0) onSelectMultiple(ids);
        }
        setMarquee(null);
      }
      endGesture();
    };

    // The browser took the pointer over (e.g. a touch turned into scrolling)
    const handlePointerCancel = (e: PointerEvent) => {
      if (activePointer !== undefined && e.pointerId !== activePointer) return;
      if (rafId !== null) {
        cancelAnimationFrame(rafId);
        rafId = null;
      }
      setMarquee(null);
      endGesture();
    };

    const endGesture = () => {
      if (dragging || resizing) onEndInteraction?.();
      setDragging(null);
      setResizing(null);
      setDropTargetId(null);
      setDragMoved(false);
    };

    window.addEventListener('pointermove', handlePointerMove);
    window.addEventListener('pointerup', handlePointerUp);
    window.addEventListener('pointercancel', handlePointerCancel);
    return () => {
      if (rafId !== null) cancelAnimationFrame(rafId);
      window.removeEventListener('pointermove', handlePointerMove);
      window.removeEventListener('pointerup', handlePointerUp);
      window.removeEventListener('pointercancel', handlePointerCancel);
    };
  }, [dragging, resizing, marquee, zoom, getColWidth, onMoveWidget, onResizeWidget, onSelectMultiple, widgets, isAbsolute, gridSettings,
    containerAt, carouselPageFor, gridMetrics, onReparentWidget, onEndInteraction, onMoveWidgets, onSetWidgetBounds, onSelect, canvasSize]);

  const hasMultipleSelected = selectedIds.size > 1;

  const widgetById = useMemo(() => new Map(widgets.map(w => [w.id, w])), [widgets]);

  // Live position/size of the widget being dragged or resized (fixed resolution screens)
  const readoutId = isAbsolute ? (resizing?.id ?? (dragging && dragMoved ? dragging.id : null)) : null;
  const readout = readoutId ? widgetById.get(readoutId) ?? null : null;

  // Memoize grid overlay style to avoid recalculating CSS gradient on every render
  const gridStyle = useMemo(() => ({
    backgroundImage: `
      linear-gradient(to right, #475569 1px, transparent 1px),
      linear-gradient(to bottom, #475569 1px, transparent 1px)
    `,
    backgroundSize: `${gridSettings.cellSize}px ${gridSettings.cellSize}px`,
  }), [gridSettings.cellSize]);

  return (
    <div ref={scrollRef} className="flex-1 overflow-auto bg-slate-950 p-4 flex flex-col select-none touch-manipulation">
      {/* Alignment toolbar - shows when multiple selected */}
      {hasMultipleSelected && (
        <div className="flex items-center gap-1 mb-2 px-1">
          <span className="text-[10px] text-slate-500 mr-1">Align:</span>
          {(['left', 'center-h', 'right', 'top', 'center-v', 'bottom'] as const).map(dir => (
            <button key={dir} onClick={() => onAlign(dir)}
              className="px-2 py-1 min-h-[44px] rounded text-xs text-slate-400 hover:text-slate-200 hover:bg-slate-800"
              title={`Align ${dir}`}>
              {dir === 'left' ? 'L' : dir === 'right' ? 'R' : dir === 'top' ? 'T' : dir === 'bottom' ? 'B' : dir === 'center-h' ? 'CH' : 'CV'}
            </button>
          ))}
          <div className="w-px h-4 bg-slate-700 mx-1" />
          <span className="text-[10px] text-slate-500 mr-1">Distribute:</span>
          <button onClick={() => onDistribute('horizontal')}
            className="px-2 py-1 min-h-[44px] rounded text-xs text-slate-400 hover:text-slate-200 hover:bg-slate-800"
            title="Distribute horizontally">H</button>
          <button onClick={() => onDistribute('vertical')}
            className="px-2 py-1 min-h-[44px] rounded text-xs text-slate-400 hover:text-slate-200 hover:bg-slate-800"
            title="Distribute vertically">V</button>
        </div>
      )}

      <div className="flex-1 relative">
        <div
          ref={canvasRef}
          className="relative"
          style={{
            transform: `scale(${zoom})`,
            transformOrigin: 'top left',
            minHeight: '600px',
          }}
          onPointerDown={handleCanvasPointerDown}
          onContextMenu={e => handleContextMenu(e, null)}
        >
          {/* Grid overlay */}
          {gridSettings.visible && (
            <div
              className="absolute inset-0 pointer-events-none opacity-10"
              style={gridStyle}
            />
          )}

          {/* Widget layout */}
          {isAbsolute ? (
            /* Absolute positioning layout */
            <div
              ref={absRef}
              data-canvas-absolute
              className="relative bg-slate-900 ring-1 ring-slate-700 rounded"
              style={{
                width: canvasSize.width,
                height: canvasSize.height,
              }}
            >
              {widgets.map((w, index) => {
                // Children of a carousel container show only on the page being edited
                const parent = w.parentId ? widgetById.get(w.parentId) : undefined;
                if (parent && (parent.props as Record<string, unknown>).containerMode === 'carousel'
                  && pageOf(w) !== (designerPageMap[parent.id] ?? 0)) return null;
                const isSelected = selectedIds.has(w.id);
                const isLocked = lockedIds.has(w.id);
                const isDropTarget = dropTargetId === w.id;
                const isCarousel = w.type === 'container' && (w.props as Record<string, unknown>).containerMode === 'carousel';
                const carouselPageCount = isCarousel
                  ? Math.max(1, widgets.reduce((max, c) => (c.parentId === w.id ? Math.max(max, pageOf(c) + 1) : max), 0))
                  : 0;
                return (
                  <div
                    key={w.id}
                    ref={w.type === 'container' ? el => setContainerEl(w.id, el) : undefined}
                    data-widget-id={w.id}
                    className={`absolute group overflow-hidden ${dragging?.id === w.id ? 'opacity-70' : ''}`}
                    style={{
                      left: w.x,
                      top: w.y,
                      width: w.w,
                      height: w.h,
                      zIndex: index,
                      cursor: isLocked ? 'default' : 'move',
                      touchAction: 'none',
                    }}
                    onPointerDown={e => handleWidgetPointerDown(e, w)}
                    onContextMenu={e => handleContextMenu(e, w.id)}
                  >
                    <div className={`absolute inset-0 rounded-xl pointer-events-none border-2 transition-colors ${
                      isDropTarget ? DROP_TARGET_CLASS : isSelected ? 'border-blue-500' : 'border-transparent group-hover:border-blue-500/30'
                    }`} style={{ zIndex: isDropTarget ? 30 : 10 }} />
                    {isLocked && (
                      <div className="absolute top-1 right-1 bg-yellow-600/80 rounded p-0.5" style={{ zIndex: 20 }}>
                        <Lock size={10} className="text-white" />
                      </div>
                    )}
                    {isSelected && !isLocked && selectedIds.size === 1 && (
                      <ResizeHandles onPointerDown={(e, dir) => handleResizePointerDown(e, w, dir)} />
                    )}
                    <div className="h-full pointer-events-none">
                      <WidgetRenderer widget={w} tagValues={tagValues} alarms={alarms} />
                    </div>
                    {isCarousel && (
                      <CarouselPager
                        page={Math.min(designerPageMap[w.id] ?? 0, carouselPageCount - 1)}
                        pageCount={carouselPageCount}
                        onChange={page => setDesignerPageMap(prev => ({ ...prev, [w.id]: page }))}
                      />
                    )}
                  </div>
                );
              })}
              {/* Position / size readout while dragging or resizing */}
              {readout && (
                <div
                  data-testid="designer-readout"
                  className="absolute pointer-events-none px-1.5 py-0.5 rounded bg-blue-600 text-white text-[11px] font-mono whitespace-nowrap shadow"
                  style={{
                    left: readout.x,
                    top: readout.y >= 24 ? readout.y - 22 : readout.y + readout.h + 4,
                    zIndex: widgets.length + 40,
                  }}
                >
                  {readout.x}, {readout.y} · {readout.w} × {readout.h}
                </div>
              )}
            </div>
          ) : (
            /* CSS Grid layout */
            <div
              ref={gridRef}
              data-canvas-grid
              className="grid gap-4 relative bg-slate-900 ring-1 ring-slate-700 rounded p-4"
              style={{
                gridTemplateColumns: `repeat(${COL_COUNT}, 1fr)`,
                gridAutoRows: `${ROW_HEIGHT}px`,
              }}
            >
              {widgets.filter(w => !w.parentId).map((w) => {
                const isSelected = selectedIds.has(w.id);
                const isLocked = lockedIds.has(w.id);
                const isContainer = w.type === 'container';
                const isCarousel = isContainer && (w.props as Record<string, unknown>).containerMode === 'carousel';
                const activePage = isCarousel ? (designerPageMap[w.id] ?? 0) : undefined;
                const allChildren = isContainer ? widgets.filter(c => c.parentId === w.id) : [];
                const children = isCarousel
                  ? allChildren.filter(c => ((c.props as Record<string, unknown>).page as number ?? 0) === activePage)
                  : allChildren;
                const carouselPageCount = isCarousel
                  ? Math.max(1, allChildren.reduce((max, c) => Math.max(max, ((c.props as Record<string, unknown>).page as number ?? 0) + 1), 0))
                  : 0;
                const isDropTarget = dropTargetId === w.id;
                return (
                  <div
                    key={w.id}
                    ref={isContainer ? el => setContainerEl(w.id, el) : undefined}
                    data-widget-id={w.id}
                    className={`relative group ${dragging?.id === w.id ? 'opacity-70' : ''}`}
                    style={{
                      gridColumn: `${w.x + 1} / span ${w.w}`,
                      gridRow: `${w.y + 1} / span ${w.h}`,
                      cursor: isLocked ? 'default' : 'move',
                      touchAction: 'none',
                    }}
                    onPointerDown={e => handleWidgetPointerDown(e, w)}
                    onContextMenu={e => handleContextMenu(e, w.id)}
                  >
                    <div className={`absolute inset-0 rounded-xl pointer-events-none border-2 transition-colors ${
                      isDropTarget ? `z-30 ${DROP_TARGET_CLASS}` : `z-10 ${isSelected ? 'border-blue-500' : 'border-transparent group-hover:border-blue-500/30'}`
                    }`} />
                    {isLocked && (
                      <div className="absolute top-1 right-1 z-20 bg-yellow-600/80 rounded p-0.5">
                        <Lock size={10} className="text-white" />
                      </div>
                    )}
                    {isSelected && !isLocked && (
                      <ResizeHandle onPointerDown={e => handleResizePointerDown(e, w)} />
                    )}
                    <div className={`h-full ${isContainer ? '' : 'pointer-events-none'}`}>
                      <WidgetRenderer widget={w} tagValues={tagValues} alarms={alarms} />
                    </div>
                    {/* Carousel page navigator (design mode) */}
                    {isCarousel && (
                      <CarouselPager
                        page={activePage ?? 0}
                        pageCount={carouselPageCount}
                        onChange={page => setDesignerPageMap(prev => ({ ...prev, [w.id]: page }))}
                      />
                    )}
                    {/* Render container children with pixel-based positioning inside the container */}
                    {children.map((child) => {
                      const childSelected = selectedIds.has(child.id);
                      const childLocked = lockedIds.has(child.id);
                      return (
                        <div
                          key={child.id}
                          data-widget-id={child.id}
                          className={`absolute group/child ${dragging?.id === child.id ? 'opacity-70' : ''}`}
                          style={{
                            left: child.x,
                            top: child.y,
                            width: child.w,
                            height: child.h,
                            zIndex: 15,
                            cursor: childLocked ? 'default' : 'move',
                            touchAction: 'none',
                          }}
                          onPointerDown={e => handleWidgetPointerDown(e, child)}
                          onContextMenu={e => handleContextMenu(e, child.id)}
                        >
                          <div className={`absolute inset-0 rounded-lg pointer-events-none border-2 transition-colors ${
                            childSelected ? 'border-blue-500' : 'border-transparent group-hover/child:border-blue-500/30'
                          }`} style={{ zIndex: 10 }} />
                          {childLocked && (
                            <div className="absolute top-1 right-1 bg-yellow-600/80 rounded p-0.5" style={{ zIndex: 20 }}>
                              <Lock size={10} className="text-white" />
                            </div>
                          )}
                          {childSelected && !childLocked && (
                            <ResizeHandle onPointerDown={e => handleResizePointerDown(e, child)} />
                          )}
                          <div className="h-full pointer-events-none">
                            <WidgetRenderer widget={child} tagValues={tagValues} alarms={alarms} />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                );
              })}
            </div>
          )}

          {/* Marquee selection rectangle */}
          {marquee && (
            <div
              className="absolute border border-blue-400 bg-blue-400/10 pointer-events-none z-30"
              style={{
                left: Math.min(marquee.startX, marquee.currentX),
                top: Math.min(marquee.startY, marquee.currentY),
                width: Math.abs(marquee.currentX - marquee.startX),
                height: Math.abs(marquee.currentY - marquee.startY),
              }}
            />
          )}

          {/* Empty state */}
          {widgets.length === 0 && (
            <div className="absolute inset-0 flex items-center justify-center text-slate-500 pointer-events-none">
              <p className="text-sm">Drag widgets from the palette to get started</p>
            </div>
          )}
        </div>

        {/* Context menu */}
        {contextMenu && (
          <div
            className="fixed bg-slate-800 border border-slate-600 rounded-lg shadow-xl py-1 z-50 min-w-[180px]"
            style={{ left: contextMenu.x, top: contextMenu.y }}
            onClick={() => setContextMenu(null)}
          >
            {contextMenu.widgetId ? (
              <>
                <ContextMenuItem label="Cut" shortcut="Ctrl+X" onClick={onCut} />
                <ContextMenuItem label="Copy" shortcut="Ctrl+C" onClick={onCopy} />
                <ContextMenuItem label="Paste" shortcut="Ctrl+V" onClick={onPaste} />
                <ContextMenuItem label="Duplicate" shortcut="Ctrl+D" onClick={onDuplicate} />
                <ContextMenuDivider />
                <ContextMenuItem label="Bring to Front" shortcut="Ctrl+Shift+]" onClick={onBringToFront} />
                <ContextMenuItem label="Bring Forward" shortcut="Ctrl+]" onClick={onBringForward} />
                <ContextMenuItem label="Send Backward" shortcut="Ctrl+[" onClick={onSendBackward} />
                <ContextMenuItem label="Send to Back" shortcut="Ctrl+Shift+[" onClick={onSendToBack} />
                <ContextMenuDivider />
                <ContextMenuItem
                  label={lockedIds.has(contextMenu.widgetId) ? 'Unlock Position' : 'Lock Position'}
                  onClick={() => contextMenu.widgetId && onToggleLock(contextMenu.widgetId)}
                />
                {onSaveAsTemplate && contextMenu.widgetId && (() => {
                  const cw = widgets.find(ww => ww.id === contextMenu.widgetId);
                  return cw?.type === 'container' ? (
                    <>
                      <ContextMenuDivider />
                      <ContextMenuItem label="Save as Template" onClick={() => onSaveAsTemplate(contextMenu.widgetId!)} />
                    </>
                  ) : null;
                })()}
                <ContextMenuDivider />
                <ContextMenuItem label="Delete" shortcut="Del" onClick={onDelete} danger />
              </>
            ) : (
              <>
                <ContextMenuItem label="Paste" shortcut="Ctrl+V" onClick={onPaste} />
                <ContextMenuItem label="Select All" shortcut="Ctrl+A" onClick={onSelectAll} />
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function ContextMenuItem({ label, shortcut, onClick, danger }: {
  label: string; shortcut?: string; onClick: () => void; danger?: boolean;
}) {
  return (
    <button
      onClick={onClick}
      className={`w-full text-left px-3 py-2 min-h-[44px] text-sm flex items-center justify-between hover:bg-slate-700 transition-colors ${
        danger ? 'text-red-400' : 'text-slate-300'
      }`}
    >
      <span>{label}</span>
      {shortcut && <span className="text-[10px] text-slate-500 ml-4">{shortcut}</span>}
    </button>
  );
}

function ContextMenuDivider() {
  return <div className="h-px bg-slate-700 my-1" />;
}
