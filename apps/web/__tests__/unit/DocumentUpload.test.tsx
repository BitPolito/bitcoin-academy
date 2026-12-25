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

const mockUpload = jest.fn();
jest.mock('@/lib/api/documents', () => ({
  uploadDocumentWithProgress: (...args: unknown[]) => mockUpload(...args),
}));

// An upload that goes on keeps its warning on the window, so each test ends the ones it started.
const unfinished: Array<() => void> = [];
const unfinishedUpload = () =>
  new Promise((resolve) => unfinished.push(() => resolve({ id: 'doc' })));
afterEach(() =>
  act(async () => {
    unfinished.splice(0).forEach((finish) => finish());
  })
);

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
    mockUpload.mockImplementation(unfinishedUpload);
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
      return unfinishedUpload();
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

  it('changes selected type when type button is clicked', () => {
    render(<DocumentUpload courseId="c1" />);
    fireEvent.click(screen.getByText('Past Exam'));
    const pastExamBtn = screen.getByText('Past Exam').closest('button')!;
    expect(pastExamBtn.className).toMatch(/bg-blue-dark/);
  });
});

describe('DocumentUpload queue', () => {
  const onUploadComplete = jest.fn();

  const show = () =>
    render(<DocumentUpload courseId="c1" accessToken="tok" onUploadComplete={onUploadComplete} />);
  const pdfs = (...names: string[]) => names.map((name) => makeFile(name, 'application/pdf'));
  const choose = (...names: string[]) =>
    act(async () => {
      fireEvent.change(document.querySelector('input[type="file"]')!, {
        target: { files: pdfs(...names) },
      });
    });
  const pendingUpload = () => {
    mockUpload.mockReturnValueOnce(unfinishedUpload());
    const finish = unfinished[unfinished.length - 1];
    return () => act(async () => finish());
  };
  /** Whether the browser asks before it closes or reloads the page. */
  const warnsBeforeLeaving = () =>
    !window.dispatchEvent(new Event('beforeunload', { cancelable: true }));

  beforeEach(() => {
    jest.useFakeTimers();
    jest.resetAllMocks();
    mockUpload.mockResolvedValue({ id: 'doc-1' });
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

  it('sends two files at a time and starts the next as soon as one is uploaded', async () => {
    const finishFirst = pendingUpload();
    pendingUpload();
    show();
    await choose('a.pdf', 'b.pdf', 'c.pdf');
    expect(mockUpload).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Queued')).toBeInTheDocument();

    await finishFirst();
    expect(mockUpload).toHaveBeenCalledTimes(3);
    expect(screen.queryByText('Queued')).not.toBeInTheDocument();
  });

  it('ends the row and reports the document when the file is uploaded', async () => {
    show();
    await choose('a.pdf');
    expect(screen.getByText('Uploaded')).toBeInTheDocument();
    expect(onUploadComplete).toHaveBeenCalledTimes(1);

    await act(() => jest.advanceTimersByTimeAsync(15 * 60_000));
    expect(screen.getByText('Uploaded')).toBeInTheDocument();
    expect(screen.queryByText('Retry')).not.toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Dismiss'));
    expect(screen.queryByText('a.pdf')).not.toBeInTheDocument();
  });

  it('waits and sends a file again when the limit of uploads per minute is reached', async () => {
    mockUpload.mockRejectedValueOnce(new ApiError(429, 'Upload failed (429)'));
    show();
    await choose('a.pdf');
    expect(screen.getByText('Queued')).toBeInTheDocument();
    expect(screen.getByText(/^Upload limit reached/)).toHaveTextContent('sent again in a minute');
    expect(warnsBeforeLeaving()).toBe(true);

    await act(() => jest.advanceTimersByTimeAsync(60_000));
    expect(mockUpload).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Uploaded')).toBeInTheDocument();
    expect(screen.queryByText(/^Upload limit reached/)).not.toBeInTheDocument();
  });

  it('warns before leaving only while files are not uploaded', async () => {
    const finishFirst = pendingUpload();
    const finishSecond = pendingUpload();
    show();
    expect(warnsBeforeLeaving()).toBe(false);
    await choose('a.pdf', 'b.pdf');
    expect(warnsBeforeLeaving()).toBe(true);
    await finishFirst();
    expect(warnsBeforeLeaving()).toBe(true);
    await finishSecond();
    expect(warnsBeforeLeaving()).toBe(false);
  });

  it('still warns, and sends the queued files, after the user opens another page', async () => {
    const finishFirst = pendingUpload();
    const finishSecond = pendingUpload();
    const { unmount } = show();
    await choose('a.pdf', 'b.pdf', 'c.pdf');
    unmount();
    expect(warnsBeforeLeaving()).toBe(true);
    await finishFirst();
    await finishSecond();
    expect(mockUpload).toHaveBeenCalledTimes(3);
    expect(warnsBeforeLeaving()).toBe(false);
  });

  it('shows why an upload was refused, and offers no retry for a file the server never got', async () => {
    mockUpload.mockRejectedValue(new Error('Unsupported file type.'));
    show();
    await choose('a.pdf');
    expect(screen.getByText('Unsupported file type.')).toBeInTheDocument();
    expect(screen.queryByText('Retry')).not.toBeInTheDocument();
    expect(warnsBeforeLeaving()).toBe(false);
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
