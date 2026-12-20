/**
 * absoluteGeometry — pure helpers for moving and resizing widgets on fixed
 * resolution (absolute layout) screens in the designer.
 *
 * All values are unzoomed canvas pixels. Keeping the math here (rather than in
 * DesignCanvas) lets it be unit tested without a DOM.
 */

export interface Bounds {
  width: number;
  height: number;
}

export interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** Which edge or corner of a widget is being dragged to resize it. */
export type ResizeDir = 'n' | 'ne' | 'e' | 'se' | 's' | 'sw' | 'w' | 'nw';

export const RESIZE_DIRS: ResizeDir[] = ['n', 'ne', 'e', 'se', 's', 'sw', 'w', 'nw'];

/** Smallest widget on a fixed resolution screen (px). */
export const MIN_ABS_SIZE = 40;

function snap(value: number, step: number): number {
  return step > 1 ? Math.round(value / step) * step : Math.round(value);
}

/**
 * Limit a move (dx, dy) so every box stays on the canvas. When a box is larger
 * than the canvas, its left/top edge is kept on the canvas.
 */
export function clampDelta(boxes: Box[], dx: number, dy: number, bounds?: Bounds | null): { dx: number; dy: number } {
  if (boxes.length === 0) return { dx, dy };
  let minDx = -Infinity, maxDx = Infinity, minDy = -Infinity, maxDy = Infinity;
  for (const b of boxes) {
    minDx = Math.max(minDx, -b.x);
    minDy = Math.max(minDy, -b.y);
    if (bounds) {
      maxDx = Math.min(maxDx, bounds.width - b.x - b.w);
      maxDy = Math.min(maxDy, bounds.height - b.y - b.h);
    }
  }
  // A box wider/taller than the canvas: keep its left/top edge in view
  if (maxDx < minDx) maxDx = minDx;
  if (maxDy < minDy) maxDy = minDy;
  // `+ 0` turns -0 into 0
  return {
    dx: Math.min(maxDx, Math.max(minDx, dx)) + 0,
    dy: Math.min(maxDy, Math.max(minDy, dy)) + 0,
  };
}

/**
 * Work out the move for a group drag: the grabbed widget's new top-left corner
 * snaps to the grid, and every other widget moves by the same amount.
 */
export function groupDragDelta(opts: {
  anchor: Box;
  rawDx: number;
  rawDy: number;
  step: number;
  boxes: Box[];
  bounds?: Bounds | null;
}): { dx: number; dy: number } {
  const { anchor, rawDx, rawDy, step, boxes, bounds } = opts;
  const dx = snap(anchor.x + rawDx, step) - anchor.x;
  const dy = snap(anchor.y + rawDy, step) - anchor.y;
  return clampDelta(boxes, dx, dy, bounds);
}

/**
 * New box for a widget resized from one edge or corner. The edge being dragged
 * snaps to the grid; the opposite edge stays put. The result is at least
 * MIN_ABS_SIZE and stays on the canvas.
 */
export function resizeBox(orig: Box, dir: ResizeDir, dx: number, dy: number, step: number, bounds?: Bounds | null): Box {
  let left = orig.x;
  let top = orig.y;
  let right = orig.x + orig.w;
  let bottom = orig.y + orig.h;
  const maxRight = bounds ? Math.max(bounds.width, right) : Infinity;
  const maxBottom = bounds ? Math.max(bounds.height, bottom) : Infinity;

  if (dir.includes('e')) {
    right = Math.min(maxRight, Math.max(left + MIN_ABS_SIZE, snap(right + dx, step)));
  }
  if (dir.includes('w')) {
    left = Math.max(0, Math.min(right - MIN_ABS_SIZE, snap(left + dx, step)));
  }
  if (dir.includes('s')) {
    bottom = Math.min(maxBottom, Math.max(top + MIN_ABS_SIZE, snap(bottom + dy, step)));
  }
  if (dir.startsWith('n')) {
    top = Math.max(0, Math.min(bottom - MIN_ABS_SIZE, snap(top + dy, step)));
  }
  return { x: left, y: top, w: right - left, h: bottom - top };
}

/** CSS cursor for a resize handle. */
export function resizeCursor(dir: ResizeDir): string {
  return `${dir}-resize`;
}

/**
 * Space widgets evenly: the gaps between neighbours become equal, keeping the
 * first and last widget where they are. Returns new x (or y) per id.
 */
export function distributeEvenly(boxes: Array<Box & { id: string }>, axis: 'x' | 'y'): Map<string, number> {
  const size = axis === 'x' ? 'w' : 'h';
  const sorted = [...boxes].sort((a, b) => a[axis] - b[axis]);
  const result = new Map<string, number>();
  if (sorted.length < 3) return result;
  const first = sorted[0];
  const last = sorted[sorted.length - 1];
  const span = last[axis] + last[size] - first[axis];
  const total = sorted.reduce((sum, b) => sum + b[size], 0);
  const gap = (span - total) / (sorted.length - 1);
  let pos = first[axis];
  for (const b of sorted) {
    result.set(b.id, Math.round(pos));
    pos += b[size] + gap;
  }
  return result;
}
