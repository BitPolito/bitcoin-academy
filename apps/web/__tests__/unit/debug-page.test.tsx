/** Debug inspector: the API decides who may use it, and the page shows its refusal. */
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';
import { useSession } from 'next-auth/react';

import DebugPage from '@/app/courses/[courseId]/debug/page';
import { getEvidencePack, getPipelineHealth, testRetrieval } from '@/lib/services/debug';

jest.mock('next/navigation', () => ({
  useParams: () => ({ courseId: 'c1' }),
  useRouter: () => ({ push: jest.fn() }),
}));
jest.mock('next-auth/react', () => ({ useSession: jest.fn() }));
jest.mock('@/lib/services/debug', () => ({
  getPipelineHealth: jest.fn(),
  testRetrieval: jest.fn(),
  getEvidencePack: jest.fn(),
}));

const mockHealth = getPipelineHealth as jest.Mock;

beforeEach(() => {
  jest.clearAllMocks();
  (useSession as jest.Mock).mockReturnValue({ data: { user: { accessToken: 'tok' } } });
});

it('does not call the API without a session', () => {
  (useSession as jest.Mock).mockReturnValue({ data: null });
  render(<DebugPage />);
  expect(mockHealth).not.toHaveBeenCalled();
});

it('shows a refusal, and the data once access is given', async () => {
  mockHealth.mockRejectedValueOnce(new Error('Not found'));
  render(<DebugPage />);
  expect(await screen.findByText('Not found')).toBeInTheDocument();

  mockHealth.mockResolvedValue({
    bm25_indexes: ['course-index'],
    uploads_dir_size_mb: 3,
    python_version: '3.11.9 (main)',
  });
  fireEvent.click(screen.getByText('Refresh'));
  expect(await screen.findByText('course-index')).toBeInTheDocument();
  expect(screen.queryByText('Not found')).not.toBeInTheDocument();
});

it('shows why a retrieval test failed, and does not run an empty one', async () => {
  mockHealth.mockReturnValue(new Promise(() => {}));
  (testRetrieval as jest.Mock).mockRejectedValue(new Error('Search is down'));
  render(<DebugPage />);
  expect(screen.getByText('Raw Retrieval')).toBeDisabled();

  fireEvent.change(screen.getByPlaceholderText('Enter a query…'), { target: { value: 'utxo' } });
  fireEvent.click(screen.getByText('Raw Retrieval'));
  expect(await screen.findByText(/Search is down/)).toBeInTheDocument();
});

it('shows why an evidence pack failed, until the next one succeeds', async () => {
  mockHealth.mockReturnValue(new Promise(() => {}));
  (getEvidencePack as jest.Mock)
    .mockRejectedValueOnce(new Error('Search is down'))
    .mockResolvedValue({ chunks: [], total_candidates: 0 });
  render(<DebugPage />);
  fireEvent.change(screen.getByPlaceholderText('Enter a query…'), { target: { value: 'utxo' } });
  fireEvent.click(screen.getByText('Evidence Pack'));
  expect(await screen.findByText('Search is down')).toBeInTheDocument();

  fireEvent.click(screen.getByText('Evidence Pack'));
  expect(await screen.findByText(/0 chunks/)).toBeInTheDocument();
  expect(screen.queryByText('Search is down')).not.toBeInTheDocument();
});
