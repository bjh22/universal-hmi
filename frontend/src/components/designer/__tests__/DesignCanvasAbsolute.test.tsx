/**
 * Designer canvas on fixed resolution (absolute) screens: group drag, Alt to
 * skip snapping, edge resizing, the position readout, carousel pages, and
 * fitting the canvas in view.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, act } from '@testing-library/react';
import { createRef } from 'react';
import type { Widget } from '../../../types';

vi.mock('../../widgets/WidgetRenderer', () => ({ WidgetRenderer: () => null }));

import { DesignCanvas, type DesignCanvasHandle } from '../DesignCanvas';
import type { GridSettings } from '../../../hooks/useDesignMode';

const gridSettings: GridSettings = { cellSize: 20, visible: false, snap: true, canvasWidth: 1280, canvasHeight: 800 };

function renderCanvas(widgets: Widget[], selected: string[] = []) {
  const handlers = {
    onSelect: vi.fn(), onSelectMultiple: vi.fn(), onClearSelection: vi.fn(),
    onMoveWidget: vi.fn(), onResizeWidget: vi.fn(), onReparentWidget: vi.fn(),
    onMoveWidgets: vi.fn(), onSetWidgetBounds: vi.fn(),
    onBeginInteraction: vi.fn(), onEndInteraction: vi.fn(),
  };
  const noop = () => {};
  const ref = createRef<DesignCanvasHandle>();
  const utils = render(
    <DesignCanvas
      ref={ref}
      widgets={widgets}
      tagValues={{}}
      selectedIds={new Set(selected)}
      lockedIds={new Set()}
      gridSettings={gridSettings}
      zoom={1}
      layoutMode="absolute"
      targetResolution={{ width: 1280, height: 800 }}
      {...handlers}
      onCopy={noop} onCut={noop} onPaste={noop} onDuplicate={noop} onDelete={noop}
      onBringToFront={noop} onSendToBack={noop} onBringForward={noop} onSendBackward={noop}
      onToggleLock={noop} onSelectAll={noop} onAlign={noop} onDistribute={noop}
    />,
  );
  const el = (id: string) => utils.container.querySelector(`[data-widget-id="${id}"]`) as HTMLElement;
  return { ...utils, handlers, ref, el };
}

const nextFrame = () => act(() => new Promise(r => setTimeout(r, 40)));

const a: Widget = { id: 'a', type: 'gauge', x: 100, y: 100, w: 100, h: 80, props: {} };
const b: Widget = { id: 'b', type: 'gauge', x: 300, y: 100, w: 100, h: 80, props: {} };

beforeEach(() => {
  vi.clearAllMocks();
});

describe('DesignCanvas on fixed resolution screens', () => {
  it('drags the whole selection together, snapped to the grid', async () => {
    const { el, handlers } = renderCanvas([a, b], ['a', 'b']);
    fireEvent.pointerDown(el('a'), { clientX: 110, clientY: 110, pointerId: 1, button: 0 });
    // Pressing a widget already in the selection keeps the selection
    expect(handlers.onSelect).not.toHaveBeenCalled();
    fireEvent.pointerMove(window, { clientX: 143, clientY: 128, pointerId: 1 });
    await nextFrame();
    expect(handlers.onMoveWidgets).toHaveBeenLastCalledWith([
      { id: 'a', x: 140, y: 120 },
      { id: 'b', x: 340, y: 120 },
    ]);
    fireEvent.pointerUp(window, { clientX: 143, clientY: 128, pointerId: 1 });
    // A group drag never moves widgets into containers
    expect(handlers.onReparentWidget).not.toHaveBeenCalled();
    expect(handlers.onEndInteraction).toHaveBeenCalledTimes(1);
  });

  it('a click without dragging on one widget of the selection selects just it', () => {
    const { el, handlers } = renderCanvas([a, b], ['a', 'b']);
    fireEvent.pointerDown(el('b'), { clientX: 310, clientY: 110, pointerId: 1, button: 0 });
    fireEvent.pointerUp(window, { clientX: 310, clientY: 110, pointerId: 1 });
    expect(handlers.onSelect).toHaveBeenCalledWith('b');
    expect(handlers.onMoveWidgets).not.toHaveBeenCalled();
  });

  it('moves the children of a dragged container with it', async () => {
    const c: Widget = { id: 'c', type: 'container', x: 0, y: 0, w: 400, h: 300, props: {} };
    const k: Widget = { id: 'k', type: 'gauge', parentId: 'c', x: 20, y: 40, w: 100, h: 80, props: {} };
    const { el, handlers } = renderCanvas([c, k], ['c']);
    fireEvent.pointerDown(el('c'), { clientX: 200, clientY: 200, pointerId: 1, button: 0 });
    fireEvent.pointerMove(window, { clientX: 240, clientY: 260, pointerId: 1 });
    await nextFrame();
    expect(handlers.onMoveWidgets).toHaveBeenLastCalledWith([
      { id: 'c', x: 40, y: 60 },
      { id: 'k', x: 60, y: 100 },
    ]);
  });

  it('holding Alt moves without snapping', async () => {
    const { el, handlers } = renderCanvas([a]);
    fireEvent.pointerDown(el('a'), { clientX: 110, clientY: 110, pointerId: 1, button: 0 });
    fireEvent.pointerMove(window, { clientX: 143, clientY: 128, pointerId: 1, altKey: true });
    await nextFrame();
    expect(handlers.onMoveWidgets).toHaveBeenLastCalledWith([{ id: 'a', x: 133, y: 118 }]);
  });

  it('keeps a dragged widget on the canvas', async () => {
    const { el, handlers } = renderCanvas([a]);
    fireEvent.pointerDown(el('a'), { clientX: 110, clientY: 110, pointerId: 1, button: 0 });
    fireEvent.pointerMove(window, { clientX: 5000, clientY: -500, pointerId: 1 });
    await nextFrame();
    expect(handlers.onMoveWidgets).toHaveBeenLastCalledWith([{ id: 'a', x: 1180, y: 0 }]);
  });

  it('shows the position and size while dragging', async () => {
    const { el, container } = renderCanvas([a]);
    expect(container.querySelector('[data-testid="designer-readout"]')).toBeNull();
    fireEvent.pointerDown(el('a'), { clientX: 110, clientY: 110, pointerId: 1, button: 0 });
    fireEvent.pointerMove(window, { clientX: 143, clientY: 128, pointerId: 1 });
    await nextFrame();
    expect(container.querySelector('[data-testid="designer-readout"]')?.textContent).toBe('100, 100 · 100 × 80');
    fireEvent.pointerUp(window, { clientX: 143, clientY: 128, pointerId: 1 });
    await nextFrame();
    expect(container.querySelector('[data-testid="designer-readout"]')).toBeNull();
  });

  it('shows edge and corner handles on a single selected widget', () => {
    const { el } = renderCanvas([a, b], ['a']);
    expect(el('a').querySelectorAll('[data-resize-handle]')).toHaveLength(8);
    expect(el('b').querySelectorAll('[data-resize-handle]')).toHaveLength(0);
  });

  it('hides resize handles while several widgets are selected', () => {
    const { el } = renderCanvas([a, b], ['a', 'b']);
    expect(el('a').querySelectorAll('[data-resize-handle]')).toHaveLength(0);
  });

  it('resizes from the left edge, keeping the right edge in place', async () => {
    const { el, handlers } = renderCanvas([a], ['a']);
    const handle = el('a').querySelector('[data-resize-handle="w"]') as HTMLElement;
    fireEvent.pointerDown(handle, { clientX: 100, clientY: 140, pointerId: 1, button: 0 });
    fireEvent.pointerMove(window, { clientX: 61, clientY: 140, pointerId: 1 });
    await nextFrame();
    expect(handlers.onSetWidgetBounds).toHaveBeenLastCalledWith('a', { x: 60, y: 100, w: 140, h: 80 });
    expect(handlers.onMoveWidgets).not.toHaveBeenCalled();
  });

  it('shows one carousel page at a time and pages with the arrows', () => {
    const c: Widget = { id: 'c', type: 'container', x: 0, y: 0, w: 400, h: 300, props: { containerMode: 'carousel' } };
    const k1: Widget = { id: 'k1', type: 'gauge', parentId: 'c', x: 20, y: 40, w: 100, h: 80, props: { page: 0 } };
    const k2: Widget = { id: 'k2', type: 'gauge', parentId: 'c', x: 20, y: 40, w: 100, h: 80, props: { page: 1 } };
    const { el, getByTitle } = renderCanvas([c, k1, k2]);
    expect(el('k1')).not.toBeNull();
    expect(el('k2')).toBeNull();
    fireEvent.click(getByTitle('Next page'));
    expect(el('k1')).toBeNull();
    expect(el('k2')).not.toBeNull();
  });

  it('works out the zoom that fits the canvas in view', () => {
    const { ref, container } = renderCanvas([a]);
    const scroll = container.firstChild as HTMLElement;
    Object.defineProperty(scroll, 'clientWidth', { value: 680 });
    Object.defineProperty(scroll, 'clientHeight', { value: 440 });
    expect(ref.current!.fitZoom()).toBe(0.5);
  });
});
