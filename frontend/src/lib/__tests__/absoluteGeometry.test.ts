/**
 * Geometry for moving and resizing widgets on fixed resolution screens.
 */
import { describe, it, expect } from 'vitest';
import { clampDelta, groupDragDelta, resizeBox, distributeEvenly, MIN_ABS_SIZE } from '../absoluteGeometry';

const canvas = { width: 1000, height: 600 };

describe('clampDelta', () => {
  it('keeps widgets off the left and top edges', () => {
    expect(clampDelta([{ x: 30, y: 10, w: 100, h: 50 }], -100, -100, canvas)).toEqual({ dx: -30, dy: -10 });
  });

  it('keeps widgets inside the right and bottom edges', () => {
    expect(clampDelta([{ x: 850, y: 500, w: 100, h: 50 }], 200, 200, canvas)).toEqual({ dx: 50, dy: 50 });
  });

  it('limits a group by whichever widget reaches an edge first', () => {
    const boxes = [{ x: 0, y: 0, w: 100, h: 100 }, { x: 800, y: 0, w: 150, h: 100 }];
    expect(clampDelta(boxes, 100, 0, canvas).dx).toBe(50);
    expect(clampDelta(boxes, -10, 0, canvas).dx).toBe(0);
  });

  it('keeps the left edge in view for a widget wider than the canvas', () => {
    expect(clampDelta([{ x: 10, y: 0, w: 1200, h: 50 }], 50, 0, canvas).dx).toBe(-10);
  });

  it('only limits the top-left edges when there are no bounds', () => {
    expect(clampDelta([{ x: 10, y: 10, w: 10, h: 10 }], 5000, -50, null)).toEqual({ dx: 5000, dy: -10 });
  });
});

describe('groupDragDelta', () => {
  it('snaps the grabbed widget to the grid and moves the rest by the same amount', () => {
    const anchor = { x: 13, y: 7, w: 100, h: 100 };
    const d = groupDragDelta({ anchor, rawDx: 30, rawDy: 30, step: 20, boxes: [anchor], bounds: canvas });
    expect(anchor.x + d.dx).toBe(40);
    expect(anchor.y + d.dy).toBe(40);
  });

  it('moves by whole pixels when snap is off', () => {
    const anchor = { x: 13, y: 7, w: 100, h: 100 };
    expect(groupDragDelta({ anchor, rawDx: 2.6, rawDy: -1.2, step: 1, boxes: [anchor], bounds: canvas }))
      .toEqual({ dx: 3, dy: -1 });
  });
});

describe('resizeBox', () => {
  const orig = { x: 100, y: 100, w: 200, h: 100 };

  it('grows from the right edge, keeping the left edge', () => {
    expect(resizeBox(orig, 'e', 37, 0, 20, canvas)).toEqual({ x: 100, y: 100, w: 240, h: 100 });
  });

  it('grows from the left edge, keeping the right edge', () => {
    expect(resizeBox(orig, 'w', -41, 0, 20, canvas)).toEqual({ x: 60, y: 100, w: 240, h: 100 });
  });

  it('resizes both axes from a corner', () => {
    expect(resizeBox(orig, 'nw', -20, -20, 1, canvas)).toEqual({ x: 80, y: 80, w: 220, h: 120 });
    expect(resizeBox(orig, 'se', 20, 20, 1, canvas)).toEqual({ x: 100, y: 100, w: 220, h: 120 });
  });

  it('does not change the other axis from a side edge', () => {
    expect(resizeBox(orig, 'n', 50, 50, 1, canvas)).toEqual({ x: 100, y: 150, w: 200, h: 50 });
  });

  it('keeps the minimum size', () => {
    expect(resizeBox(orig, 'w', 500, 0, 1, canvas)).toEqual({ x: 300 - MIN_ABS_SIZE, y: 100, w: MIN_ABS_SIZE, h: 100 });
    expect(resizeBox(orig, 's', 0, -500, 1, canvas).h).toBe(MIN_ABS_SIZE);
  });

  it('stays on the canvas', () => {
    expect(resizeBox(orig, 'nw', -500, -500, 1, canvas)).toEqual({ x: 0, y: 0, w: 300, h: 200 });
    expect(resizeBox(orig, 'se', 5000, 5000, 1, canvas)).toEqual({ x: 100, y: 100, w: 900, h: 500 });
  });
});

describe('distributeEvenly', () => {
  it('makes the gaps between widgets of different widths equal', () => {
    const boxes = [
      { id: 'a', x: 0, y: 0, w: 100, h: 10 },
      { id: 'b', x: 120, y: 0, w: 50, h: 10 },
      { id: 'c', x: 400, y: 0, w: 100, h: 10 },
    ];
    // Span 0..500, widths 250 → two gaps of 125
    const result = distributeEvenly(boxes, 'x');
    expect(result.get('a')).toBe(0);
    expect(result.get('b')).toBe(225);
    expect(result.get('c')).toBe(400);
  });

  it('needs at least three widgets', () => {
    expect(distributeEvenly([{ id: 'a', x: 0, y: 0, w: 1, h: 1 }, { id: 'b', x: 5, y: 0, w: 1, h: 1 }], 'y').size).toBe(0);
  });
});
