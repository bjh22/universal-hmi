/**
 * designerDrop — geometry helpers for dropping widgets in the screen designer:
 * finding the container under the pointer, and turning a pointer position into a
 * widget position inside a container (pixels) or on the 12-column grid (cells).
 *
 * All rects are screen (client) rects from getBoundingClientRect, so they include
 * the designer's zoom. Positions returned are in unzoomed canvas units.
 */

export interface Rect {
  left: number;
  top: number;
  width: number;
  height: number;
}

export interface DropContainer {
  id: string;
  rect: Rect;
}

/** The container under the pointer, or null. Later entries draw on top, so the
 *  last match wins. */
export function findDropContainer(clientX: number, clientY: number, containers: DropContainer[]): string | null {
  let found: string | null = null;
  for (const c of containers) {
    const { left, top, width, height } = c.rect;
    if (clientX >= left && clientX <= left + width && clientY >= top && clientY <= top + height) {
      found = c.id;
    }
  }
  return found;
}

export function snapTo(value: number, step: number): number {
  return step > 0 ? Math.round(value / step) * step : Math.round(value);
}

export interface PixelPlacement {
  x: number;
  y: number;
  w: number;
  h: number;
}

/**
 * Pixel position for a widget dropped inside a container on a grid screen.
 * grabX/grabY are where the pointer holds the widget, measured from its top-left
 * corner (unzoomed px). The widget is shrunk to fit and kept inside the container.
 */
export function placeInContainer(opts: {
  clientX: number;
  clientY: number;
  grabX: number;
  grabY: number;
  containerRect: Rect;
  zoom: number;
  w: number;
  h: number;
  snap: number;
  minSize?: number;
}): PixelPlacement {
  const { clientX, clientY, grabX, grabY, containerRect, zoom, snap } = opts;
  const minSize = opts.minSize ?? 40;
  const innerW = containerRect.width / zoom;
  const innerH = containerRect.height / zoom;
  const w = Math.max(minSize, Math.min(Math.round(opts.w), Math.floor(innerW)));
  const h = Math.max(minSize, Math.min(Math.round(opts.h), Math.floor(innerH)));
  const rawX = (clientX - containerRect.left) / zoom - grabX;
  const rawY = (clientY - containerRect.top) / zoom - grabY;
  const x = Math.max(0, Math.min(snapTo(rawX, snap), Math.max(0, innerW - w)));
  const y = Math.max(0, Math.min(snapTo(rawY, snap), Math.max(0, innerH - h)));
  return { x: Math.round(x), y: Math.round(y), w, h };
}

export interface GridMetrics {
  /** Screen rect of the grid element. */
  gridRect: Rect;
  zoom: number;
  /** Inner padding of the grid element (unzoomed px). */
  padding: number;
  /** Width of one column (unzoomed px, without the gap). */
  colWidth: number;
  rowHeight: number;
  gap: number;
  cols: number;
}

/** How many columns or rows a pixel size covers on the grid (at least 1). */
export function pxToSpan(px: number, cell: number, gap: number): number {
  return Math.max(1, Math.round((px + gap) / (cell + gap)));
}

/**
 * Grid cell for a widget dropped on a grid screen, given its size in columns and
 * rows. The widget is kept inside the 12 columns.
 */
export function placeInGrid(opts: {
  clientX: number;
  clientY: number;
  grabX: number;
  grabY: number;
  wCols: number;
  hRows: number;
  grid: GridMetrics;
}): PixelPlacement {
  const { clientX, clientY, grabX, grabY, grid } = opts;
  const w = Math.max(1, Math.min(grid.cols, Math.round(opts.wCols)));
  const h = Math.max(1, Math.round(opts.hRows));
  const left = (clientX - grid.gridRect.left) / grid.zoom - grid.padding - grabX;
  const top = (clientY - grid.gridRect.top) / grid.zoom - grid.padding - grabY;
  const col = Math.round(left / (grid.colWidth + grid.gap));
  const row = Math.round(top / (grid.rowHeight + grid.gap));
  return {
    x: Math.max(0, Math.min(col, grid.cols - w)),
    y: Math.max(0, row),
    w,
    h,
  };
}
