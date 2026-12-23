/** Details of the selected document, as an instructor checks them after an upload. */
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';

import { DocumentProcessingPanel } from '@/components/documents/DocumentProcessingPanel';
import { getDocumentDetailView } from '@/lib/api/documents';

jest.mock('@/lib/api/documents', () => ({ getDocumentDetailView: jest.fn() }));
const mockDetail = getDocumentDetailView as jest.Mock;

const detail = (over = {}) => ({
  id: 'd1',
  status: 'ready',
  processingStage: 'done',
  pageCount: 12,
  errorMessage: null,
  normalizedMetadata: null,
  ...over,
});
const onViewPreview = jest.fn();
const show = () =>
  render(<DocumentProcessingPanel documentId="d1" accessToken="tok" onViewPreview={onViewPreview} />);

beforeEach(() => jest.clearAllMocks());

it('shows the page count and metadata of a ready document and opens its content', async () => {
  mockDetail.mockResolvedValue(detail({ normalizedMetadata: { author: 'Satoshi' } }));
  show();
  fireEvent.click(await screen.findByRole('button', { name: /view extracted content/i }));
  expect(onViewPreview).toHaveBeenCalledWith('d1');
  expect(screen.getByText('12')).toBeInTheDocument();
  expect(screen.getByText(/Satoshi/)).toBeInTheDocument();
});

it('shows the failure of a document and does not offer its content', async () => {
  mockDetail.mockResolvedValue(
    detail({ status: 'error', processingStage: 'error', pageCount: null, errorMessage: 'Encrypted' })
  );
  show();
  expect(await screen.findByText('Encrypted')).toBeInTheDocument();
  expect(screen.getByText('N/A')).toBeInTheDocument();
  expect(screen.queryByRole('button')).not.toBeInTheDocument();
});

it('explains a failed request and tries again', async () => {
  mockDetail.mockRejectedValueOnce(new Error('Service unavailable')).mockResolvedValue(detail());
  show();
  expect(await screen.findByText('Service unavailable')).toBeInTheDocument();
  fireEvent.click(screen.getByText('Retry'));
  expect(await screen.findByText('12')).toBeInTheDocument();
  expect(screen.queryByText('Service unavailable')).not.toBeInTheDocument();
});
