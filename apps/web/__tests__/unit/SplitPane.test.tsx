/** Two-pane study layout: resizable on a wide screen, tabs on a phone. */
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen } from '@testing-library/react';

import { SplitPane } from '@/components/study/SplitPane';

let onScreenChange: (e: { matches: boolean }) => void;
const show = (isPhone: boolean) => {
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    value: () => ({
      matches: isPhone,
      addEventListener: (_: string, fn: typeof onScreenChange) => (onScreenChange = fn),
      removeEventListener: jest.fn(),
    }),
  });
  return render(<SplitPane left={<p>sources</p>} right={<p>answer</p>} />);
};

it('resizes by dragging, within the limits, until the button is released', () => {
  const { container } = show(false);
  const root = container.firstElementChild as HTMLElement;
  const [left, handle] = Array.from(root.children) as HTMLElement[];
  root.getBoundingClientRect = () => ({ left: 100, width: 1000 }) as DOMRect;

  fireEvent.mouseMove(document, { clientX: 700 });
  expect(left).toHaveStyle({ width: '50%' });

  fireEvent.mouseDown(handle);
  fireEvent.mouseMove(document, { clientX: 700 });
  expect(left).toHaveStyle({ width: '60%' });
  fireEvent.mouseMove(document, { clientX: 1090 });
  expect(left).toHaveStyle({ width: '75%' });
  fireEvent.mouseMove(document, { clientX: 0 });
  expect(left).toHaveStyle({ width: '25%' });
  expect(document.body.style.userSelect).toBe('none');

  fireEvent.mouseUp(document);
  fireEvent.mouseMove(document, { clientX: 700 });
  expect(left).toHaveStyle({ width: '25%' });
  expect(document.body.style.userSelect).toBe('');
});

it('shows one pane at a time on a phone, starting with the answer', () => {
  show(true);
  expect(screen.getByText('answer')).toBeVisible();
  expect(screen.getByText('sources')).not.toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Sources' }));
  expect(screen.getByText('sources')).toBeVisible();
  expect(screen.getByText('answer')).not.toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Study' }));
  expect(screen.getByText('answer')).toBeVisible();
});

it('changes layout when the screen changes', () => {
  show(false);
  expect(screen.queryByRole('button', { name: 'Sources' })).not.toBeInTheDocument();
  act(() => onScreenChange({ matches: true }));
  expect(screen.getByRole('button', { name: 'Sources' })).toBeInTheDocument();
});

it('opens on a phone the tab that the page asks for, under the names of the page', () => {
  show(true).unmount();
  const onTabChange = jest.fn();
  const pane = (tab: 'left' | 'right') => (
    <SplitPane
      left={<p>chapters</p>}
      right={<p>text</p>}
      tabNames={['Outline', 'Lesson']}
      tab={tab}
      onTabChange={onTabChange}
    />
  );
  const { rerender } = render(pane('left'));
  expect(screen.getByText('chapters')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Lesson' }));
  expect(onTabChange).toHaveBeenCalledWith('right');
  rerender(pane('right'));
  expect(screen.getByText('text')).toBeVisible();
  expect(screen.getByText('chapters')).not.toBeVisible();
});

it('keeps both panes, and what was typed in them, across tabs and screens', () => {
  show(true).unmount();
  render(<SplitPane left={<p>sources</p>} right={<input aria-label="question" />} />);
  const field = screen.getByLabelText('question');
  fireEvent.change(field, { target: { value: 'What is a UTXO?' } });

  fireEvent.click(screen.getByRole('button', { name: 'Sources' }));
  fireEvent.click(screen.getByRole('button', { name: 'Study' }));
  act(() => onScreenChange({ matches: false }));
  act(() => onScreenChange({ matches: true }));

  expect(screen.getByLabelText('question')).toBe(field);
  expect(field).toHaveValue('What is a UTXO?');
});
