import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import ChapterTestPage from '@/app/courses/[courseId]/chapters/[chapterId]/test/page';
import { ToastProvider } from '@/components/ui/Toast';

const push = jest.fn();
jest.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { accessToken: 'learner-token' } } }),
}));
jest.mock('next/navigation', () => ({
  useRouter: () => ({ push }),
  useParams: () => ({ courseId: 'course-1', chapterId: 'chapter-3' }),
}));

const question = (id: string, prompt: string, order_index: number) => ({
  id,
  prompt,
  order_index,
  options: [
    { id: `${id}-a`, label: `${prompt} yes` },
    { id: `${id}-b`, label: `${prompt} no` },
  ],
});
const chapterTest = {
  id: 'test-1',
  chapter_id: 'chapter-3',
  quiz_id: 'quiz-9',
  title: 'Mining test',
  passing_score: 70,
  questions: [question('q1', 'Is work costly?', 0), question('q2', 'Is a block final?', 1)],
};

const reply = (status: number, body: unknown) => ({
  ok: status < 400,
  status,
  json: async () => body,
});
const getTest = jest.fn();
const sendAnswers = jest.fn();

function renderPage() {
  render(
    <ToastProvider>
      <ChapterTestPage />
    </ToastProvider>
  );
}

async function answerAndSubmit() {
  fireEvent.click(await screen.findByRole('button', { name: 'Is work costly? yes' }));
  expect(screen.getByRole('button', { name: 'Submit answers' })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Is a block final? yes' }));
  fireEvent.click(screen.getByRole('button', { name: 'Submit answers' }));
}

describe('chapter test page', () => {
  beforeEach(() => {
    jest.resetAllMocks();
    getTest.mockResolvedValue(reply(200, chapterTest));
    global.fetch = jest.fn(async (url: string, init?: RequestInit) => {
      if (url.endsWith('/chapters/chapter-3/test')) return getTest();
      if (url.endsWith('/quizzes/quiz-9/attempts')) {
        return sendAnswers(JSON.parse(String(init?.body)));
      }
      return reply(500, {});
    }) as unknown as typeof fetch;
  });

  it('claims nothing about the test while it loads', () => {
    getTest.mockReturnValue(new Promise(() => {}));
    renderPage();

    expect(screen.queryByText(/not found|available yet/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('shows the test of the chapter in the address', async () => {
    renderPage();

    expect(await screen.findByRole('heading', { name: 'Mining test' })).toBeInTheDocument();
    expect(screen.getByText('Chapter Test')).toBeInTheDocument();
    expect(screen.getByText(/2 questions · passing score 70%/)).toBeInTheDocument();
    expect(screen.getByText('Is work costly?')).toBeInTheDocument();
    expect(screen.getByText('Is a block final?')).toBeInTheDocument();
  });

  it('says that a chapter has no test yet', async () => {
    getTest.mockResolvedValue(reply(404, { detail: 'ChapterTest not found' }));
    renderPage();

    expect(await screen.findByText('No chapter test available yet.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
  });

  it('says why the test could not be loaded, and tries again', async () => {
    getTest.mockResolvedValueOnce(reply(503, {}));
    renderPage();

    expect(await screen.findByText(/could not be loaded. The service cannot be reached/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('button', { name: 'Submit answers' })).toBeInTheDocument();
  });

  it('offers the way back to study when the test cannot be loaded', async () => {
    getTest.mockResolvedValue(reply(500, {}));
    renderPage();

    fireEvent.click(await screen.findByRole('button', { name: 'Back to study' }));

    expect(push).toHaveBeenCalledWith('/courses/course-1/study');
    expect(screen.queryByRole('button', { name: 'Submit answers' })).not.toBeInTheDocument();
  });

  it('sends the answers, shows the result and locks the test', async () => {
    sendAnswers.mockResolvedValue(
      reply(200, {
        attempt_id: 'attempt-1',
        score_pct: 50,
        passed: false,
        correct_count: 1,
        total_count: 2,
        corrections: [],
      })
    );
    renderPage();
    await answerAndSubmit();

    const result = await screen.findByRole('status');
    expect(result).toHaveTextContent('Not passed — 50%');
    expect(within(result).getByText('1 / 2 correct')).toBeInTheDocument();
    expect(sendAnswers).toHaveBeenCalledWith({ answers: { q1: 'q1-a', q2: 'q2-a' } });
    expect(screen.getByRole('button', { name: 'Is work costly? no' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Submit answers' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /back to study/i }));
    expect(push).toHaveBeenCalledWith('/courses/course-1/study');
  });

  it('reports a failed send and keeps the answers for another try', async () => {
    sendAnswers.mockResolvedValue(reply(503, {}));
    renderPage();
    await answerAndSubmit();

    expect(await screen.findByRole('alert')).toHaveTextContent('Could not submit the test');
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole('button', { name: 'Submit answers' }));
    await waitFor(() => expect(sendAnswers).toHaveBeenCalledTimes(2));
    expect(sendAnswers).toHaveBeenLastCalledWith({ answers: { q1: 'q1-a', q2: 'q2-a' } });
  });
});
