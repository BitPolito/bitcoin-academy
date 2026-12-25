/**
 * What an instructor does in the course workspace: edit and delete the course,
 * manage its documents, and follow their processing.
 */
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, within } from '@testing-library/react';

import CourseWorkspacePage from '@/app/courses/[courseId]/page';
import {
  deleteDocument,
  getDocumentDetailView,
  getDocumentListRows,
  reindexCourse,
  retryDocument,
  uploadDocumentWithProgress,
} from '@/lib/api/documents';
import { deleteCourse, getCourse, updateCourse } from '@/lib/services/courses';

const push = jest.fn();
const showToast = jest.fn();
jest.mock('next/navigation', () => ({
  useParams: () => ({ courseId: 'course-1' }),
  useRouter: () => ({ push }),
}));
jest.mock('next-auth/react', () => ({
  useSession: () => ({
    data: { user: { accessToken: 'tok', id: 'user-1', role: 'instructor' } },
    status: 'authenticated',
  }),
}));
jest.mock('@/components/ui/Toast', () => ({ useToast: () => ({ showToast }) }));
jest.mock('@/lib/services/courses', () => ({
  getCourse: jest.fn(),
  updateCourse: jest.fn(),
  deleteCourse: jest.fn(),
}));
jest.mock('@/lib/api/documents', () => ({
  getDocumentListRows: jest.fn(),
  getDocumentDetailView: jest.fn(),
  deleteDocument: jest.fn(),
  reindexCourse: jest.fn(),
  retryDocument: jest.fn(),
  uploadDocumentWithProgress: jest.fn(),
}));

const mockDocs = getDocumentListRows as jest.Mock;
const mockDetail = getDocumentDetailView as jest.Mock;
const confirm = jest.fn();

const row = (id: string, over = {}) => ({
  id,
  filename: `${id}.pdf`,
  size: 2048,
  status: 'ready',
  processingStage: 'done',
  errorMessage: null,
  indexingStatus: 'indexed',
  documentType: 'lecture',
  updatedAt: '2026-12-01T10:00:00Z',
  ...over,
});
const active = (id: string) => row(id, { status: 'processing', processingStage: 'parsing' });
const list = (...items: unknown[]) => items;

/** Render and let the first requests finish. */
const open = async () => {
  render(<CourseWorkspacePage />);
  await act(async () => {});
};
const click = (element: HTMLElement) =>
  act(async () => {
    fireEvent.click(element);
  });
// In steps of one poll: React applies updates only when each act() ends.
const wait = async (ms: number) => {
  for (let t = 0; t < ms; t += 5_000) await act(() => jest.advanceTimersByTimeAsync(5_000));
};
const upload = async (filename: string) => {
  (uploadDocumentWithProgress as jest.Mock).mockResolvedValue({ id: 'new' });
  Object.defineProperty(global.crypto, 'randomUUID', { value: () => 'job-1', configurable: true });
  await act(async () => {
    fireEvent.change(document.querySelector('input[type="file"]')!, {
      target: { files: [new File(['x'], filename, { type: 'application/pdf' })] },
    });
  });
};
const inList = (filename: string) => screen.queryByText(filename, { selector: '.text-sm' });

beforeEach(() => {
  jest.useFakeTimers({ now: new Date('2026-12-01T10:03:00Z') });
  jest.resetAllMocks();
  window.confirm = confirm.mockReturnValue(true);
  (getCourse as jest.Mock).mockResolvedValue({
    id: 'course-1',
    title: 'Bitcoin Basics',
    description: 'First steps',
    owner_id: 'user-1',
  });
  mockDocs.mockResolvedValue(list(row('alpha'), row('beta')));
  mockDetail.mockImplementation(async (id: string) => ({
    id,
    status: 'ready',
    processingStage: 'done',
    pageCount: `pages of ${id}`,
  }));
});
afterEach(() => jest.useRealTimers());

describe('course', () => {
  it('explains why it cannot be opened', async () => {
    (getCourse as jest.Mock).mockRejectedValue(new Error('Course not found'));
    await open();
    expect(screen.getByText('Course not found')).toBeInTheDocument();
    expect(screen.queryByText('Study →')).not.toBeInTheDocument();
  });

  it('shows the new title after an edit', async () => {
    (updateCourse as jest.Mock).mockResolvedValue({ id: 'course-1', title: 'Bitcoin 2' });
    await open();
    await click(screen.getByText('Edit'));
    fireEvent.change(screen.getByRole('textbox', { name: /course title/i }), {
      target: { value: 'Bitcoin 2' },
    });
    await click(screen.getByText('Save changes →'));

    expect(updateCourse).toHaveBeenCalledWith('course-1', 'Bitcoin 2', 'First steps', 'tok');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Bitcoin 2');
    expect(screen.queryByText('Edit course')).not.toBeInTheDocument();
  });

  it('is deleted only after a confirmation', async () => {
    confirm.mockReturnValue(false);
    await open();
    await click(screen.getByText('Delete'));
    expect(deleteCourse).not.toHaveBeenCalled();
    expect(confirm).toHaveBeenCalledWith(expect.stringMatching(/^Delete the course "Bitcoin Basics"/));

    confirm.mockReturnValue(true);
    await click(screen.getByText('Delete'));
    expect(deleteCourse).toHaveBeenCalledWith('course-1', 'tok');
    expect(push).toHaveBeenCalledWith('/courses');
  });

  it('stays open with the reason when it cannot be deleted', async () => {
    (deleteCourse as jest.Mock).mockRejectedValue(new Error('Not allowed'));
    await open();
    await click(screen.getByText('Delete'));
    expect(showToast).toHaveBeenCalledWith('Not allowed', 'err');
    expect(push).not.toHaveBeenCalled();
    expect(screen.getByText('Delete')).toBeEnabled();
  });

  it.each([
    [{ enqueued: 2, skipped: 0 }, 'Queued 2 documents for re-ingestion.'],
    [{ enqueued: 1, skipped: 1 }, 'Queued 1 documents (1 skipped — file missing).'],
  ])('reports what a reindex queued: %j', async (result, message) => {
    (reindexCourse as jest.Mock).mockResolvedValue(result);
    await open();
    await click(screen.getByText('↺ Reindex all'));
    expect(showToast).toHaveBeenCalledWith(message, 'ok');
    expect(mockDocs).toHaveBeenCalledTimes(2);
  });

  it('reports a failed reindex and allows another try', async () => {
    (reindexCourse as jest.Mock).mockRejectedValue(new Error('down'));
    await open();
    await click(screen.getByText('↺ Reindex all'));
    expect(showToast).toHaveBeenCalledWith(expect.any(String), 'err');
    expect(screen.getByText('↺ Reindex all')).toBeEnabled();
  });
});

describe('documents', () => {
  it('filters by state and says when a view is empty', async () => {
    mockDocs.mockResolvedValue(list(row('alpha'), row('broken', { status: 'error' })));
    await open();
    await click(screen.getByRole('button', { name: 'Failed' }));
    expect(inList('broken.pdf')).toBeInTheDocument();
    expect(inList('alpha.pdf')).not.toBeInTheDocument();
    await click(screen.getByRole('button', { name: 'Processing' }));
    expect(screen.getByText('No documents in this view.')).toBeInTheDocument();
  });

  it.each([
    ['ready', 'indexed', 'ready'],
    ['processing', null, 'processing'],
    ['error', null, 'error'],
    ['ready', 'qvac_pending', 'Keyword only'],
  ])('shows the status %s (%s) on a phone too', async (status, indexingStatus, label) => {
    mockDocs.mockResolvedValue(list(row('alpha', { status, indexingStatus })));
    await open();
    expect(screen.getByText(`· ${label}`)).toHaveClass('sm:hidden');
  });

  it('shows the first document of an empty course as soon as it is uploaded', async () => {
    mockDocs.mockResolvedValueOnce(list()).mockResolvedValue(list(active('alpha')));
    await open();
    await upload('alpha.pdf');
    expect(inList('alpha.pdf')).toBeInTheDocument();
    expect(screen.queryByText('No documents yet')).not.toBeInTheDocument();
  });

  it('invites to upload when the course has none', async () => {
    mockDocs.mockResolvedValue(list());
    await open();
    expect(screen.getByText('No documents yet')).toBeInTheDocument();
    expect(screen.getByText(/PDF, PPTX, DOCX, MD or TXT file/)).toBeInTheDocument();
    expect(screen.getByText('Open viewer')).toBeDisabled();
  });

  it('does not claim the course is empty when the list cannot be read', async () => {
    mockDocs.mockRejectedValueOnce(new Error('down'));
    await open();
    expect(screen.queryByText('No documents yet')).not.toBeInTheDocument();
    await click(within(screen.getByRole('alert')).getByRole('button'));
    expect(inList('alpha.pdf')).toBeInTheDocument();
  });

  it('is deleted after a confirmation, and the list is read again', async () => {
    confirm.mockReturnValueOnce(false);
    await open();
    await click(screen.getAllByTitle('Delete document')[1]);
    expect(deleteDocument).not.toHaveBeenCalled();

    mockDocs.mockResolvedValue(list(row('alpha')));
    await click(screen.getAllByTitle('Delete document')[1]);
    expect(deleteDocument).toHaveBeenCalledWith('beta', 'tok');
    expect(inList('beta.pdf')).not.toBeInTheDocument();
  });

  it('does not come back when a refresh that started before the deletion ends after it', async () => {
    let finishPoll!: (rows: unknown[]) => void;
    mockDocs
      .mockResolvedValueOnce(list(active('alpha'), row('beta')))
      .mockReturnValueOnce(new Promise((resolve) => (finishPoll = resolve)))
      .mockResolvedValueOnce(list(active('alpha')));
    await open();
    await wait(5_000);
    await click(screen.getAllByTitle('Delete document')[1]);
    expect(inList('beta.pdf')).not.toBeInTheDocument();
    await act(async () => finishPoll(list(active('alpha'), row('beta'))));
    expect(inList('beta.pdf')).not.toBeInTheDocument();
  });

  it('stays in the list when it cannot be deleted', async () => {
    (deleteDocument as jest.Mock).mockRejectedValue(new Error('down'));
    await open();
    await click(screen.getAllByTitle('Delete document')[0]);
    expect(showToast).toHaveBeenCalledWith(expect.any(String), 'err');
    expect(screen.getAllByTitle('Delete document')[0]).toBeEnabled();
  });

  it('opens in the viewer', async () => {
    await open();
    await click(screen.getAllByTitle('Open preview')[1]);
    expect(push).toHaveBeenLastCalledWith('/courses/course-1/documents/beta/preview');
    // Opening a row does not select it: the header still acts on the selected one.
    await click(screen.getByText('Open viewer'));
    expect(push).toHaveBeenLastCalledWith('/courses/course-1/documents/alpha/preview');
  });

  it('never shows the details of the document selected before', async () => {
    let finishAlpha!: (detail: unknown) => void;
    mockDetail.mockReturnValueOnce(new Promise((resolve) => (finishAlpha = resolve)));
    await open();
    await click(inList('beta.pdf')!);
    await act(async () => finishAlpha({ id: 'alpha', pageCount: 'pages of alpha' }));
    expect(screen.getByText('pages of beta')).toBeInTheDocument();
    expect(screen.queryByText('pages of alpha')).not.toBeInTheDocument();
  });
});

describe('processing', () => {
  it('refreshes every five seconds until nothing is being processed', async () => {
    mockDocs.mockResolvedValueOnce(list(active('alpha')));
    await open();
    expect(screen.getByText('Parsing…')).toBeInTheDocument();
    expect(screen.getByText('· 3 min elapsed')).toBeInTheDocument();

    mockDocs.mockResolvedValue(list(row('alpha')));
    await wait(5_000);
    expect(screen.queryByText('Parsing…')).not.toBeInTheDocument();
    await wait(60_000);
    expect(mockDocs).toHaveBeenCalledTimes(2);
  });

  it('refreshes the details when the document moves on', async () => {
    mockDetail.mockResolvedValueOnce({ id: 'alpha', status: 'processing', pageCount: null });
    mockDocs.mockResolvedValueOnce(list(active('alpha'))).mockResolvedValue(list(row('alpha')));
    await open();
    expect(screen.queryByText('pages of alpha')).not.toBeInTheDocument();
    await wait(5_000);
    expect(screen.getByText('pages of alpha')).toBeInTheDocument();
  });

  it('keeps the list on screen during a refresh', async () => {
    mockDocs.mockResolvedValueOnce(list(active('alpha'))).mockReturnValue(new Promise(() => {}));
    await open();
    await wait(5_000);
    expect(mockDocs).toHaveBeenCalledTimes(2);
    expect(inList('alpha.pdf')).toBeInTheDocument();
  });

  it('keeps the list and tries again after a failed refresh', async () => {
    mockDocs
      .mockResolvedValueOnce(list(active('alpha')))
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValue(list(row('alpha')));
    await open();
    await wait(5_000);
    expect(inList('alpha.pdf')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Could not load the documents.');
    await wait(5_000);
    expect(mockDocs).toHaveBeenCalledTimes(3);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('pauses after fifteen minutes, and really resumes on request', async () => {
    mockDocs.mockResolvedValue(list(active('alpha')));
    await open();
    await wait(16 * 60_000);
    const calls = mockDocs.mock.calls.length;
    await wait(60_000);
    expect(mockDocs).toHaveBeenCalledTimes(calls);

    await click(screen.getByText('Check again'));
    await wait(60_000);
    expect(mockDocs.mock.calls.length).toBeGreaterThanOrEqual(calls + 12);
    expect(screen.queryByText('Check again')).not.toBeInTheDocument();
  });

  it.each([
    ['an upload', () => upload('new.pdf')],
    ['a retry', () => click(screen.getByText('Retry processing'))],
    ['a reindex', () => click(screen.getByText('↺ Reindex all'))],
  ])('follows the documents again after %s', async (_name, change) => {
    (reindexCourse as jest.Mock).mockResolvedValue({ enqueued: 2, skipped: 0 });
    mockDocs.mockResolvedValue(list(row('alpha', { status: 'error' }), active('stuck')));
    await open();
    await wait(16 * 60_000);
    expect(screen.getByText('Check again')).toBeInTheDocument();

    await change();
    expect(screen.queryByText('Check again')).not.toBeInTheDocument();
    const calls = mockDocs.mock.calls.length;
    await wait(60_000);
    expect(mockDocs.mock.calls.length).toBeGreaterThanOrEqual(calls + 12);
    // The limit still applies, from the last change.
    await wait(15 * 60_000);
    expect(screen.getByText('Check again')).toBeInTheDocument();
  });

  it('shows why a document failed', async () => {
    mockDocs.mockResolvedValue(
      list(row('alpha', { status: 'error', errorMessage: 'The file is encrypted' }))
    );
    await open();
    expect(screen.getByText('The file is encrypted')).toBeInTheDocument();
    expect(screen.getByText('FAILED')).toBeInTheDocument();
  });

  it('offers a retry only for a failed document, and follows it again', async () => {
    mockDocs.mockResolvedValueOnce(list(row('alpha', { status: 'error' }), row('beta'), active('gamma')));
    await open();
    mockDocs.mockResolvedValue(list(active('alpha'), row('beta'), active('gamma')));
    await click(screen.getByText('Retry processing'));
    expect(retryDocument).toHaveBeenCalledWith('alpha', 'tok');
    expect(screen.getByText('Parsing…')).toBeInTheDocument();
    for (const name of ['alpha.pdf', 'beta.pdf', 'gamma.pdf']) {
      await click(inList(name)!);
      expect(screen.queryByText('Retry processing')).not.toBeInTheDocument();
    }
  });

  it('explains a retry that the server refuses, and reads the list again', async () => {
    mockDocs.mockResolvedValue(list(row('alpha', { status: 'error' })));
    (retryDocument as jest.Mock).mockRejectedValue(new Error('Please re-upload the document.'));
    await open();
    await click(screen.getByText('Retry processing'));
    expect(showToast).toHaveBeenCalledWith('Please re-upload the document.', 'err');
    expect(mockDocs).toHaveBeenCalledTimes(2);
    expect(screen.getByText('Retry processing')).toBeEnabled();
  });
});
