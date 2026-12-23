import '@testing-library/jest-dom';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import { ApiError } from '../../src/lib/api';
import { DocumentUpload } from '../../src/components/documents/DocumentUpload';

// jsdom does not implement crypto.randomUUID
let uuidCounter = 0;
Object.defineProperty(global, 'crypto', {
  value: { randomUUID: () => `mock-uuid-${++uuidCounter}` },
  configurable: true,
});

const mockShowToast = jest.fn();
jest.mock('@/components/ui/Toast', () => ({
  useToast: () => ({ showToast: mockShowToast }),
}));

const mockUpdateSession = jest.fn();
jest.mock('next-auth/react', () => ({ useSession: () => ({ update: mockUpdateSession }) }));

const mockUpload = jest.fn();
const mockFetchStatus = jest.fn();
const mockRetry = jest.fn();
jest.mock('@/lib/api/documents', () => ({
  uploadDocumentWithProgress: (...args: unknown[]) => mockUpload(...args),
  fetchDocumentStatus: (...args: unknown[]) => mockFetchStatus(...args),
  retryDocument: (...args: unknown[]) => mockRetry(...args),
}));

function makeFile(name: string, type: string, sizeBytes = 1024): File {
  const file = new File(['x'], name, { type });
  Object.defineProperty(file, 'size', { value: sizeBytes });
  return file;
}

describe('DocumentUpload', () => {
  beforeEach(() => jest.clearAllMocks());

  it('renders the drop zone and type selector', () => {
    render(<DocumentUpload courseId="c1" />);
    expect(screen.getByText(/Click to upload/)).toBeInTheDocument();
    expect(screen.getByText('Lecture')).toBeInTheDocument();
    expect(screen.getByText('Past Exam')).toBeInTheDocument();
    expect(screen.getByText('Supplement')).toBeInTheDocument();
  });

  it('rejects unsupported file types with a toast', () => {
    const { container } = render(<DocumentUpload courseId="c1" />);
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    const file = makeFile('image.png', 'image/png');
    fireEvent.change(input, { target: { files: [file] } });
    expect(mockShowToast).toHaveBeenCalledWith('Unsupported format. Use PDF, PPTX, DOCX, MD, or TXT.', 'err');
    expect(screen.queryByText('image.png')).not.toBeInTheDocument();
  });

  it('accepts every advertised format, in the file picker and the hint', () => {
    const { container } = render(<DocumentUpload courseId="c1" />);
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    expect(input).toHaveAttribute('accept', '.pdf,.pptx,.docx,.md,.txt');
    expect(screen.getByText(/PDF · PPTX · DOCX · MD · TXT — max 50 MB/)).toBeInTheDocument();
  });

  it.each([
    ['notes.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'],
    ['notes.md', 'text/markdown'],
    ['notes.md', 'application/octet-stream'],
    ['notes.txt', ''],
  ])('starts an upload for %s (%s)', (name, type) => {
    mockUpload.mockReturnValue(new Promise(() => {}));
    const { container } = render(<DocumentUpload courseId="c1" />);
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [makeFile(name, type)] } });
    expect(mockShowToast).not.toHaveBeenCalled();
    expect(mockUpload).toHaveBeenCalled();
  });

  it('rejects files over 50 MB with a validation error row', () => {
    render(<DocumentUpload courseId="c1" />);
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const bigFile = makeFile('huge.pdf', 'application/pdf', 51 * 1024 * 1024);
    fireEvent.change(input, { target: { files: [bigFile] } });
    expect(screen.getByText('huge.pdf')).toBeInTheDocument();
    expect(screen.getByText('File too large (max 50 MB)')).toBeInTheDocument();
  });

  it('starts upload for valid PDF and shows uploading state', async () => {
    mockUpload.mockImplementation((_courseId, _file, _token, _type, onProgress) => {
      onProgress(50);
      return new Promise(() => {});
    });

    render(<DocumentUpload courseId="c1" accessToken="tok" />);
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    const file = makeFile('slides.pdf', 'application/pdf');
    fireEvent.change(input, { target: { files: [file] } });

    await waitFor(() => {
      expect(screen.getByText('slides.pdf')).toBeInTheDocument();
    });
    expect(mockUpload).toHaveBeenCalled();
  });

  it('shows "Indexed" status after successful upload and processing', async () => {
    mockUpload.mockResolvedValue({ id: 'doc-1' });
    mockFetchStatus.mockResolvedValue({ status: 'ready', processing_stage: 'done' });

    render(<DocumentUpload courseId="c1" accessToken="tok" />);
    const input = document.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [makeFile('deck.pdf', 'application/pdf')] } });

    await waitFor(() => {
      expect(screen.getByText('Indexed')).toBeInTheDocument();
    });
  });

  it('changes selected type when type button is clicked', () => {
    render(<DocumentUpload courseId="c1" />);
    fireEvent.click(screen.getByText('Past Exam'));
    const pastExamBtn = screen.getByText('Past Exam').closest('button')!;
    expect(pastExamBtn.className).toMatch(/bg-blue-dark/);
  });
});

describe('DocumentUpload queue and processing', () => {
  const onUploadComplete = jest.fn();
  const processing = { status: 'processing', processing_stage: 'chunking' };
  const ready = { status: 'ready', processing_stage: 'done' };

  const show = () =>
    render(<DocumentUpload courseId="c1" accessToken="tok" onUploadComplete={onUploadComplete} />);
  const pdfs = (...names: string[]) => names.map((name) => makeFile(name, 'application/pdf'));
  const choose = (...names: string[]) =>
    act(async () => {
      fireEvent.change(document.querySelector('input[type="file"]')!, {
        target: { files: pdfs(...names) },
      });
    });
  const nextPoll = () => act(() => jest.advanceTimersByTimeAsync(5_000));

  beforeEach(() => {
    jest.useFakeTimers();
    jest.resetAllMocks();
    mockUpload.mockResolvedValue({ id: 'doc-1' });
    mockFetchStatus.mockResolvedValue(processing);
  });
  afterEach(() => jest.useRealTimers());

  it('uploads dropped files with the selected type', async () => {
    show();
    fireEvent.click(screen.getByText('Past Exam'));
    await act(async () => {
      fireEvent.drop(screen.getByText('Click to upload'), {
        dataTransfer: { files: pdfs('exam.pdf') },
      });
    });
    expect(mockUpload).toHaveBeenCalledWith(
      'c1',
      expect.objectContaining({ name: 'exam.pdf' }),
      'tok',
      'past_exam',
      expect.any(Function)
    );
  });

  it('skips an unsupported file but uploads the others', async () => {
    show();
    await act(async () => {
      fireEvent.change(document.querySelector('input[type="file"]')!, {
        target: { files: [makeFile('photo.png', 'image/png'), ...pdfs('ok.pdf')] },
      });
    });
    expect(mockShowToast).toHaveBeenCalledTimes(1);
    expect(mockUpload).toHaveBeenCalledTimes(1);
    expect(screen.getByText('ok.pdf')).toBeInTheDocument();
  });

  it('handles two files at a time and starts the next when one is done', async () => {
    mockUpload.mockImplementation(async (_course, file: File) => ({ id: file.name }));
    mockFetchStatus.mockImplementation(async (id: string) => (id === 'a.pdf' ? ready : processing));
    let finishFirst!: (doc: { id: string }) => void;
    mockUpload.mockReturnValueOnce(new Promise((resolve) => (finishFirst = resolve)));

    show();
    await choose('a.pdf', 'b.pdf', 'c.pdf');
    expect(mockUpload).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Queued')).toBeInTheDocument();

    await act(async () => finishFirst({ id: 'a.pdf' }));
    expect(mockUpload).toHaveBeenCalledTimes(3);
    expect(screen.queryByText('Queued')).not.toBeInTheDocument();
  });

  it('follows the processing stages until the document is indexed', async () => {
    show();
    await choose('a.pdf');
    expect(screen.getByText('Chunking')).toBeInTheDocument();
    expect(onUploadComplete).not.toHaveBeenCalled();

    mockFetchStatus.mockResolvedValue(ready);
    await nextPoll();
    expect(screen.getByText('Indexed')).toBeInTheDocument();
    expect(onUploadComplete).toHaveBeenCalledTimes(1);

    await nextPoll();
    expect(mockFetchStatus).toHaveBeenCalledTimes(2);
  });

  it('shows why an upload was refused, and offers no retry for a file the server never got', async () => {
    mockUpload.mockRejectedValue(new Error('Unsupported file type.'));
    show();
    await choose('a.pdf');
    expect(screen.getByText('Unsupported file type.')).toBeInTheDocument();
    expect(screen.queryByText('Retry')).not.toBeInTheDocument();
    expect(mockFetchStatus).not.toHaveBeenCalled();
  });

  it('shows a processing failure and can retry it', async () => {
    mockFetchStatus.mockResolvedValue({
      status: 'error',
      processing_stage: 'error',
      error_message: 'No text found',
    });
    show();
    await choose('a.pdf');
    expect(screen.getByText('No text found')).toBeInTheDocument();
    expect(onUploadComplete).toHaveBeenCalledTimes(1);

    mockRetry.mockResolvedValue({});
    mockFetchStatus.mockResolvedValue(ready);
    await act(async () => {
      fireEvent.click(screen.getByText('Retry'));
    });
    expect(mockRetry).toHaveBeenCalledWith('doc-1', 'tok');
    expect(screen.getByText('Indexed')).toBeInTheDocument();
    expect(screen.queryByText('No text found')).not.toBeInTheDocument();
  });

  it('explains a retry that the server refuses', async () => {
    mockFetchStatus.mockResolvedValue({ status: 'error', processing_stage: 'error' });
    mockRetry.mockRejectedValue(new Error('Please re-upload the document.'));
    show();
    await choose('a.pdf');
    await act(async () => {
      fireEvent.click(screen.getByText('Retry'));
    });
    expect(screen.getByText('Please re-upload the document.')).toBeInTheDocument();
  });

  it.each([
    ['a server error', new ApiError(503, 'Unavailable')],
    ['a lost connection', new TypeError('Failed to fetch')],
  ])('keeps following the document after %s', async (_name, error) => {
    mockFetchStatus.mockRejectedValueOnce(error).mockResolvedValue(ready);
    show();
    await choose('a.pdf');
    expect(screen.queryByText('Retry')).not.toBeInTheDocument();
    await nextPoll();
    expect(screen.getByText('Indexed')).toBeInTheDocument();
  });

  describe('when the access token changes', () => {
    const upload = (accessToken: string) => (
      <DocumentUpload courseId="c1" accessToken={accessToken} onUploadComplete={onUploadComplete} />
    );
    const accept = (valid: string) =>
      mockFetchStatus.mockImplementation(async (_id, token) => {
        if (token !== valid) throw new ApiError(401, 'Token has expired');
        return ready;
      });

    it('asks for the status with the new token', async () => {
      const { rerender } = render(upload('old'));
      await choose('a.pdf');
      rerender(upload('new'));
      accept('new');
      await nextPoll();
      expect(screen.getByText('Indexed')).toBeInTheDocument();
      expect(mockUpdateSession).not.toHaveBeenCalled();
    });

    it('sends the queued files with the new token', async () => {
      const { rerender } = render(upload('old'));
      await choose('a.pdf', 'b.pdf', 'c.pdf');
      rerender(upload('new'));
      accept('new');
      await nextPoll();
      expect(mockUpload.mock.calls.map((call) => call[2])).toEqual(['old', 'old', 'new']);
    });

    it('renews an expired token and goes on', async () => {
      const { rerender } = render(upload('old'));
      mockUpdateSession.mockImplementation(async () => rerender(upload('new')));
      accept('new');
      await choose('a.pdf');
      await nextPoll();
      expect(screen.getByText('Indexed')).toBeInTheDocument();
    });

    it('gives up when the token is still refused after a renewal', async () => {
      render(upload('old'));
      accept('new');
      await choose('a.pdf');
      await nextPoll();
      expect(screen.getByText('Token has expired')).toBeInTheDocument();
      expect(mockUpdateSession).toHaveBeenCalledTimes(1);
    });
  });

  it('stops when the document is no longer accessible', async () => {
    mockFetchStatus.mockRejectedValue(new ApiError(404, 'Document not found'));
    show();
    await choose('a.pdf');
    expect(screen.getByText('Document not found')).toBeInTheDocument();
    await nextPoll();
    expect(mockFetchStatus).toHaveBeenCalledTimes(1);
  });

  it('gives up after ten minutes', async () => {
    show();
    await choose('a.pdf');
    await act(() => jest.advanceTimersByTimeAsync(10 * 60_000));
    expect(screen.getByText('Processing timed out')).toBeInTheDocument();
    expect(onUploadComplete).toHaveBeenCalledTimes(1);
  });

  it('stops asking for the status after the user leaves, but sends the queued files', async () => {
    const { unmount } = show();
    await choose('a.pdf', 'b.pdf', 'c.pdf');
    unmount();
    await nextPoll();
    expect(mockUpload).toHaveBeenCalledTimes(3);

    mockFetchStatus.mockClear();
    await act(() => jest.advanceTimersByTimeAsync(60_000));
    expect(mockFetchStatus).not.toHaveBeenCalled();
  });

  it('removes finished rows one by one or together', async () => {
    mockUpload.mockRejectedValue(new Error('refused'));
    show();
    await choose('a.pdf', 'b.pdf', 'c.pdf');
    fireEvent.click(screen.getAllByLabelText('Dismiss')[0]);
    expect(screen.queryByText('a.pdf')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('Clear done (2)'));
    expect(screen.queryByText('b.pdf')).not.toBeInTheDocument();
  });
});
