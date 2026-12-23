import '@testing-library/jest-dom';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
jest.mock('../../src/lib/services/studySessions', () => ({
  createStudySession: jest.fn(), importStudyTurn: jest.fn(), getStudySession: jest.fn(),
  listStudySessions: jest.fn(), deleteStudySession: jest.fn(),
}));
jest.mock('../../src/components/ui/Toast', () => ({ useToast: () => ({ showToast: jest.fn() }) }));
jest.mock('../../src/lib/services/chat', () => ({ sendChatMessageStream: jest.fn(), submitFeedback: jest.fn() }));
jest.mock('../../src/lib/services/study', () => ({ sendStudyAction: jest.fn(), sendStudyActionStream: jest.fn() }));
import { OutputPane } from '../../src/components/study/OutputPane';
import * as S from '../../src/lib/services/studySessions';
import { sendStudyActionStream } from '../../src/lib/services/study';
const sessions = S as jest.Mocked<typeof S>;
const stream = sendStudyActionStream as jest.Mock;
Element.prototype.scrollIntoView = jest.fn();
const base = { course_id: 'c', title: null, started_at: '2026-01-01T00:00:00Z', last_active_at: '2026-01-01T00:00:00Z', turn_count: 1 };
const turn = { id: 't', action: 'explain', query: 'q', answer: 'stored answer', citations: [], created_at: '' };
const legacy = [{ role: 'user', content: 'chat question' }, { role: 'assistant', content: 'chat answer' },
  { role: 'action-result', action: 'explain', query: 'q', result: { answer: 'a', citations: [] } }];
/** Runs Explain and returns the session id the request carried. */
async function sendExplain() {
  fireEvent.change(screen.getByRole('textbox', { name: /message input/i }), { target: { value: 'Q' } });
  fireEvent.click(screen.getAllByRole("button", { name: /explain/i })[0]);
  await waitFor(() => expect(stream).toHaveBeenCalled());
  return stream.mock.calls[0][7];
}
beforeEach(() => { jest.resetAllMocks(); localStorage.clear();
  stream.mockImplementation(async (_c, _a, _q, onT) => { onT('x'); });
  sessions.getStudySession.mockImplementation(async (_c, id) => ({ ...base, id, turns: [turn] }) as never);
  sessions.createStudySession.mockResolvedValue({ ...base, id: 'new' } as never); });
it('sends the next action to the session resumed from history', async () => {
  localStorage.setItem('study:activeSession:c', 'old');
  sessions.listStudySessions.mockResolvedValue([{ ...base, id: 'picked', title: 'Picked' }] as never);
  render(<OutputPane courseId="c" accessToken="tok" hasIndexedDocs />);
  await screen.findByText('stored answer');
  fireEvent.click(screen.getByRole('button', { name: /history/i }));
  fireEvent.click(await screen.findByText('Picked'));
  await waitFor(() => expect(localStorage.getItem('study:activeSession:c')).toBe('picked'));
  expect(await sendExplain()).toBe('picked');
});
it('starts a new session after starting over', async () => {
  localStorage.setItem('study:activeSession:c', 'old');
  render(<OutputPane courseId="c" accessToken="tok" hasIndexedDocs />);
  fireEvent.click(await screen.findByText('Ricomincia da zero'));
  expect(await sendExplain()).toBe('new');
});
it('keeps a result that failed to import and retries it on the next load', async () => {
  localStorage.setItem('study:c', JSON.stringify(legacy));
  sessions.importStudyTurn.mockRejectedValue(new Error('500'));
  const r = render(<OutputPane courseId="c" accessToken="tok" hasIndexedDocs />);
  await waitFor(() => expect(sessions.importStudyTurn).toHaveBeenCalledTimes(1)); await act(async () => {});
  r.unmount(); render(<OutputPane courseId="c" accessToken="tok" hasIndexedDocs />); await act(async () => {});
  expect(sessions.importStudyTurn).toHaveBeenCalledTimes(2);
});
it('keeps free-form chat after the import and a reload', async () => {
  localStorage.setItem('study:c', JSON.stringify(legacy));
  sessions.importStudyTurn.mockResolvedValue(turn as never);
  const r = render(<OutputPane courseId="c" accessToken="tok" hasIndexedDocs />);
  await waitFor(() => expect(localStorage.getItem('study:activeSession:c')).toBe('new')); await act(async () => {});
  r.unmount(); render(<OutputPane courseId="c" accessToken="tok" hasIndexedDocs />); await act(async () => {});
  expect(screen.queryByText('chat answer')).toBeInTheDocument();
});
it('imports only the results that are still missing', async () => {
  const second = { ...legacy[2], query: 'q2' };
  localStorage.setItem('study:c', JSON.stringify([...legacy, second]));
  sessions.importStudyTurn.mockResolvedValueOnce(turn as never).mockRejectedValueOnce(new Error('500'));
  const first = render(<OutputPane courseId="c" accessToken="tok" hasIndexedDocs />);
  await waitFor(() => expect(sessions.importStudyTurn).toHaveBeenCalledTimes(2));
  await act(async () => {});
  first.unmount();
  sessions.importStudyTurn.mockResolvedValue(turn as never);
  render(<OutputPane courseId="c" accessToken="tok" hasIndexedDocs />);
  await waitFor(() => expect(sessions.importStudyTurn).toHaveBeenCalledTimes(3));
  expect(sessions.importStudyTurn.mock.calls[2][2]).toMatchObject({ query: 'q2' });
  expect(sessions.createStudySession).toHaveBeenCalledTimes(1);
});
