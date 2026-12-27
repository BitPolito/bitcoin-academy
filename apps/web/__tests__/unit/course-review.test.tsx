import '@testing-library/jest-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useSession } from 'next-auth/react';
import { useParams } from 'next/navigation';

jest.mock('next-auth/react', () => ({ useSession: jest.fn() }));
const push = jest.fn();
jest.mock('next/navigation', () => ({
  useParams: jest.fn(),
  useRouter: () => ({ push }),
}));
jest.mock('@/components/study/SplitPane', () => ({
  SplitPane: ({ left, right }: { left: React.ReactNode; right: React.ReactNode }) => (
    <div>{left}{right}</div>
  ),
}));
const showToast = jest.fn();
jest.mock('@/components/ui/Toast', () => ({ useToast: () => ({ showToast }) }));
jest.mock('@/lib/services/courses', () => ({ getCourse: jest.fn() }));
jest.mock('@/lib/services/chapterTests', () => ({ generateChapterTest: jest.fn() }));
jest.mock('@/lib/services/courseBuilder', () => ({
  approveLesson: jest.fn(),
  editOutline: jest.fn(),
  generateContent: jest.fn(),
  generateOutline: jest.fn(),
  getGenerationRun: jest.fn(),
  getLessonContent: jest.fn(),
  getOutline: jest.fn(),
  patchLesson: jest.fn(),
  publishCourse: jest.fn(),
}));

import { getCourse } from '@/lib/services/courses';
import { generateChapterTest } from '@/lib/services/chapterTests';
import { ApiError } from '@/lib/api';
import { COURSE_NOT_FOUND } from '@/lib/services/enrolment';
import {
  approveLesson,
  editOutline,
  generateContent,
  generateOutline,
  getGenerationRun,
  getLessonContent,
  getOutline,
  patchLesson,
  publishCourse,
} from '@/lib/services/courseBuilder';
import CourseReviewPage from '@/app/courses/[courseId]/review/page';

const outline = {
  course_id: 'course-1',
  is_stale: true,
  stale_reason: 'A source document changed.',
  generation_run: {
    id: 'run-1', course_id: 'course-1', status: 'done',
    prompt_version: 'outline-v1', created_at: '2026-09-04 10:00:00',
    finished_at: '2026-09-04T10:30:00+00:00',
  },
  chapters: [{
    id: 'chapter-1', title: 'Foundations', order_index: 0, status: 'draft',
    is_human_modified: true, is_stale: true, stale_reason: 'Source changed',
    lessons: [{
      id: 'lesson-1', title: 'What is Bitcoin?', order_index: 0, status: 'draft',
      source_refs: ['chunk-1'], is_human_modified: false, is_stale: true,
      stale_reason: 'Source changed',
      sources: [{ chunk_id: 'chunk-1', document_id: 'doc-1' }],
    }],
  }],
};

const lessonContent = {
  id: 'lesson-1', title: 'What is Bitcoin?', content: 'Reviewed content',
  description: 'Introduction', status: 'draft', source_refs: ['chunk-1'],
  review_issues: [], quiz: null,
};

describe('course review page', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (useParams as jest.Mock).mockReturnValue({ courseId: 'course-1' });
    (useSession as jest.Mock).mockReturnValue({ data: { user: { accessToken: 'token', role: 'instructor' } } });
    (getCourse as jest.Mock).mockResolvedValue({ id: 'course-1', title: 'Bitcoin' });
    (getOutline as jest.Mock).mockResolvedValue(outline);
    (editOutline as jest.Mock).mockResolvedValue(outline);
    (publishCourse as jest.Mock).mockResolvedValue({
      published_chapters: 0, published_lessons: 0, skipped_chapters: 1,
    });
    (getLessonContent as jest.Mock).mockResolvedValue(lessonContent);
  });

  it('shows staleness, generation provenance, and source links', async () => {
    render(<CourseReviewPage />);

    expect(await screen.findByText('Bitcoin — Course Review')).toBeInTheDocument();
    expect(screen.getByText(/Outline needs review/)).toBeInTheDocument();
    const time = new Date('2026-09-04T10:30:00Z').toLocaleString();
    expect(screen.getByText(/Last generation/)).toHaveTextContent(
      `Last generation: ${time} · finished`
    );
    expect(screen.queryByText(/outline-v1|chunk-1/)).not.toBeInTheDocument();
    const source = screen.getByRole('link', { name: 'What is Bitcoin?: source 1' });
    expect(source).toHaveAttribute(
      'href',
      '/courses/course-1/documents/doc-1/preview?chunk=chunk-1'
    );
  });

  it.each([
    ['the owner', 'student-1', true],
    ['another student', 'student-2', false],
  ])('opened directly by %s', async (_who, id, allowed) => {
    (useSession as jest.Mock).mockReturnValue({
      data: { user: { accessToken: 'token', id, role: 'student' } },
    });
    (getCourse as jest.Mock).mockResolvedValue({
      id: 'course-1', title: 'Bitcoin', owner_id: 'student-1',
    });
    render(<CourseReviewPage />);

    if (allowed) {
      expect(await screen.findByRole('button', { name: 'Publish course' })).toBeInTheDocument();
    } else {
      expect(await screen.findByText(/only the course owner/i)).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Publish course' })).not.toBeInTheDocument();
      expect(getOutline).not.toHaveBeenCalled();
      expect(showToast).not.toHaveBeenCalled();
    }
  });

  it('loads a lesson, accepts stale content, and reports blocked publication', async () => {
    render(<CourseReviewPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'What is Bitcoin?' }));
    expect(await screen.findByDisplayValue('Reviewed content')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Accept' }));
    await waitFor(() => expect(editOutline).toHaveBeenCalledWith(
      'course-1', { action: 'accept_stale', lesson_id: 'lesson-1' }, 'token'
    ));

    fireEvent.click(screen.getByRole('button', { name: 'Publish course' }));
    await waitFor(() => expect(publishCourse).toHaveBeenCalledWith('course-1', 'token'));
    expect(showToast).toHaveBeenCalledWith(expect.stringContaining('1 pending review'), 'warn');
  });

  it.each([
    ['↺ Regenerate outline', generateOutline],
    ['Generate content', generateContent],
    ['↺ Regenerate', generateContent],
  ])('%s explains why a second run is refused', async (button, request) => {
    jest.spyOn(window, 'confirm').mockReturnValue(true);
    (request as jest.Mock).mockRejectedValue(new ApiError(409, 'A generation is already running.'));
    render(<CourseReviewPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'What is Bitcoin?' }));
    await screen.findByDisplayValue('Reviewed content');

    fireEvent.click(screen.getByRole('button', { name: button }));

    await waitFor(() =>
      expect(showToast).toHaveBeenCalledWith('A generation is already running.', 'err')
    );
  });

  it.each([
    ['↺ Regenerate outline', generateOutline],
    ['Generate content', generateContent],
    ['↺ Regenerate', generateContent],
  ])('%s follows the run started in another tab that refused it', async (button, request) => {
    jest.spyOn(window, 'confirm').mockReturnValue(true);
    (request as jest.Mock).mockRejectedValue(new ApiError(409, 'A generation is already running.'));
    render(<CourseReviewPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'What is Bitcoin?' }));
    await screen.findByDisplayValue('Reviewed content');
    (getOutline as jest.Mock).mockResolvedValue({
      ...outline,
      generation_run: { ...outline.generation_run, id: 'run-2', status: 'running', stage: 'lesson_2/60' },
    });

    fireEvent.click(screen.getByRole('button', { name: button }));

    expect(await screen.findByRole('button', { name: 'Generating content… (2/60)' })).toBeDisabled();
  });

  it('keeps its own message when a run cannot start for another reason', async () => {
    (generateContent as jest.Mock).mockRejectedValue(new ApiError(500, 'Internal error'));
    render(<CourseReviewPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Generate content' }));

    await waitFor(() =>
      expect(showToast).toHaveBeenCalledWith(
        expect.stringContaining('Could not start content generation'), 'err'
      )
    );
  });

  it('names the lessons that a finished run left without a quiz', async () => {
    (generateContent as jest.Mock).mockResolvedValue({ run_id: 'run-2' });
    (getGenerationRun as jest.Mock).mockResolvedValue({
      status: 'done',
      error_message: 'No quiz could be written for: Mining.',
    });
    render(<CourseReviewPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Generate content' }));
    // The page asks for the state of the run every 2.5 seconds or so.
    expect(
      await screen.findByText(/No quiz could be written for: Mining/, {}, { timeout: 4_000 })
    ).toBeInTheDocument();
  });

  it('shows how many lessons of a run are done, without the internal name of the stage', async () => {
    (generateContent as jest.Mock).mockResolvedValue({ run_id: 'run-2' });
    (getGenerationRun as jest.Mock).mockResolvedValue({ status: 'running', stage: 'lesson_1/60' });
    render(<CourseReviewPage />);
    await runToItsEnd(await screen.findByRole('button', { name: 'Generate content' }));
    expect(screen.getByRole('button', { name: 'Generating content… (1/60)' })).toBeDisabled();
  });

  it('follows a run that takes hours until it ends', async () => {
    (generateContent as jest.Mock).mockResolvedValue({ run_id: 'run-2' });
    (getGenerationRun as jest.Mock).mockResolvedValue({ status: 'running', stage: 'lesson_1/60' });
    render(<CourseReviewPage />);
    const button = await screen.findByRole('button', { name: 'Generate content' });

    jest.useFakeTimers();
    try {
      await act(async () => {
        fireEvent.click(button);
      });
      await act(async () => {
        await jest.advanceTimersByTimeAsync(3 * 60 * 60 * 1000);
      });
      (getGenerationRun as jest.Mock).mockResolvedValue({ status: 'done' });
      await act(async () => {
        await jest.advanceTimersByTimeAsync(3_000);
      });
    } finally {
      jest.useRealTimers();
    }

    expect(showToast).toHaveBeenCalledWith('Content generation finished.', 'ok');
  }, 30_000);

  it('reports a course that cannot be loaded', async () => {
    (getCourse as jest.Mock).mockRejectedValue(new ApiError(404, 'Course not found'));
    render(<CourseReviewPage />);

    expect(await screen.findByText(COURSE_NOT_FOUND)).toBeInTheDocument();
    expect(showToast).toHaveBeenCalledWith('Could not load course.', 'err');
    expect(screen.queryByRole('button', { name: 'Publish course' })).not.toBeInTheDocument();
  });

  it('says that an outline could not be loaded, and tries again', async () => {
    (getOutline as jest.Mock).mockRejectedValueOnce(new ApiError(503, 'The service is down.'));
    render(<CourseReviewPage />);

    expect(
      await screen.findByText('This course could not be loaded. The service is down.')
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('button', { name: 'Publish course' })).toBeInTheDocument();
  });

  /** Clicks *button* and lets the page read the state of the run once. */
  async function runToItsEnd(button: HTMLElement) {
    jest.useFakeTimers();
    try {
      await act(async () => {
        fireEvent.click(button);
      });
      await act(async () => {
        await jest.advanceTimersByTimeAsync(3_000);
      });
    } finally {
      jest.useRealTimers();
    }
  }

  it('generates the first outline of a course without one', async () => {
    (getOutline as jest.Mock).mockResolvedValueOnce({
      course_id: 'course-1', is_stale: true, chapters: [],
    });
    (generateOutline as jest.Mock).mockResolvedValue({ run_id: 'run-2' });
    (getGenerationRun as jest.Mock).mockResolvedValue({ status: 'done' });
    render(<CourseReviewPage />);

    expect(await screen.findByText('No outline yet')).toBeInTheDocument();
    expect(screen.queryByText(/Outline needs review/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Generate content' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Publish course' })).toBeDisabled();
    await runToItsEnd(screen.getByRole('button', { name: 'Generate outline' }));

    expect(screen.getByRole('button', { name: 'What is Bitcoin?' })).toBeInTheDocument();
    expect(screen.queryByText('No outline yet')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Publish course' })).toBeEnabled();
  });

  it.each([
    ['↺ Regenerate outline', generateOutline, 'Outline generation failed: Model stopped.'],
    ['Generate content', generateContent, 'Content generation failed: Model stopped.'],
  ])('%s shows why the run failed and can start again', async (name, request, message) => {
    jest.spyOn(window, 'confirm').mockReturnValue(true);
    (request as jest.Mock).mockResolvedValue({ run_id: 'run-2' });
    (getGenerationRun as jest.Mock).mockResolvedValue({
      status: 'error', error_message: 'Model stopped.',
    });
    render(<CourseReviewPage />);
    await runToItsEnd(await screen.findByRole('button', { name }));

    expect(screen.getByText(message)).toBeInTheDocument();
    expect(screen.getByRole('button', { name })).toBeEnabled();
  });

  it('replaces manual edits only after a confirmation', async () => {
    const [chapter] = outline.chapters;
    const lessons = chapter.lessons.map((item) => ({ ...item, is_human_modified: true }));
    (getOutline as jest.Mock).mockResolvedValue({
      ...outline, chapters: [{ ...chapter, is_human_modified: false, lessons }],
    });
    (generateOutline as jest.Mock).mockResolvedValue({ run_id: 'run-2' });
    (generateContent as jest.Mock).mockResolvedValue({ run_id: 'run-3' });
    const confirm = jest.spyOn(window, 'confirm').mockReturnValue(false);
    render(<CourseReviewPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'What is Bitcoin?' }));
    const lessonButton = await screen.findByRole('button', { name: '↺ Regenerate' });
    const outlineButton = screen.getByRole('button', { name: '↺ Regenerate outline' });

    fireEvent.click(lessonButton);
    fireEvent.click(outlineButton);
    expect(confirm).toHaveBeenCalledTimes(2);
    expect(generateContent).not.toHaveBeenCalled();
    expect(generateOutline).not.toHaveBeenCalled();

    confirm.mockReturnValue(true);
    fireEvent.click(lessonButton);
    fireEvent.click(outlineButton);
    expect(generateContent).toHaveBeenCalledWith('course-1', ['lesson-1'], 'token', true);
    expect(generateOutline).toHaveBeenCalledWith('course-1', 'token', true);
    expect(await screen.findByRole('button', { name: 'Regenerating…' })).toBeDisabled();
  });

  describe('a generation already running when the page opens', () => {
    const running = (stage?: string) => ({
      ...outline,
      generation_run: {
        ...outline.generation_run,
        status: stage ? 'running' : 'queued',
        stage,
        finished_at: undefined,
      },
    });
    const wait = (ms: number) => act(async () => void (await jest.advanceTimersByTimeAsync(ms)));

    beforeEach(() => jest.useFakeTimers());
    afterEach(() => jest.useRealTimers());

    async function open(stage?: string) {
      (getOutline as jest.Mock).mockResolvedValue(running(stage));
      const page = render(<CourseReviewPage />);
      await wait(0);
      return page;
    }

    it.each([
      ['lesson_2/60', 'Generating content… (2/60)', '↺ Regenerate outline', 'Content generation finished.'],
      ['map_1/3', 'Generating outline… (1/3)', 'Generate content', 'Outline generated.'],
    ])('%s: shows it, allows no second start and updates at the end', async (stage, busy, other, end) => {
      await open(stage);
      fireEvent.click(screen.getByRole('button', { name: 'What is Bitcoin?' }));
      await wait(0);

      expect(screen.getByRole('button', { name: busy })).toBeDisabled();
      expect(screen.getByRole('button', { name: other })).toBeDisabled();
      expect(screen.getByRole('button', { name: /^(↺ Regenerate|Regenerating…)$/ })).toBeDisabled();

      (getGenerationRun as jest.Mock).mockResolvedValue({ status: 'done', stage: 'done' });
      (getOutline as jest.Mock).mockResolvedValue({
        ...outline,
        chapters: [{ ...outline.chapters[0], title: 'New chapter' }],
      });
      await wait(3_000);

      expect(getGenerationRun).toHaveBeenCalledWith('run-1', 'token');
      expect(showToast).toHaveBeenCalledWith(end, 'ok');
      expect(screen.getByText('New chapter')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Generate content' })).toBeEnabled();
      expect(screen.getByRole('button', { name: '↺ Regenerate outline' })).toBeEnabled();
      await wait(9_000);
      expect(getGenerationRun).toHaveBeenCalledTimes(1);
    });

    it('waits for a queued run, then shows what it generates', async () => {
      await open();
      expect(screen.getByRole('button', { name: '↺ Regenerate outline' })).toBeDisabled();
      expect(screen.getByRole('button', { name: 'Generate content' })).toBeDisabled();
      expect(screen.getByText(/Last generation/)).toHaveTextContent('queued');

      (getGenerationRun as jest.Mock).mockResolvedValue({ status: 'running', stage: 'lesson_1/60' });
      await wait(3_000);
      expect(screen.getByRole('button', { name: 'Generating content… (1/60)' })).toBeDisabled();
      expect(screen.getByText(/Last generation/)).toHaveTextContent('running');
    });

    it('says why it failed', async () => {
      await open('lesson_2/60');
      (getGenerationRun as jest.Mock).mockResolvedValue({
        status: 'error', stage: 'lesson_2/60', error_message: 'Model stopped.',
      });
      (getOutline as jest.Mock).mockResolvedValue(outline);
      await wait(3_000);
      expect(screen.getByText('Content generation failed: Model stopped.')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Generate content' })).toBeEnabled();
    });

    it('asks for its state once per interval after the session is renewed', async () => {
      const page = await open('lesson_2/60');
      (getGenerationRun as jest.Mock).mockResolvedValue({ status: 'running', stage: 'lesson_2/60' });
      (useSession as jest.Mock).mockReturnValue({
        data: { user: { accessToken: 'token-2', role: 'instructor' } },
      });
      page.rerender(<CourseReviewPage />);
      await wait(0);
      expect(getOutline).toHaveBeenCalledTimes(2);

      await wait(9_000);
      expect(getGenerationRun).toHaveBeenCalledTimes(3);
      page.unmount();
      await wait(9_000);
      expect(getGenerationRun).toHaveBeenCalledTimes(3);
    });

    it('reports the end once when the last answer is slow', async () => {
      await open('lesson_2/60');
      let answer: (run: object) => void = () => {};
      const slow = new Promise((resolve) => (answer = resolve));
      (getGenerationRun as jest.Mock).mockReturnValue(slow);
      await wait(6_000);
      (getOutline as jest.Mock).mockResolvedValue(outline);
      answer({ status: 'done', stage: 'done' });
      await wait(0);
      expect(showToast).toHaveBeenCalledTimes(1);
    });
  });

  it('reports a publication that failed and allows another try', async () => {
    (publishCourse as jest.Mock).mockRejectedValue(new ApiError(500, 'Internal error'));
    render(<CourseReviewPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Publish course' }));

    await waitFor(() =>
      expect(showToast).toHaveBeenCalledWith('Could not publish course.', 'err')
    );
    expect(await screen.findByRole('button', { name: 'Publish course' })).toBeEnabled();
  });

  it('builds and opens the test of a published chapter only', async () => {
    const [chapter] = outline.chapters;
    (getOutline as jest.Mock).mockResolvedValue({
      ...outline,
      chapters: [chapter, { ...chapter, id: 'chapter-2', status: 'published', lessons: [] }],
    });
    (generateChapterTest as jest.Mock)
      .mockResolvedValueOnce({ questions: [{}, {}, {}] })
      .mockRejectedValueOnce(new ApiError(422, 'No quiz'));
    render(<CourseReviewPage />);

    // getByRole also proves that the draft chapter has no such button.
    fireEvent.click(await screen.findByRole('button', { name: '⚙ Test' }));
    await waitFor(() =>
      expect(showToast).toHaveBeenCalledWith('Chapter test built: 3 question(s).', 'ok')
    );
    expect(generateChapterTest).toHaveBeenCalledWith('chapter-2', 'token');

    fireEvent.click(await screen.findByRole('button', { name: '⚙ Test' }));
    await waitFor(() =>
      expect(showToast).toHaveBeenCalledWith(
        expect.stringContaining('Could not build chapter test'), 'err'
      )
    );

    fireEvent.click(screen.getByTitle('Open the chapter test'));
    expect(push).toHaveBeenCalledWith('/courses/course-1/chapters/chapter-2/test');
  });

  describe('lesson panel', () => {
    const noQuiz = 'No quiz: regenerate to try again';
    const question = { id: 'q1', prompt: 'Why?', options: [] };

    async function openLesson(content: Record<string, unknown> = {}) {
      (getLessonContent as jest.Mock).mockResolvedValue({ ...lessonContent, ...content });
      render(<CourseReviewPage />);
      fireEvent.click(await screen.findByRole('button', { name: 'What is Bitcoin?' }));
      return screen.findByPlaceholderText('No content generated yet.');
    }

    it('tells the reviewer that a generated lesson has no quiz', async () => {
      await openLesson();
      expect(screen.getByText(noQuiz)).toBeInTheDocument();
    });

    it('counts the questions of a lesson with a quiz', async () => {
      await openLesson({ quiz: { id: 'quiz-1', questions: [question, question] } });
      expect(screen.getByText('Quiz: 2 questions')).toBeInTheDocument();
      expect(screen.queryByText(noQuiz)).not.toBeInTheDocument();
    });

    it('neither asks for a quiz nor allows approval before there is content', async () => {
      await openLesson({ content: '' });
      expect(screen.queryByText(noQuiz)).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
    });

    it('lists the groundedness issues of the lesson', async () => {
      await openLesson({ review_issues: ['Claim without a source'] });
      expect(screen.getByText('Groundedness issues')).toBeInTheDocument();
      expect(screen.getByRole('listitem')).toHaveTextContent('Claim without a source');
    });

    it('saves the edited content', async () => {
      (patchLesson as jest.Mock).mockResolvedValue({ ...lessonContent, content: 'Better text' });
      const editor = await openLesson();
      const save = screen.getByRole('button', { name: 'Save' });
      expect(save).toBeDisabled();
      fireEvent.change(editor, { target: { value: 'Better text' } });
      fireEvent.click(save);

      await waitFor(() => expect(showToast).toHaveBeenCalledWith('Saved.', 'ok'));
      expect(patchLesson).toHaveBeenCalledWith('lesson-1', { content: 'Better text' }, 'token');
      expect(editor).toHaveValue('Better text');
      expect(await screen.findByRole('button', { name: 'Save' })).toBeDisabled();
    });

    it('keeps the edited content when it cannot be saved', async () => {
      (patchLesson as jest.Mock).mockRejectedValue(new ApiError(500, 'Internal error'));
      const editor = await openLesson();
      fireEvent.change(editor, { target: { value: 'Better text' } });
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));

      await waitFor(() =>
        expect(showToast).toHaveBeenCalledWith('Could not save changes.', 'err')
      );
      expect(editor).toHaveValue('Better text');
      expect(await screen.findByRole('button', { name: 'Save' })).toBeEnabled();
    });

    it('approves the lesson and shows its new status', async () => {
      (approveLesson as jest.Mock).mockResolvedValue({});
      await openLesson();
      expect(screen.queryByText('Published')).not.toBeInTheDocument();
      (getLessonContent as jest.Mock).mockResolvedValue({ ...lessonContent, status: 'published' });
      fireEvent.click(screen.getByRole('button', { name: 'Approve' }));

      expect(await screen.findByText('Published')).toBeInTheDocument();
      expect(approveLesson).toHaveBeenCalledWith('lesson-1', 'token');
      expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
    });

    it('reports an approval that failed', async () => {
      (approveLesson as jest.Mock).mockRejectedValue(new ApiError(500, 'Internal error'));
      await openLesson();
      fireEvent.click(screen.getByRole('button', { name: 'Approve' }));

      await waitFor(() =>
        expect(showToast).toHaveBeenCalledWith('Could not approve lesson.', 'err')
      );
      expect(showToast).not.toHaveBeenCalledWith('Lesson approved.', 'ok');
    });
  });
});
