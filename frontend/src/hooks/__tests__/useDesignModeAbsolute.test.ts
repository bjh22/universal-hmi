/**
 * useDesignMode on fixed resolution (absolute) screens: the default mode,
 * arrow-key nudging, group moves, edge resizes, and copying containers with
 * their children.
 */
import { describe, it, expect } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { useDesignMode } from '../useDesignMode';
import type { Widget } from '../../types';

const canvas = { width: 1000, height: 600 };

function w(id: string, overrides: Partial<Widget> = {}): Widget {
  return { id, type: 'gauge', x: 100, y: 100, w: 100, h: 80, props: {}, ...overrides };
}

function setup(widgets: Widget[], mode?: 'absolute' | 'grid') {
  const hook = renderHook(() => useDesignMode());
  act(() => hook.result.current.enterEditMode(widgets, mode));
  return hook;
}

const byId = (ws: Widget[], id: string) => ws.find(x => x.id === id)!;

describe('useDesignMode — absolute screens', () => {
  it('uses absolute layout when no mode is given', () => {
    const { result } = setup([w('a')]);
    expect(result.current.layoutMode).toBe('absolute');
  });

  describe('nudge', () => {
    it('moves the selection by pixels and stays on the canvas', () => {
      const { result } = setup([w('a', { x: 5 })]);
      act(() => result.current.select('a'));
      act(() => result.current.nudgeSelected(1, 0, canvas));
      expect(byId(result.current.widgets, 'a').x).toBe(6);
      act(() => result.current.nudgeSelected(-20, 0, canvas));
      expect(byId(result.current.widgets, 'a').x).toBe(0);
      act(() => result.current.nudgeSelected(0, 5000, canvas));
      expect(byId(result.current.widgets, 'a').y).toBe(600 - 80);
    });

    it('takes a container\'s children along', () => {
      const { result } = setup([
        w('c', { type: 'container', x: 0, y: 0, w: 400, h: 300 }),
        w('k', { parentId: 'c', x: 20, y: 40 }),
      ]);
      act(() => result.current.select('c'));
      act(() => result.current.nudgeSelected(10, 20, canvas));
      expect(byId(result.current.widgets, 'k')).toMatchObject({ x: 30, y: 60 });
    });

    it('does not move locked widgets', () => {
      const { result } = setup([w('a')]);
      act(() => result.current.select('a'));
      act(() => result.current.toggleLock('a'));
      act(() => result.current.nudgeSelected(10, 10, canvas));
      expect(byId(result.current.widgets, 'a')).toMatchObject({ x: 100, y: 100 });
    });

    it('folds a run of presses into one undo step', () => {
      const { result } = setup([w('a')]);
      act(() => result.current.select('a'));
      act(() => result.current.nudgeSelected(1, 0, canvas));
      act(() => result.current.nudgeSelected(1, 0, canvas));
      act(() => result.current.nudgeSelected(1, 0, canvas));
      expect(byId(result.current.widgets, 'a').x).toBe(103);
      act(() => result.current.undo());
      expect(byId(result.current.widgets, 'a').x).toBe(100);
    });

    it('moves top-level widgets one cell on grid screens', () => {
      const { result } = setup([w('a', { x: 2, y: 1, w: 3, h: 1 })], 'grid');
      act(() => result.current.select('a'));
      act(() => result.current.nudgeSelected(8, 0));
      expect(byId(result.current.widgets, 'a').x).toBe(3);
    });
  });

  it('moves several widgets in one step', () => {
    const { result } = setup([w('a'), w('b', { x: 300 })]);
    act(() => result.current.moveWidgets([{ id: 'a', x: 120, y: 140 }, { id: 'b', x: 320, y: 140 }]));
    expect(byId(result.current.widgets, 'a')).toMatchObject({ x: 120, y: 140 });
    expect(byId(result.current.widgets, 'b')).toMatchObject({ x: 320, y: 140 });
    act(() => result.current.undo());
    expect(byId(result.current.widgets, 'b').x).toBe(300);
  });

  it('sets position and size together, keeping the minimum size', () => {
    const { result } = setup([w('a')]);
    act(() => result.current.setWidgetBounds('a', { x: 60, y: 70, w: 10, h: 200 }));
    expect(byId(result.current.widgets, 'a')).toMatchObject({ x: 60, y: 70, w: 40, h: 200 });
  });

  it('moves a container\'s children when its X/Y is typed in', () => {
    const { result } = setup([
      w('c', { type: 'container', x: 0, y: 0, w: 400, h: 300 }),
      w('k', { parentId: 'c', x: 20, y: 40 }),
    ]);
    act(() => result.current.updateWidget('c', { x: 100 }));
    expect(byId(result.current.widgets, 'k').x).toBe(120);
  });

  it('moves a container\'s children when containers are aligned', () => {
    const { result } = setup([
      w('c', { type: 'container', x: 200, y: 0, w: 300, h: 300 }),
      w('k', { parentId: 'c', x: 220, y: 40 }),
      w('a', { x: 50, y: 400 }),
    ]);
    act(() => result.current.selectMultiple(['c', 'a']));
    act(() => result.current.align('left'));
    expect(byId(result.current.widgets, 'c').x).toBe(50);
    expect(byId(result.current.widgets, 'k').x).toBe(70);
  });

  it('distributes with equal gaps between widgets', () => {
    const { result } = setup([
      w('a', { x: 0, w: 100 }),
      w('b', { x: 120, w: 50 }),
      w('c', { x: 400, w: 100 }),
    ]);
    act(() => result.current.selectAll());
    act(() => result.current.distribute('horizontal'));
    expect(byId(result.current.widgets, 'b').x).toBe(225);
  });

  describe('clipboard with containers', () => {
    const container = () => [
      w('c', { type: 'container', x: 0, y: 0, w: 400, h: 300 }),
      w('k', { parentId: 'c', x: 20, y: 40 }),
    ];

    it('copies a container with its children into a new container', () => {
      const { result } = setup(container());
      act(() => result.current.select('c'));
      act(() => result.current.copySelected());
      act(() => result.current.paste());
      const ws = result.current.widgets;
      expect(ws).toHaveLength(4);
      const newC = ws[2];
      const newK = ws[3];
      expect(newC).toMatchObject({ type: 'container', x: 20, y: 20 });
      expect(newK).toMatchObject({ parentId: newC.id, x: 40, y: 60 });
      // Only the new container is selected; its child comes with it
      expect([...result.current.selectedIds]).toEqual([newC.id]);
    });

    it('cascades repeated pastes', () => {
      const { result } = setup([w('a', { x: 0, y: 0 })]);
      act(() => result.current.select('a'));
      act(() => result.current.copySelected());
      act(() => result.current.paste());
      act(() => result.current.paste());
      expect(result.current.widgets.slice(1).map(x => x.x)).toEqual([20, 40]);
    });

    it('cut takes the children too, and paste puts them back in place', () => {
      const { result } = setup(container());
      act(() => result.current.select('c'));
      act(() => result.current.cutSelected());
      expect(result.current.widgets).toHaveLength(0);
      act(() => result.current.paste());
      const ws = result.current.widgets;
      expect(ws).toHaveLength(2);
      expect(ws[0]).toMatchObject({ x: 0, y: 0 });
      expect(ws[1]).toMatchObject({ parentId: ws[0].id, x: 20, y: 40 });
    });

    it('duplicates a container with its children', () => {
      const { result } = setup(container());
      act(() => result.current.select('c'));
      act(() => result.current.duplicateSelected());
      const ws = result.current.widgets;
      expect(ws).toHaveLength(4);
      expect(ws[3].parentId).toBe(ws[2].id);
    });

    it('keeps a child in its container on grid screens', () => {
      const { result } = setup([
        w('c', { type: 'container', x: 0, y: 0, w: 6, h: 4 }),
        w('k', { parentId: 'c', x: 8, y: 32 }),
      ], 'grid');
      act(() => result.current.select('c'));
      act(() => result.current.duplicateSelected());
      const ws = result.current.widgets;
      expect(ws[2]).toMatchObject({ x: 1, y: 1 });
      expect(ws[3]).toMatchObject({ parentId: ws[2].id, x: 8, y: 32 });
    });
  });
});
