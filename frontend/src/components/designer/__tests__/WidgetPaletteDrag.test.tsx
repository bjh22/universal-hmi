/**
 * The widget palette adds a widget on click, and places one where it is dropped
 * when dragged out (mouse, touch or pen).
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { WidgetPalette, WIDGET_TYPES } from '../WidgetPalette';

function renderPalette() {
  const props = {
    onAddWidget: vi.fn(), onDropWidget: vi.fn(), onDragWidgetMove: vi.fn(), onDragWidgetEnd: vi.fn(),
  };
  render(<WidgetPalette {...props} collapsed={false} onToggleCollapse={() => {}} />);
  const first = WIDGET_TYPES[0];
  const item = screen.getByText(first.label).closest('button')!;
  return { props, item, first };
}

describe('WidgetPalette drag', () => {
  it('adds a widget on a plain click', () => {
    const { props, item, first } = renderPalette();
    fireEvent.pointerDown(item, { clientX: 20, clientY: 20, pointerId: 1, button: 0 });
    fireEvent.pointerUp(item, { clientX: 20, clientY: 20, pointerId: 1 });
    fireEvent.click(item);
    expect(props.onAddWidget).toHaveBeenCalledWith(first);
    expect(props.onDropWidget).not.toHaveBeenCalled();
  });

  it('drops a dragged widget where it is let go, without also adding it on click', () => {
    const { props, item, first } = renderPalette();
    fireEvent.pointerDown(item, { clientX: 20, clientY: 20, pointerId: 1, button: 0 });
    fireEvent.pointerMove(item, { clientX: 300, clientY: 200, pointerId: 1 });
    expect(props.onDragWidgetMove).toHaveBeenCalledWith(first, 300, 200);
    expect(document.querySelector('[data-palette-ghost]')).not.toBeNull();

    fireEvent.pointerUp(item, { clientX: 320, clientY: 210, pointerId: 1 });
    fireEvent.click(item);
    expect(props.onDropWidget).toHaveBeenCalledWith(first, 320, 210);
    expect(props.onAddWidget).not.toHaveBeenCalled();
    expect(document.querySelector('[data-palette-ghost]')).toBeNull();
  });

  it('drops nothing when the browser cancels the drag', () => {
    const { props, item } = renderPalette();
    fireEvent.pointerDown(item, { clientX: 20, clientY: 20, pointerId: 1, button: 0, pointerType: 'touch' });
    fireEvent.pointerMove(item, { clientX: 120, clientY: 25, pointerId: 1 });
    fireEvent.pointerCancel(item, { pointerId: 1 });
    expect(props.onDropWidget).not.toHaveBeenCalled();
    expect(props.onDragWidgetEnd).toHaveBeenCalledTimes(1);
  });
});
