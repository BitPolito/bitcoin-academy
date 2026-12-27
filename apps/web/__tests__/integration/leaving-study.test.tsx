/** Leaving the study page stops the answer in progress (#367). */
import '@testing-library/jest-dom';
import { StrictMode, type ReactNode } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { OutputPane } from '@/components/study/OutputPane';
import { ToastProvider } from '@/components/ui/Toast';

const signals: AbortSignal[] = [];

beforeEach(() => {
  window.HTMLElement.prototype.scrollIntoView = jest.fn();
  localStorage.clear();
  signals.length = 0;
  // Never answers; like the real fetch, it rejects when its signal is aborted.
  // Without a study session the action runs all the same.
  global.fetch = jest.fn(
    (url: string, init: RequestInit) =>
      new Promise((_resolve, reject) => {
        if (url.endsWith('/sessions')) return reject(new Error('no session'));
        const signal = init.signal as AbortSignal;
        signals.push(signal);
        const fail = () => reject(new DOMException('Aborted', 'AbortError'));
        if (signal.aborted) fail();
        else signal.addEventListener('abort', fail);
      }),
  ) as unknown as typeof fetch;
});

const page = (content: ReactNode) => <ToastProvider>{content}</ToastProvider>;

it.each([
  ['a study action', () => fireEvent.click(screen.getAllByRole('button', { name: /explain/i })[0])],
  ['a chat answer', () => {
    fireEvent.change(screen.getByRole('textbox', { name: /message input/i }), { target: { value: 'What is a block?' } });
    fireEvent.click(screen.getByRole('button', { name: /send message/i }));
  }],
])('stops %s without reporting an error', async (_name, start) => {
  const { rerender } = render(page(<OutputPane courseId="c1" accessToken="tok" />));
  start();
  await waitFor(() => expect(signals).toHaveLength(1));
  expect(signals[0].aborted).toBe(false);

  await act(async () => rerender(page(<p>Another page</p>)));

  expect(signals[0].aborted).toBe(true);
  expect(screen.queryByText(/connection lost/i)).not.toBeInTheDocument();
});

it('keeps the action started on arrival alive under StrictMode', async () => {
  render(
    <StrictMode>
      {page(<OutputPane courseId="c1" accessToken="tok" hasIndexedDocs initialQuery="Blocks" initialAction="explain" />)}
    </StrictMode>,
  );
  await waitFor(() => expect(signals).toHaveLength(1));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });

  expect(signals).toHaveLength(1);
  expect(signals[0].aborted).toBe(false);
  expect(screen.getByText('[explain] Blocks')).toBeInTheDocument();
});
