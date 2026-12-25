import '@testing-library/jest-dom';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useSession } from 'next-auth/react';
import { useParams } from 'next/navigation';

// scrollIntoView and matchMedia not implemented in jsdom
beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = jest.fn();
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: jest.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      addEventListener: jest.fn(),
      removeEventListener: jest.fn(),
    })),
  });
});

// ── Module mocks ────────────────────────────────────────────────────────────

jest.mock('next-auth/react', () => ({
  useSession: jest.fn(),
}));

jest.mock('next/navigation', () => ({
  useParams: jest.fn(),
  useRouter: jest.fn(() => ({ push: jest.fn() })),
  useSearchParams: jest.fn(() => ({ get: jest.fn().mockReturnValue(null) })),
}));

jest.mock('@/lib/openPage', () => ({ openPage: jest.fn() }));

jest.mock('@/lib/services/courses', () => ({
  getCourse: jest.fn(),
  getCourseLessons: jest.fn(),
}));

jest.mock('@/lib/services/progress', () => ({
  getCourseProgress: jest.fn(),
  markLessonComplete: jest.fn(),
}));

jest.mock('@/lib/services/certificates', () => ({
  getMyCertificates: jest.fn(),
  issueCertificate: jest.fn(),
}));

jest.mock('@/lib/services/documents', () => ({
  getDocuments: jest.fn(),
}));

jest.mock('@/lib/api/documents', () => ({
  getDocumentPreviewView: jest.fn(),
  getDocumentListRows: jest.fn(),
}));

jest.mock('@/lib/services/chat', () => ({
  sendChatMessageStream: jest.fn(),
  submitFeedback: jest.fn(),
}));

// ── Imports after mocks ─────────────────────────────────────────────────────

import { getCourse, getCourseLessons } from '@/lib/services/courses';
import { getCourseProgress, markLessonComplete } from '@/lib/services/progress';
import { getMyCertificates, issueCertificate } from '@/lib/services/certificates';
import { ToastProvider } from '@/components/ui/Toast';
import { openPage } from '@/lib/openPage';
import { getDocuments } from '@/lib/services/documents';
import { getDocumentPreviewView, getDocumentListRows } from '@/lib/api/documents';
import { sendChatMessageStream } from '@/lib/services/chat';

// eslint-disable-next-line @typescript-eslint/no-var-requires
const StudyPage = require('../../src/app/courses/[courseId]/study/page').default;

// ── Shared fixtures ─────────────────────────────────────────────────────────

const COURSE = { id: 'course-123', title: 'Bitcoin Fundamentals', description: 'Learn Bitcoin.' };
const LESSONS = [
  { id: 1, title: 'Introduction to Bitcoin', content: '' },
  { id: 2, title: 'How Mining Works', content: 'Mining is the process...' },
];
const PROGRESS = {
  courseId: 'course-123',
  percent: 0,
  status: 'not_started',
  lessonCount: 2,
  completedCount: 0,
  updatedAt: '2026-01-01T00:00:00Z',
  chapterTests: [],
};

function setupMocks() {
  (useSession as jest.Mock).mockReturnValue({
    data: { user: { accessToken: 'test-token' } },
    status: 'authenticated',
  });
  (useParams as jest.Mock).mockReturnValue({ courseId: 'course-123' });
  (getCourse as jest.Mock).mockResolvedValue(COURSE);
  (getCourseLessons as jest.Mock).mockResolvedValue(LESSONS);
  (getCourseProgress as jest.Mock).mockResolvedValue(PROGRESS);
  (getMyCertificates as jest.Mock).mockResolvedValue([]);
  (getDocuments as jest.Mock).mockResolvedValue([]);
  (getDocumentListRows as jest.Mock).mockResolvedValue([]);
  (getDocumentPreviewView as jest.Mock).mockResolvedValue({
    id: 'doc-1',
    filename: 'guide.pdf',
    extractedTextPreview: null,
    pageCount: null,
    sections: [],
    sampleChunks: [],
  });
}

describe('Study Flow Integration', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    setupMocks();
  });

  describe('initial load', () => {
    it('waits for the session before it asks for the course', async () => {
      (useSession as jest.Mock).mockReturnValue({ data: null, status: 'loading' });
      const { rerender } = render(<StudyPage />);
      expect(getCourse).not.toHaveBeenCalled();
      expect(getCourseLessons).not.toHaveBeenCalled();
      expect(getDocumentListRows).not.toHaveBeenCalled();

      setupMocks();
      rerender(<StudyPage />);
      expect(await screen.findByText('Bitcoin Fundamentals')).toBeInTheDocument();
      expect(getCourse).toHaveBeenCalledWith('course-123', 'test-token');
    });

    it('shows course title after data loads', async () => {
      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByText('Bitcoin Fundamentals')).toBeInTheDocument();
      });
    });

    it('renders all lesson titles in the sidebar', async () => {
      render(<StudyPage />);

      // First lesson title appears in both the nav and the content header (auto-selected)
      await waitFor(() => {
        expect(screen.getAllByText('Introduction to Bitcoin').length).toBeGreaterThanOrEqual(1);
        expect(screen.getByText('How Mining Works')).toBeInTheDocument();
      });
    });

    it('selects the first lesson by default', async () => {
      render(<StudyPage />);

      await waitFor(() => {
        const buttons = screen.getAllByRole('button').filter((b) =>
          b.textContent?.includes('Introduction to Bitcoin')
        );
        expect(buttons[0]).toHaveAttribute('aria-current', 'true');
      });
    });

    it('shows a loading spinner during fetch', () => {
      // Make getCourse never resolve
      (getCourse as jest.Mock).mockImplementation(() => new Promise(() => {}));
      render(<StudyPage />);
      // A loading spinner should be visible
      expect(document.querySelector('.animate-spin')).toBeInTheDocument();
    });

    it('shows course progress bar when progress is loaded', async () => {
      (getCourseProgress as jest.Mock).mockResolvedValue({
        ...PROGRESS,
        percent: 50,
        completedCount: 1,
      });

      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByRole('progressbar')).toBeInTheDocument();
      });
    });
  });

  describe('when something fails', () => {
    it('shows an error with Retry, and not an empty course, while the API is stopped', async () => {
      (getCourse as jest.Mock).mockRejectedValueOnce(new Error('The service cannot be reached.'));
      render(<StudyPage />);

      expect(await screen.findByRole('alert')).toHaveTextContent('The service cannot be reached.');
      expect(screen.queryByText('No documents indexed yet')).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

      expect(await screen.findByText('Bitcoin Fundamentals')).toBeInTheDocument();
      expect(screen.queryByText('This course could not be loaded.')).not.toBeInTheDocument();
    });

    it('keeps the course on the screen when a later load fails', async () => {
      const { rerender } = render(<StudyPage />);
      await screen.findByText('Bitcoin Fundamentals');
      (getCourse as jest.Mock).mockRejectedValue(new Error('The service cannot be reached.'));
      (useSession as jest.Mock).mockReturnValue({ data: { user: { accessToken: 'renewed-token' } } });
      rerender(<StudyPage />);

      await waitFor(() => expect(getCourse).toHaveBeenCalledTimes(2));
      await act(async () => {});
      expect(screen.getByText('Bitcoin Fundamentals')).toBeInTheDocument();
    });

    it('tells the student that a lesson was not marked as complete', async () => {
      (markLessonComplete as jest.Mock).mockRejectedValue(new Error('The service cannot be reached.'));
      render(<ToastProvider><StudyPage /></ToastProvider>);
      fireEvent.click(await screen.findByRole('button', { name: /mark as complete/i }));

      expect(
        await screen.findByText('The lesson was not marked as complete. The service cannot be reached.'),
      ).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /mark as complete/i })).toBeInTheDocument();
    });
  });

  describe('signed out in another tab', () => {
    const originalFetch = global.fetch;
    afterEach(() => {
      global.fetch = originalFetch;
      window.history.replaceState(null, '', '/');
    });

    async function loseSession(answer: () => Promise<unknown>) {
      window.history.replaceState(null, '', '/courses/course-123/study?q=Blocks&action=quiz');
      const { rerender } = render(<StudyPage />);
      await screen.findByText('Bitcoin Fundamentals');
      global.fetch = jest.fn((url) =>
        url === '/api/auth/session' ? answer() : Promise.reject(new Error('offline')),
      ) as jest.Mock;
      (useSession as jest.Mock).mockReturnValue({ data: null, status: 'unauthenticated' });
      rerender(<StudyPage />);
      await act(async () => {});
    }

    it('asks to sign in and then comes back to this address', async () => {
      await loseSession(async () => ({ ok: true, json: async () => ({}) }));
      expect(openPage).toHaveBeenCalledWith(
        '/login?callbackUrl=%2Fcourses%2Fcourse-123%2Fstudy%3Fq%3DBlocks%26action%3Dquiz',
      );
    });

    it('does not ask to sign in when only the connection was lost, and recovers', async () => {
      const answer = jest.fn().mockRejectedValueOnce(new TypeError('Failed to fetch'));
      await loseSession(answer);
      expect(openPage).not.toHaveBeenCalled();

      answer.mockResolvedValue({ ok: true, json: async () => ({ user: { id: 'user-1' } }) });
      await act(async () => { window.dispatchEvent(new Event('online')); });
      expect(openPage).toHaveBeenCalledWith('/courses/course-123/study?q=Blocks&action=quiz');
    });
  });

  it('asks the server again when the student returns to the tab', async () => {
    const originalFetch = global.fetch;
    global.fetch = jest.fn().mockRejectedValue(new TypeError('Failed to fetch'));
    (useSession as jest.Mock).mockReturnValue({ data: null, status: 'unauthenticated' });
    render(<StudyPage />);
    await act(async () => {});
    expect(openPage).not.toHaveBeenCalled();

    (global.fetch as jest.Mock).mockResolvedValue({ ok: true, json: async () => ({}) });
    await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
    expect(openPage).toHaveBeenCalledWith(expect.stringMatching(/^\/login\?callbackUrl=/));
    global.fetch = originalFetch;
  });

  it('shows nothing of the first user when another one signs in and the course fails to load', async () => {
    const signIn = (id: string, accessToken: string) =>
      (useSession as jest.Mock).mockReturnValue({ data: { user: { id, accessToken } } });
    (getMyCertificates as jest.Mock).mockResolvedValue([
      { id: 'cert-1', course_id: 'course-123', code: 'CODE-OF-ANN' },
    ]);
    signIn('ann', 'token-a');
    const { rerender } = render(<StudyPage />);
    await screen.findByText('CODE-OF-ANN');
    fireEvent.click(screen.getByText('How Mining Works'));

    (useSession as jest.Mock).mockReturnValue({ data: null });
    rerender(<StudyPage />);
    expect(screen.getByText('Mining is the process...')).toBeInTheDocument();

    [getCourse, getCourseProgress].forEach((f) => (f as jest.Mock).mockRejectedValue(new Error('down')));
    signIn('bob', 'token-b');
    rerender(<StudyPage />);
    expect(await screen.findByText('This course could not be loaded.')).toBeInTheDocument();
    expect(screen.queryByText('CODE-OF-ANN')).not.toBeInTheDocument();
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
  });

  describe('lesson selection', () => {
    it('updates the selected lesson when clicking a different lesson', async () => {
      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByText('How Mining Works')).toBeInTheDocument();
      });

      fireEvent.click(screen.getByText('How Mining Works'));

      await waitFor(() => {
        const buttons = screen.getAllByRole('button').filter((b) =>
          b.textContent?.includes('How Mining Works')
        );
        expect(buttons[0]).toHaveAttribute('aria-current', 'true');
      });
    });

    it('keeps the selected lesson when the session is renewed', async () => {
      (useSession as jest.Mock).mockReturnValue({ data: { user: { id: 'ann', accessToken: 'test-token' } } });
      const { rerender } = render(<StudyPage />);
      fireEvent.click(await screen.findByText('How Mining Works'));

      (useSession as jest.Mock).mockReturnValue({ data: { user: { id: 'ann', accessToken: 'renewed-token' } } });
      rerender(<StudyPage />);

      expect(document.querySelector('.animate-spin')).not.toBeInTheDocument();
      await waitFor(() => expect(getCourseLessons).toHaveBeenLastCalledWith('course-123', 'renewed-token'));
      await act(async () => {});
      expect(screen.getByRole('button', { name: /How Mining Works/ })).toHaveAttribute('aria-current', 'true');
    });

    it('shows lesson content when a lesson with content is selected', async () => {
      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByText('How Mining Works')).toBeInTheDocument();
      });

      fireEvent.click(screen.getByText('How Mining Works'));

      await waitFor(() => {
        expect(screen.getByText('Mining is the process...')).toBeInTheDocument();
      });
    });
  });

  it('shows the number of the lesson, not its internal id', async () => {
    const id = '1766586a-51e7-4f75-82ea-f49e49518830';
    (getCourseLessons as jest.Mock).mockResolvedValue([LESSONS[0], { ...LESSONS[1], id }]);
    const { container } = render(<StudyPage />);
    fireEvent.click(await screen.findByText('How Mining Works'));

    expect(screen.getByText('Lesson 2')).toBeInTheDocument();
    expect(container).not.toHaveTextContent(id);
  });

  describe('content chunks display', () => {
    it('shows document chunks when course has ready documents', async () => {
      (getDocuments as jest.Mock).mockResolvedValue([
        { id: 'doc-1', filename: 'bitcoin-guide.pdf', status: 'ready', size: 1024, created_at: '' },
      ]);
      (getDocumentPreviewView as jest.Mock).mockResolvedValue({
        id: 'doc-1',
        filename: 'bitcoin-guide.pdf',
        extractedTextPreview: null,
        pageCount: 5,
        sections: ['What is Bitcoin?'],
        sampleChunks: [
          { text: 'Bitcoin is a decentralized digital currency.', section: 'What is Bitcoin?' },
          { text: 'Transactions are verified by network nodes.', section: 'What is Bitcoin?' },
        ],
      });

      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByText('Course Material')).toBeInTheDocument();
        expect(screen.getByText('bitcoin-guide.pdf')).toBeInTheDocument();
        expect(
          screen.getByText('Bitcoin is a decentralized digital currency.')
        ).toBeInTheDocument();
      });
    });

    it('shows section chips for document sections', async () => {
      (getDocuments as jest.Mock).mockResolvedValue([
        { id: 'doc-1', filename: 'guide.pdf', status: 'ready', size: 512, created_at: '' },
      ]);
      (getDocumentPreviewView as jest.Mock).mockResolvedValue({
        id: 'doc-1',
        filename: 'guide.pdf',
        extractedTextPreview: null,
        pageCount: 2,
        sections: ['Overview', 'Key Concepts'],
        sampleChunks: [{ text: 'Some chunk text.' }],
      });

      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByText('Overview')).toBeInTheDocument();
        expect(screen.getByText('Key Concepts')).toBeInTheDocument();
      });
    });

    it('shows no Course Material section when no ready documents exist', async () => {
      (getDocuments as jest.Mock).mockResolvedValue([
        { id: 'doc-1', filename: 'pending.pdf', status: 'processing', size: 512, created_at: '' },
      ]);

      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.queryByText('Course Material')).not.toBeInTheDocument();
      });
    });
  });

  describe('chat integration', () => {
    it('drops the conversation when another user signs in', async () => {
      const signIn = (id: string) =>
        (useSession as jest.Mock).mockReturnValue({ data: { user: { id, accessToken: 'test-token' } } });
      (sendChatMessageStream as jest.Mock).mockImplementation(async () => {});
      localStorage.clear();
      signIn('user-1');
      const { rerender } = render(<StudyPage />);
      await userEvent.type(await screen.findByRole('textbox', { name: /message input/i }), 'My question{Enter}');
      expect(screen.getByText('My question')).toBeInTheDocument();

      signIn('user-2');
      rerender(<StudyPage />);

      await waitFor(() => expect(screen.queryByText('My question')).not.toBeInTheDocument());
      expect(localStorage.getItem('study:user-2:course-123')).toBeNull();
    });

    it('sends a message to the chat service with correct courseId', async () => {
      (sendChatMessageStream as jest.Mock).mockImplementation(async () => {});

      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByRole('textbox', { name: /message input/i })).toBeInTheDocument();
      });

      const textarea = screen.getByRole('textbox', { name: /message input/i });
      await userEvent.type(textarea, 'When was Bitcoin created?');
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      await waitFor(() => {
        expect(sendChatMessageStream).toHaveBeenCalledWith(
          'course-123',
          'When was Bitcoin created?',
          expect.any(Function),
          expect.any(Function),
          'test-token',
          expect.any(Array),
          expect.any(AbortSignal),
        );
      });
    });

    it('displays the AI response in the chat thread', async () => {
      (sendChatMessageStream as jest.Mock).mockImplementation(async (_c: string, _m: string, onToken: (t: string) => void) => {
        onToken('Satoshi Nakamoto created Bitcoin.');
      });

      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByRole('textbox', { name: /message input/i })).toBeInTheDocument();
      });

      const textarea = screen.getByRole('textbox', { name: /message input/i });
      await userEvent.type(textarea, 'Who created Bitcoin?');
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      await waitFor(() => {
        expect(screen.getByText('Satoshi Nakamoto created Bitcoin.')).toBeInTheDocument();
      });
    });

    it('shows citations returned with the AI response', async () => {
      (sendChatMessageStream as jest.Mock).mockImplementation(async (
        _c: string, _m: string,
        onToken: (t: string) => void,
        onCitations: (c: unknown[]) => void,
      ) => {
        onToken('Bitcoin uses proof of work.');
        onCitations([{ snippet: 'Proof of work is the consensus mechanism.', score: 0.88 }]);
      });

      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByRole('textbox', { name: /message input/i })).toBeInTheDocument();
      });

      await userEvent.type(
        screen.getByRole('textbox', { name: /message input/i }),
        'How does consensus work?'
      );
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      await waitFor(() => {
        fireEvent.click(screen.getByRole('button', { name: /show 1 source/i }));
      });
      await waitFor(() => {
        expect(screen.getByText(/proof of work is the consensus mechanism/i)).toBeInTheDocument();
        expect(screen.getByText(/88%/)).toBeInTheDocument();
      });
    });
  });

  describe('certificate', () => {
    const CERTIFICATE = { id: 'cert-1', course_id: 'course-123', code: 'ABCD1234ABCD1234' };
    const claimButton = () => screen.queryByRole('button', { name: /get certificate/i });

    beforeEach(() => {
      (getCourseProgress as jest.Mock).mockResolvedValue({
        ...PROGRESS,
        percent: 100,
        completedLessonIds: ['1', '2'],
      });
    });

    it('shows the code of a certificate issued before the page was loaded', async () => {
      (getMyCertificates as jest.Mock).mockResolvedValue([
        { ...CERTIFICATE, course_id: 'other-course', code: 'OTHER' },
        CERTIFICATE,
      ]);

      render(<StudyPage />);

      expect(await screen.findByText(CERTIFICATE.code)).toBeInTheDocument();
      expect(claimButton()).not.toBeInTheDocument();
    });

    it('links to the chapter tests and waits until all of them are passed', async () => {
      (getCourseProgress as jest.Mock).mockResolvedValue({
        ...PROGRESS,
        percent: 100,
        completedLessonIds: ['1', '2'],
        chapterTests: [
          { chapterId: 'c1', title: 'Keys', score: 80 },
          { chapterId: 'c2', title: 'Mining', score: null },
        ],
      });

      render(<StudyPage />);

      expect(await screen.findByRole('link', { name: 'Keys (80%)' })).toBeInTheDocument();
      expect(screen.getByRole('link', { name: 'Mining (to pass)' })).toHaveAttribute(
        'href',
        '/courses/course-123/chapters/c2/test'
      );
      expect(claimButton()).not.toBeInTheDocument();
    });

    it('still offers the certificate when the list cannot be loaded', async () => {
      (getMyCertificates as jest.Mock).mockRejectedValue(new Error('offline'));

      render(<StudyPage />);

      await waitFor(() => expect(claimButton()).toBeInTheDocument());
    });

    it('tells the student why a certificate was refused', async () => {
      const reason = 'Your certificate for this course was revoked. Contact an administrator.';
      (issueCertificate as jest.Mock).mockRejectedValue(new Error(reason));
      render(
        <ToastProvider>
          <StudyPage />
        </ToastProvider>
      );
      await waitFor(() => expect(claimButton()).toBeInTheDocument());

      fireEvent.click(claimButton()!);

      expect(await screen.findByText(reason)).toBeInTheDocument();
    });
  });

  describe('lesson completion', () => {
    it('calls markLessonComplete with correct lessonId and courseId', async () => {
      (markLessonComplete as jest.Mock).mockResolvedValue({
        lessonProgress: { lessonId: '1', status: 'completed', lastScore: null },
        courseProgress: { ...PROGRESS, percent: 50, completedCount: 1 },
        newBadges: [],
      });

      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByRole('button', { name: /mark as complete/i })).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole('button', { name: /mark as complete/i }));

      await waitFor(() => {
        expect(markLessonComplete).toHaveBeenCalledWith('1', 'course-123', 'test-token');
      });
    });

    it('shows "Lesson completed" after marking complete', async () => {
      (markLessonComplete as jest.Mock).mockResolvedValue({
        lessonProgress: { lessonId: '1', status: 'completed', lastScore: null },
        courseProgress: { ...PROGRESS, percent: 50, completedCount: 1 },
        newBadges: [],
      });

      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByRole('button', { name: /mark as complete/i })).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole('button', { name: /mark as complete/i }));

      await waitFor(() => {
        expect(screen.getByText('Lesson completed')).toBeInTheDocument();
      });
    });

    it('shows a badge notification when a new badge is earned', async () => {
      (markLessonComplete as jest.Mock).mockResolvedValue({
        lessonProgress: { lessonId: '1', status: 'completed', lastScore: null },
        courseProgress: { ...PROGRESS, percent: 50, completedCount: 1 },
        newBadges: [
          {
            id: 'badge-1',
            slug: 'first-lesson',
            name: 'First Steps',
            description: 'Completed your first lesson',
            icon: '🎯',
          },
        ],
      });

      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByRole('button', { name: /mark as complete/i })).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole('button', { name: /mark as complete/i }));

      await waitFor(() => {
        expect(screen.getByText(/badge earned/i)).toBeInTheDocument();
        expect(screen.getByText('First Steps')).toBeInTheDocument();
      });
    });

    it('updates progress bar percentage after marking complete', async () => {
      (markLessonComplete as jest.Mock).mockResolvedValue({
        lessonProgress: { lessonId: '1', status: 'completed', lastScore: null },
        courseProgress: { ...PROGRESS, percent: 50, completedCount: 1 },
        newBadges: [],
      });
      (getCourseProgress as jest.Mock).mockResolvedValue({
        ...PROGRESS,
        percent: 0,
        completedCount: 0,
      });

      render(<StudyPage />);

      await waitFor(() => {
        expect(screen.getByRole('button', { name: /mark as complete/i })).toBeInTheDocument();
      });

      fireEvent.click(screen.getByRole('button', { name: /mark as complete/i }));

      await waitFor(() => {
        expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '50');
      });
    });
  });
});
