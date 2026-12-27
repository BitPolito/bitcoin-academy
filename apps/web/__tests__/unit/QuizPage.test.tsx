import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useSession } from 'next-auth/react';
import LessonQuizPage from '@/app/courses/[courseId]/lessons/[lessonId]/quiz/page';
import { QuizPage } from '@/components/assessment/QuizPage';
import { SourcePane } from '@/components/study/SourcePane';
import { ApiError } from '@/lib/api';
import { submitQuizAttempt } from '@/lib/services/chapterTests';

jest.mock('next-auth/react', () => ({ useSession: jest.fn() }));
jest.mock('next/navigation', () => ({
  useRouter: () => ({ push: jest.fn() }),
  useParams: () => ({ courseId: 'course-1', lessonId: 'lesson-7' }),
}));
jest.mock('@/components/ui/Toast', () => ({ useToast: () => ({ showToast: jest.fn() }) }));
jest.mock('@/components/study/ContentChunks', () => ({ ContentChunks: () => null }));
jest.mock('@/lib/services/chapterTests', () => ({ submitQuizAttempt: jest.fn() }));
const quiz = {
  id: 'lesson-quiz',
  title: 'Saved lesson quiz',
  passing_score: 70,
  questions: [
    {
      id: 'q1',
      prompt: 'Select the supported answer',
      order_index: 0,
      options: [
        { id: 'a', label: 'Answer A' },
        { id: 'b', label: 'Answer B' },
      ],
    },
  ],
};
beforeEach(() => {
  jest.clearAllMocks();
  (useSession as jest.Mock).mockReturnValue({ data: { user: { accessToken: 'learner-token' } } });
});

it('links the selected lesson to its saved quiz', () => {
  render(
    <SourcePane
      courseId="course-1"
      lessons={[]}
      selectedLesson={{ id: 7, title: 'Lesson' }}
      completedLessons={new Set()}
      onSelectLesson={jest.fn()}
      onMarkComplete={jest.fn()}
    />
  );
  expect(screen.getByRole('link', { name: /take lesson quiz/i })).toHaveAttribute(
    'href',
    '/courses/course-1/lessons/7/quiz'
  );
});

it.each([
  [67, false],
  [100, true],
])('shows the server score and passing result (%s)', async (score, passed) => {
  const loadQuiz = jest.fn().mockResolvedValue(quiz);
  (submitQuizAttempt as jest.Mock).mockResolvedValue({
    score_pct: score,
    passed,
    correct_count: passed ? 1 : 0,
    total_count: 1,
    corrections: [],
  });
  render(<QuizPage courseId="course-1" kind="Lesson Quiz" loadQuiz={loadQuiz} />);
  expect(await screen.findByRole('button', { name: /submit answers/i })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Answer A' }));
  fireEvent.click(screen.getByRole('button', { name: /submit answers/i }));
  await waitFor(() =>
    expect(submitQuizAttempt).toHaveBeenCalledWith('lesson-quiz', { q1: 'a' }, 'learner-token')
  );
  expect(await screen.findByRole('status')).toHaveTextContent(
    `${passed ? 'Passed' : 'Not passed'} — ${score}%`
  );
});

it('loads the lesson quiz from the endpoint open to students', async () => {
  // The reviewer endpoint /lessons/{id}/content answers 403 to students.
  global.fetch = jest.fn(async (url: string) =>
    url.endsWith('/lessons/lesson-7/quiz')
      ? { ok: true, status: 200, json: async () => quiz }
      : { ok: false, status: 403, json: async () => ({}) }
  ) as unknown as typeof fetch;

  render(<LessonQuizPage />);

  expect(await screen.findByText('Select the supported answer')).toBeInTheDocument();
});

it('waits for authentication and shows a clear state when no quiz exists', async () => {
  const loadQuiz = jest.fn().mockRejectedValue(new ApiError(404, 'Quiz not found'));
  (useSession as jest.Mock).mockReturnValue({ data: null });
  const { rerender } = render(
    <QuizPage courseId="course-1" kind="Lesson Quiz" loadQuiz={loadQuiz} />
  );
  expect(loadQuiz).not.toHaveBeenCalled();
  (useSession as jest.Mock).mockReturnValue({ data: { user: { accessToken: 'learner-token' } } });
  rerender(<QuizPage courseId="course-1" kind="Lesson Quiz" loadQuiz={loadQuiz} />);
  expect(await screen.findByText('No lesson quiz available yet.')).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /submit answers/i })).not.toBeInTheDocument();
});

it('keeps the answers when the session is renewed', async () => {
  const loadQuiz = jest.fn().mockResolvedValue(quiz);
  const page = <QuizPage courseId="course-1" kind="Lesson Quiz" loadQuiz={loadQuiz} />;
  const { rerender } = render(page);
  fireEvent.click(await screen.findByRole('button', { name: 'Answer A' }));

  (useSession as jest.Mock).mockReturnValue({ data: { user: { accessToken: 'renewed-token' } } });
  rerender(<QuizPage courseId="course-1" kind="Lesson Quiz" loadQuiz={loadQuiz} />);

  expect(await screen.findByRole('button', { name: /submit answers/i })).toBeEnabled();
  expect(loadQuiz).toHaveBeenCalledTimes(1);
});

it('gives another try after a failed one, and counts it only when it is sent', async () => {
  const outcome = { total_count: 1, corrections: [] };
  (submitQuizAttempt as jest.Mock)
    .mockResolvedValueOnce({ ...outcome, score_pct: 0, passed: false, correct_count: 0 })
    .mockResolvedValueOnce({ ...outcome, score_pct: 100, passed: true, correct_count: 1 });
  render(
    <QuizPage
      courseId="course-1"
      kind="Chapter Test"
      loadQuiz={jest.fn().mockResolvedValue(quiz)}
    />
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Answer A' }));
  fireEvent.click(screen.getByRole('button', { name: /submit answers/i }));

  fireEvent.click(await screen.findByRole('button', { name: 'Try again' }));
  expect(screen.queryByRole('status')).not.toBeInTheDocument();
  expect(screen.getByRole('heading', { name: 'Saved lesson quiz' })).toHaveFocus();
  expect(screen.getByRole('button', { name: /submit answers/i })).toBeDisabled();
  expect(submitQuizAttempt).toHaveBeenCalledTimes(1);

  fireEvent.click(screen.getByRole('button', { name: 'Answer B' }));
  fireEvent.click(screen.getByRole('button', { name: /submit answers/i }));
  expect(await screen.findByRole('status')).toHaveTextContent('Passed — 100%');
  expect(submitQuizAttempt).toHaveBeenLastCalledWith('lesson-quiz', { q1: 'b' }, 'learner-token');
  expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument();
});
