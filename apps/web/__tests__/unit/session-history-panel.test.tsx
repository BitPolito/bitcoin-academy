import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { SessionHistoryPanel } from '../../src/components/study/SessionHistoryPanel';

const session = (id: string, title: string | null, turn_count: number) => ({
  id, title, turn_count, course_id: 'c',
  started_at: '2026-01-01T10:00:00Z', last_active_at: '2026-01-02T10:00:00Z',
});
const answer = (body: unknown, status = 200) =>
  ({ ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body) }) as Response;
const mockFetch = jest.fn();
const actions = { onClose: jest.fn(), onResume: jest.fn(), onDeletedCurrent: jest.fn() };

function open() {
  render(<SessionHistoryPanel courseId="c" accessToken="tok" currentSessionId="s1" {...actions} />);
}

beforeEach(() => {
  jest.resetAllMocks();
  global.fetch = mockFetch;
});

it('lists the sessions of the course and resumes one', async () => {
  mockFetch.mockResolvedValue(answer([session('s1', 'Mining', 1), session('s2', null, 2)]));
  open();
  fireEvent.click(await screen.findByText('Mining'));
  expect(actions.onResume).toHaveBeenCalledWith('s1');
  expect(screen.getByText(/^1 turn ·/)).toBeInTheDocument();
  expect(screen.getByText(/^2 turns ·/)).toBeInTheDocument();
  expect(mockFetch.mock.calls[0][0]).toMatch(/\/courses\/c\/sessions$/);
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  expect(actions.onClose).toHaveBeenCalled();
});

it('deletes a session, and tells the pane only when it is the open one', async () => {
  mockFetch.mockResolvedValueOnce(answer([session('s1', 'Mining', 1), session('s2', 'Wallets', 2)]));
  mockFetch.mockResolvedValue(answer({ status: 'deleted' }));
  open();
  await screen.findByText('Wallets');

  fireEvent.click(screen.getAllByRole('button', { name: 'Delete session' })[1]);
  await waitFor(() => expect(screen.queryByText('Wallets')).not.toBeInTheDocument());
  expect(mockFetch.mock.calls[1][0]).toMatch(/\/sessions\/s2$/);
  expect(mockFetch.mock.calls[1][1].method).toBe('DELETE');
  expect(actions.onDeletedCurrent).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole('button', { name: 'Delete session' }));
  await waitFor(() => expect(actions.onDeletedCurrent).toHaveBeenCalled());
  expect(screen.getByText(/no past sessions/i)).toBeInTheDocument();
});

it('keeps a session that could not be deleted and says so', async () => {
  mockFetch.mockResolvedValueOnce(answer([session('s1', 'Mining', 1)]));
  mockFetch.mockResolvedValue(answer({}, 500));
  open();
  await screen.findByText('Mining');
  fireEvent.click(screen.getByRole('button', { name: 'Delete session' }));
  expect(await screen.findByText('Could not delete session.')).toBeInTheDocument();
  expect(screen.getByText('Mining')).toBeInTheDocument();
});

it('says when the sessions cannot be loaded', async () => {
  mockFetch.mockResolvedValue(answer({}, 500));
  open();
  expect(await screen.findByText('Could not load past sessions.')).toBeInTheDocument();
});
