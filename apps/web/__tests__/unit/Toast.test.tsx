/** Notifications: the only sign of many failures, so they must appear and go away. */
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen } from '@testing-library/react';

import { ToastProvider, useToast } from '@/components/ui/Toast';

function Buttons() {
  const { showToast } = useToast();
  return (
    <>
      <button onClick={() => showToast('Saved')}>save</button>
      <button onClick={() => showToast('Could not delete', 'err')}>delete</button>
    </>
  );
}

beforeEach(() => {
  jest.useFakeTimers();
  render(
    <ToastProvider>
      <Buttons />
    </ToastProvider>
  );
});
afterEach(() => jest.useRealTimers());

it('announces each message and removes it after four seconds', () => {
  fireEvent.click(screen.getByText('save'));
  act(() => jest.advanceTimersByTime(3_000));
  fireEvent.click(screen.getByText('delete'));
  expect(screen.getAllByRole('alert')).toHaveLength(2);

  act(() => jest.advanceTimersByTime(1_000));
  expect(screen.getByRole('alert')).toHaveTextContent('Could not delete');
  act(() => jest.advanceTimersByTime(3_000));
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

it('closes only the dismissed message', () => {
  fireEvent.click(screen.getByText('save'));
  fireEvent.click(screen.getByText('delete'));
  fireEvent.click(screen.getAllByLabelText('Dismiss notification')[0]);
  expect(screen.getByRole('alert')).toHaveTextContent('Could not delete');
});
