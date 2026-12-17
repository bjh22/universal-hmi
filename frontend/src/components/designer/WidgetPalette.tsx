/**
 * WidgetPalette — the sidebar panel in the screen designer that lists all
 * available widget types, grouped by category. Clicking a widget adds it to
 * the canvas at a default position and size. A widget can also be dragged
 * (mouse, touch or pen) onto the canvas or into a container.
 *
 * Supports a collapsed mode that shows only icons (saving screen space) and
 * an expanded mode that shows icons with labels.
 *
 * The actual widget type definitions (icons, default sizes, categories) live
 * in widgetTypes.ts — this file handles the UI for browsing and selecting them.
 */
import { useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { WIDGET_TYPES } from './widgetTypes';
import type { WidgetTypeInfo } from './widgetTypes';
export type { WidgetTypeInfo };
export { WIDGET_TYPES };

// Groups widgets into sections for organization in the palette.
// Display = read-only visualizations (gauges, indicators, labels)
// Input = interactive controls (toggles, buttons, inputs)
// Layout = structural elements (containers)
const CATEGORIES = [
  { key: 'display' as const, label: 'Display' },
  { key: 'input' as const, label: 'Input' },
  { key: 'layout' as const, label: 'Layout' },
];

interface Props {
  onAddWidget: (typeInfo: WidgetTypeInfo) => void;
  /** A widget was dragged from the palette and let go at this screen point */
  onDropWidget?: (typeInfo: WidgetTypeInfo, clientX: number, clientY: number) => void;
  /** A widget is being dragged from the palette over this screen point */
  onDragWidgetMove?: (typeInfo: WidgetTypeInfo, clientX: number, clientY: number) => void;
  /** A palette drag ended without a drop (e.g. the browser took over a touch) */
  onDragWidgetEnd?: () => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
}

/** Pointer movement (px) before a press on a palette item becomes a drag */
const DRAG_THRESHOLD = 6;
/** Where the dragged widget is held, from its top-left corner (px) */
const GHOST_GRAB = 20;

interface PaletteDrag {
  wt: WidgetTypeInfo;
  pointerId: number;
  startX: number;
  startY: number;
  active: boolean;
}

export function WidgetPalette({
  onAddWidget, onDropWidget, onDragWidgetMove, onDragWidgetEnd, collapsed, onToggleCollapse,
}: Props) {
  const dragRef = useRef<PaletteDrag | null>(null);
  // A drag ends with a click on the item; this stops that click adding a second widget
  const suppressClickRef = useRef(false);
  const [ghost, setGhost] = useState<{ wt: WidgetTypeInfo; x: number; y: number } | null>(null);

  const endDrag = () => {
    dragRef.current = null;
    setGhost(null);
  };

  // Handlers for one palette item: click to add, or drag to place
  const itemProps = (wt: WidgetTypeInfo) => ({
    onClick: () => {
      if (suppressClickRef.current) {
        suppressClickRef.current = false;
        return;
      }
      onAddWidget(wt);
    },
    onPointerDown: (e: React.PointerEvent<HTMLButtonElement>) => {
      suppressClickRef.current = false;
      if (e.button !== 0 || !onDropWidget) return;
      dragRef.current = { wt, pointerId: e.pointerId, startX: e.clientX, startY: e.clientY, active: false };
      // Keep getting move events after the pointer leaves the item
      try { e.currentTarget.setPointerCapture?.(e.pointerId); } catch { /* not supported */ }
    },
    onPointerMove: (e: React.PointerEvent<HTMLButtonElement>) => {
      const drag = dragRef.current;
      if (!drag || drag.pointerId !== e.pointerId) return;
      if (!drag.active) {
        if (Math.hypot(e.clientX - drag.startX, e.clientY - drag.startY) < DRAG_THRESHOLD) return;
        drag.active = true;
      }
      setGhost({ wt: drag.wt, x: e.clientX, y: e.clientY });
      onDragWidgetMove?.(drag.wt, e.clientX, e.clientY);
    },
    onPointerUp: (e: React.PointerEvent<HTMLButtonElement>) => {
      const drag = dragRef.current;
      if (!drag || drag.pointerId !== e.pointerId) return;
      if (drag.active) {
        suppressClickRef.current = true;
        onDropWidget?.(drag.wt, e.clientX, e.clientY);
      }
      endDrag();
    },
    onPointerCancel: (e: React.PointerEvent<HTMLButtonElement>) => {
      const drag = dragRef.current;
      if (!drag || drag.pointerId !== e.pointerId) return;
      if (drag.active) onDragWidgetEnd?.();
      endDrag();
    },
    // Vertical finger movement still scrolls the palette; sideways movement drags
    style: { touchAction: 'pan-y' } as React.CSSProperties,
  });

  // Follows the pointer while a widget is dragged out of the palette
  const ghostEl = ghost && createPortal(
    <div
      data-palette-ghost
      className="fixed z-50 pointer-events-none flex items-center gap-2 px-3 py-2 rounded-lg bg-slate-800/90 ring-2 ring-blue-500 text-sm text-slate-100 shadow-lg"
      style={{ left: ghost.x - GHOST_GRAB, top: ghost.y - GHOST_GRAB }}
    >
      <ghost.wt.icon size={16} />
      <span>{ghost.wt.label}</span>
    </div>,
    document.body,
  );

  // Collapsed mode: shows only icons to save screen space when the designer
  // doesn't need the full palette. Each icon is a button with a tooltip; click or drag it.
  if (collapsed) {
    return (
      <div className="w-12 bg-slate-900 border-r border-slate-700 flex flex-col items-center py-2 gap-1">
        <button
          onClick={onToggleCollapse}
          className="p-2 rounded hover:bg-slate-800 text-slate-400 text-xs mb-2"
          title="Expand palette"
        >
          &raquo;
        </button>
        {WIDGET_TYPES.map(wt => (
          <button
            key={wt.type}
            {...itemProps(wt)}
            className="p-2.5 min-w-[44px] min-h-[44px] flex items-center justify-center rounded hover:bg-slate-800 text-slate-400 hover:text-slate-200"
            title={wt.label}
          >
            <wt.icon size={16} />
          </button>
        ))}
        {ghostEl}
      </div>
    );
  }

  return (
    <div className="w-52 bg-slate-900 border-r border-slate-700 flex flex-col overflow-y-auto shrink-0">
      <div className="flex items-center justify-between px-3 py-2 border-b border-slate-700">
        <span className="text-xs font-semibold text-slate-300 uppercase tracking-wider">Widgets</span>
        <button
          onClick={onToggleCollapse}
          className="text-slate-400 hover:text-slate-200 text-xs"
          title="Collapse palette"
        >
          &laquo;
        </button>
      </div>
      {CATEGORIES.map(cat => {
        const items = WIDGET_TYPES.filter(w => w.category === cat.key);
        if (items.length === 0) return null;
        return (
          <div key={cat.key} className="px-2 py-2">
            <div className="text-[10px] font-semibold text-slate-500 uppercase tracking-wider mb-1 px-1">
              {cat.label}
            </div>
            {items.map(wt => (
              <button
                key={wt.type}
                {...itemProps(wt)}
                className="flex items-center gap-2 w-full px-2 py-2.5 min-h-[44px] rounded text-sm text-slate-300 hover:bg-slate-800 hover:text-slate-100 transition-colors"
              >
                <wt.icon size={16} />
                <span>{wt.label}</span>
              </button>
            ))}
          </div>
        );
      })}
      {ghostEl}
    </div>
  );
}
