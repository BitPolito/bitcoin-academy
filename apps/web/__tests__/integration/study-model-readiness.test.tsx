/**
 * Study page banner while the QVAC models load (#328): loading, failed and
 * unreachable are three different messages, and the page recovers by itself.
 */
import '@testing-library/jest-dom';
import { act, render, screen } from '@testing-library/react';
import { ApiError } from '@/lib/api';
import { getCourse } from '@/lib/services/courses';
import { fetchHealthStatus } from '@/lib/services/health';
import StudyPage from '@/app/courses/[courseId]/study/page';

jest.mock('next-auth/react', () => ({ useSession: () => ({ data: { user: { accessToken: 'tok' } } }) }));
jest.mock('next/navigation', () => ({
  useParams: () => ({ courseId: 'course-123' }),
  useSearchParams: () => ({ get: () => null }),
}));
jest.mock('@/lib/services/courses', () => ({
  getCourse: jest.fn().mockResolvedValue({ id: 'course-123', title: 'Bitcoin' }),
  getCourseLessons: jest.fn().mockResolvedValue([]),
}));
jest.mock('@/lib/api/documents', () => ({
  getDocumentListRows: jest.fn().mockResolvedValue([]),
}));
jest.mock('@/lib/services/health', () => ({ fetchHealthStatus: jest.fn() }));
jest.mock('@/components/study/SourcePane', () => ({ SourcePane: () => null }));
jest.mock('@/components/study/OutputPane', () => ({ OutputPane: () => null }));

const mockHealth = fetchHealthStatus as jest.Mock;
const LOADING = /Modelli AI in caricamento/;
const FAILED = /Caricamento dei modelli AI non riuscito/;
const DOWN = /Servizio AI temporaneamente non disponibile/;

const advance = (ms: number) => act(async () => { await jest.advanceTimersByTimeAsync(ms); });

beforeAll(() => {
  window.matchMedia = jest.fn().mockReturnValue({
    matches: false,
    addEventListener: jest.fn(),
    removeEventListener: jest.fn(),
  });
});
beforeEach(() => jest.useFakeTimers());
afterEach(() => jest.useRealTimers());

it('says the models are loading, then clears the message by itself when they are ready', async () => {
  mockHealth.mockResolvedValue({ qvac: 'loading' });
  render(<StudyPage />);
  await advance(0);
  expect(screen.getByRole('status')).toHaveTextContent(LOADING);
  expect(screen.queryByText(DOWN)).not.toBeInTheDocument();

  mockHealth.mockResolvedValue({ qvac: 'connected' });
  await advance(30_000);
  expect(screen.queryByText(LOADING)).not.toBeInTheDocument();
});

it('says when the models failed to load', async () => {
  mockHealth.mockResolvedValue({ qvac: 'failed' });
  render(<StudyPage />);
  await advance(0);
  expect(screen.getByRole('alert')).toHaveTextContent(FAILED);
});

it.each([
  ['the worker is unreachable', () => mockHealth.mockResolvedValue({ qvac: 'unreachable' })],
  ['the API itself does not answer', () => mockHealth.mockRejectedValue(new Error('down'))],
])('says the service is down when %s', async (_case, arrange) => {
  arrange();
  render(<StudyPage />);
  await advance(0);
  expect(screen.getByRole('alert')).toHaveTextContent(DOWN);
});

it('says that the course cannot be read instead of asking for documents', async () => {
  mockHealth.mockResolvedValue({ qvac: 'connected' });
  (getCourse as jest.Mock).mockRejectedValueOnce(new ApiError(404, 'Course not found'));
  render(<StudyPage />);
  await advance(0);
  expect(screen.getByText(/you are not enrolled in it/)).toBeInTheDocument();
});
