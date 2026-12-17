/**
 * Tests for dragging in the designer: one undo step per drag, containers moving
 * with their children, and moving widgets into and out of containers.
 */
import { describe, it, expect } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import { useDesignMode } from '../useDesignMode'
import type { Widget, LayoutMode } from '../../types'

function w(id: string, overrides: Partial<Widget> = {}): Widget {
  return { id, type: 'gauge', x: 0, y: 0, w: 2, h: 2, props: {}, ...overrides }
}

function setup(widgets: Widget[], mode: LayoutMode = 'grid') {
  const hook = renderHook(() => useDesignMode())
  act(() => hook.result.current.enterEditMode(widgets, mode))
  return hook
}

const byId = (ws: Widget[], id: string) => ws.find(x => x.id === id)!

describe('useDesignMode drag interactions', () => {
  it('makes one undo step for a whole drag', () => {
    const { result } = setup([w('a')])
    act(() => result.current.beginInteraction())
    act(() => result.current.moveWidget('a', 1, 0))
    act(() => result.current.moveWidget('a', 2, 0))
    act(() => result.current.moveWidget('a', 3, 1))
    act(() => result.current.endInteraction())
    expect(byId(result.current.widgets, 'a')).toMatchObject({ x: 3, y: 1 })

    act(() => result.current.undo())
    expect(byId(result.current.widgets, 'a')).toMatchObject({ x: 0, y: 0 })
    expect(result.current.canUndo).toBe(false)
  })

  it('makes one undo step for a drag and the drop into a container', () => {
    const { result } = setup([w('c', { type: 'container', w: 6, h: 4 }), w('a', { x: 8 })])
    act(() => result.current.beginInteraction())
    act(() => result.current.moveWidget('a', 2, 1))
    act(() => result.current.reparentWidget('a', 'c', { x: 40, y: 24, w: 120, h: 80 }))
    act(() => result.current.endInteraction())
    expect(byId(result.current.widgets, 'a')).toMatchObject({ parentId: 'c', x: 40, y: 24, w: 120, h: 80 })

    act(() => result.current.undo())
    const a = byId(result.current.widgets, 'a')
    expect(a.parentId).toBeUndefined()
    expect(a).toMatchObject({ x: 8, y: 0, w: 2, h: 2 })
  })

  it('still makes separate undo steps outside a drag', () => {
    const { result } = setup([w('a')])
    act(() => result.current.moveWidget('a', 1, 0))
    act(() => result.current.moveWidget('a', 2, 0))
    act(() => result.current.undo())
    expect(byId(result.current.widgets, 'a').x).toBe(1)
  })

  it('leaves container children in place when a container moves on a grid screen', () => {
    const { result } = setup([w('c', { type: 'container', w: 6, h: 4 }), w('a', { parentId: 'c', x: 16, y: 24, w: 100, h: 60 })])
    act(() => result.current.moveWidget('c', 3, 2))
    // Children are stored relative to the container, so they keep their offsets
    expect(byId(result.current.widgets, 'a')).toMatchObject({ x: 16, y: 24 })
  })

  it('moves container children with the container on a fixed resolution screen', () => {
    const { result } = setup([
      w('c', { type: 'container', x: 100, y: 100, w: 400, h: 300 }),
      w('a', { parentId: 'c', x: 120, y: 140, w: 100, h: 60 }),
    ], 'absolute')
    act(() => result.current.moveWidget('c', 150, 120))
    expect(byId(result.current.widgets, 'a')).toMatchObject({ x: 170, y: 160 })
  })

  it('takes a widget out of its container', () => {
    const { result } = setup([w('c', { type: 'container', w: 6, h: 4 }), w('a', { parentId: 'c', x: 16, y: 24, w: 100, h: 60 })])
    act(() => result.current.reparentWidget('a', undefined, { x: 7, y: 0, w: 2, h: 1 }))
    const a = byId(result.current.widgets, 'a')
    expect(a.parentId).toBeUndefined()
    expect(a).toMatchObject({ x: 7, y: 0, w: 2, h: 1 })
  })

  it('draws a widget that joins a container in front of it', () => {
    const { result } = setup([w('a'), w('c', { type: 'container', w: 6, h: 4 })])
    act(() => result.current.reparentWidget('a', 'c', { x: 8, y: 8 }))
    expect(result.current.widgets.map(x => x.id)).toEqual(['c', 'a'])
  })

  it('puts a widget on the shown page of a carousel and clears the page when it leaves', () => {
    const { result } = setup([
      w('c', { type: 'container', w: 6, h: 4, props: { containerMode: 'carousel' } }),
      w('a'),
    ])
    act(() => result.current.reparentWidget('a', 'c', { x: 8, y: 8, page: 2 }))
    expect(byId(result.current.widgets, 'a').props.page).toBe(2)
    act(() => result.current.reparentWidget('a', undefined, { x: 0, y: 0 }))
    expect(byId(result.current.widgets, 'a').props.page).toBeUndefined()
  })

  it('does not put a container inside a container', () => {
    const { result } = setup([w('c', { type: 'container' }), w('d', { type: 'container' })])
    act(() => result.current.reparentWidget('d', 'c', { x: 8, y: 8 }))
    expect(byId(result.current.widgets, 'd').parentId).toBeUndefined()
  })

  it('does not move a locked widget into a container', () => {
    const { result } = setup([w('c', { type: 'container' }), w('a')])
    act(() => result.current.toggleLock('a'))
    act(() => result.current.reparentWidget('a', 'c', { x: 8, y: 8 }))
    expect(byId(result.current.widgets, 'a').parentId).toBeUndefined()
  })
})
