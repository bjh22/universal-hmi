/**
 * Dragging widgets into and out of containers on the designer canvas, with
 * pointer events (mouse, touch and pen).
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent, act } from '@testing-library/react';
import { createRef } from 'react';
import type { Widget, LayoutMode } from '../../../types';

vi.mock('../../widgets/WidgetRenderer', () => ({ WidgetRenderer: () => null }));

import { DesignCanvas, type DesignCanvasHandle } from '../DesignCanvas';
import type { GridSettings } from '../../../hooks/useDesignMode';

const gridSettings: GridSettings = { cellSize: 20, visible: false, snap: true, canvasWidth: 1280, canvasHeight: 800 };

const container: Widget = { id: 'c', type: 'container', x: 4, y: 0, w: 6, h: 4, props: {} };

function renderCanvas(widgets: Widget[], layoutMode: LayoutMode = 'grid') {
  const handlers = {
    onSelect: vi.fn(), onSelectMultiple: vi.fn(), onClearSelection: vi.fn(),
    onMoveWidget: vi.fn(), onResizeWidget: vi.fn(), onReparentWidget: vi.fn(),
    onBeginInteraction: vi.fn(), onEndInteraction: vi.fn(),
  };
  const noop = () => {};
  const ref = createRef<DesignCanvasHandle>();
  const utils = render(
    <DesignCanvas
      ref={ref}
      widgets={widgets}
      tagValues={{}}
      selectedIds={new Set()}
      lockedIds={new Set()}
      gridSettings={gridSettings}
      zoom={1}
      layoutMode={layoutMode}
      targetResolution={layoutMode === 'absolute' ? { width: 1280, height: 800 } : null}
      {...handlers}
      onCopy={noop} onCut={noop} onPaste={noop} onDuplicate={noop} onDelete={noop}
      onBringToFront={noop} onSendToBack={noop} onBringForward={noop} onSendBackward={noop}
      onToggleLock={noop} onSelectAll={noop} onAlign={noop} onDistribute={noop}
    />,
  );
  const el = (id: string) => utils.container.querySelector(`[data-widget-id="${id}"]`) as HTMLElement;
  return { ...utils, handlers, ref, el };
}

function setRect(el: Element, rect: { left: number; top: number; width: number; height: number }) {
  el.getBoundingClientRect = () => ({
    ...rect, x: rect.left, y: rect.top, right: rect.left + rect.width, bottom: rect.top + rect.height,
    toJSON: () => rect,
  }) as DOMRect;
}

/** Wait for the canvas's animation frame to run */
const nextFrame = () => act(() => new Promise(r => setTimeout(r, 40)));

beforeEach(() => {
  vi.clearAllMocks();
});

describe('DesignCanvas drag into containers', () => {
  it('drops a widget into the container under the pointer, where it was let go', async () => {
    const gauge: Widget = { id: 'a', type: 'gauge', x: 0, y: 0, w: 2, h: 1, props: {} };
    const { el, handlers } = renderCanvas([container, gauge]);
    setRect(el('a'), { left: 0, top: 0, width: 100, height: 80 });
    setRect(el('c'), { left: 300, top: 0, width: 400, height: 300 });

    fireEvent.pointerDown(el('a'), { clientX: 10, clientY: 10, pointerId: 1, button: 0 });
    expect(handlers.onBeginInteraction).toHaveBeenCalledTimes(1);
    fireEvent.pointerMove(window, { clientX: 350, clientY: 50, pointerId: 1 });
    await nextFrame();
    // The container is highlighted as the drop target
    expect(el('c').querySelector('.border-dashed')).not.toBeNull();

    fireEvent.pointerUp(window, { clientX: 350, clientY: 50, pointerId: 1 });
    expect(handlers.onReparentWidget).toHaveBeenCalledWith('a', 'c', { x: 40, y: 40, w: 100, h: 80, page: undefined });
    expect(handlers.onEndInteraction).toHaveBeenCalledTimes(1);
    expect(el('c').querySelector('.border-dashed')).toBeNull();
  });

  it('drops onto the page of a carousel that is showing', async () => {
    const carousel: Widget = { ...container, props: { containerMode: 'carousel' } };
    const gauge: Widget = { id: 'a', type: 'gauge', x: 0, y: 0, w: 2, h: 1, props: {} };
    const { el, handlers } = renderCanvas([carousel, gauge]);
    setRect(el('a'), { left: 0, top: 0, width: 100, height: 80 });
    setRect(el('c'), { left: 300, top: 0, width: 400, height: 300 });
    fireEvent.pointerDown(el('a'), { clientX: 10, clientY: 10, pointerId: 1, button: 0 });
    fireEvent.pointerMove(window, { clientX: 350, clientY: 50, pointerId: 1 });
    await nextFrame();
    fireEvent.pointerUp(window, { clientX: 350, clientY: 50, pointerId: 1 });
    expect(handlers.onReparentWidget).toHaveBeenCalledWith('a', 'c', expect.objectContaining({ page: 0 }));
  });

  it('takes a widget out of its container when it is dropped on the grid', async () => {
    const child: Widget = { id: 'a', type: 'gauge', parentId: 'c', x: 16, y: 16, w: 100, h: 60, props: {} };
    const { el, container: root, handlers } = renderCanvas([container, child]);
    const grid = root.querySelector('[data-canvas-grid]') as HTMLElement;
    Object.defineProperty(grid, 'clientWidth', { value: 1000 });
    setRect(grid, { left: 0, top: 0, width: 1000, height: 600 });
    setRect(el('c'), { left: 300, top: 16, width: 400, height: 300 });
    setRect(el('a'), { left: 316, top: 32, width: 100, height: 60 });

    fireEvent.pointerDown(el('a'), { clientX: 326, clientY: 42, pointerId: 1, button: 0 });
    fireEvent.pointerMove(window, { clientX: 100, clientY: 220, pointerId: 1 });
    await nextFrame();
    fireEvent.pointerUp(window, { clientX: 100, clientY: 220, pointerId: 1 });

    expect(handlers.onReparentWidget).toHaveBeenCalledTimes(1);
    const [id, parentId, place] = handlers.onReparentWidget.mock.calls[0];
    expect(id).toBe('a');
    expect(parentId).toBeUndefined();
    // Column 0 or 1, row 2, in grid cells (one cell wide for a 100px widget)
    expect(place).toMatchObject({ y: 2, w: 1, h: 1 });
    expect(place.x).toBeLessThanOrEqual(1);
  });

  it('only selects a widget when the pointer barely moves', async () => {
    const gauge: Widget = { id: 'a', type: 'gauge', x: 0, y: 0, w: 2, h: 1, props: {} };
    const { el, handlers } = renderCanvas([container, gauge]);
    setRect(el('a'), { left: 0, top: 0, width: 100, height: 80 });
    setRect(el('c'), { left: 0, top: 0, width: 400, height: 300 });
    fireEvent.pointerDown(el('a'), { clientX: 10, clientY: 10, pointerId: 1, button: 0, pointerType: 'touch' });
    fireEvent.pointerMove(window, { clientX: 12, clientY: 11, pointerId: 1 });
    await nextFrame();
    fireEvent.pointerUp(window, { clientX: 12, clientY: 11, pointerId: 1 });
    expect(handlers.onSelect).toHaveBeenCalledWith('a', false);
    expect(handlers.onMoveWidget).not.toHaveBeenCalled();
    expect(handlers.onReparentWidget).not.toHaveBeenCalled();
  });

  it('ends the drag without dropping when the browser cancels the pointer', async () => {
    const gauge: Widget = { id: 'a', type: 'gauge', x: 0, y: 0, w: 2, h: 1, props: {} };
    const { el, handlers } = renderCanvas([container, gauge]);
    setRect(el('a'), { left: 0, top: 0, width: 100, height: 80 });
    setRect(el('c'), { left: 300, top: 0, width: 400, height: 300 });
    fireEvent.pointerDown(el('a'), { clientX: 10, clientY: 10, pointerId: 1, button: 0 });
    fireEvent.pointerMove(window, { clientX: 350, clientY: 50, pointerId: 1 });
    await nextFrame();
    fireEvent.pointerCancel(window, { pointerId: 1 });
    expect(handlers.onReparentWidget).not.toHaveBeenCalled();
    expect(handlers.onEndInteraction).toHaveBeenCalledTimes(1);
  });

  it('keeps canvas pixels when moving into a container on a fixed resolution screen', async () => {
    const box: Widget = { id: 'c', type: 'container', x: 300, y: 0, w: 400, h: 300, props: {} };
    const gauge: Widget = { id: 'a', type: 'gauge', x: 0, y: 0, w: 100, h: 80, props: {} };
    const { el, handlers } = renderCanvas([box, gauge], 'absolute');
    setRect(el('a'), { left: 0, top: 0, width: 100, height: 80 });
    setRect(el('c'), { left: 300, top: 0, width: 400, height: 300 });
    fireEvent.pointerDown(el('a'), { clientX: 10, clientY: 10, pointerId: 1, button: 0 });
    fireEvent.pointerMove(window, { clientX: 350, clientY: 50, pointerId: 1 });
    await nextFrame();
    fireEvent.pointerUp(window, { clientX: 350, clientY: 50, pointerId: 1 });
    expect(handlers.onReparentWidget).toHaveBeenCalledWith('a', 'c', { x: 340, y: 40, page: undefined });
  });

  it('tells the palette where a new widget would land', () => {
    const { el, ref, container: root } = renderCanvas([container]);
    const grid = root.querySelector('[data-canvas-grid]') as HTMLElement;
    setRect(grid, { left: 0, top: 0, width: 1000, height: 600 });
    setRect(el('c'), { left: 300, top: 0, width: 400, height: 300 });
    const size = { isContainer: false, wPx: 120, hPx: 80, wCols: 2, hRows: 1 };

    const inBox = ref.current!.locateDrop(420, 120, size);
    expect(inBox).toMatchObject({ parentId: 'c', w: 120, h: 80 });

    expect(ref.current!.locateDrop(2000, 120, size)).toBeNull();

    // A new container never goes inside another container
    const box = ref.current!.locateDrop(420, 120, { ...size, isContainer: true });
    expect(box?.parentId).toBeUndefined();
  });
});
