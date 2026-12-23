import '@testing-library/jest-dom';
import type { ReactNode } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { accessToken: 'token', role: 'instructor' } } }),
}));
jest.mock('next/navigation', () => ({
  useParams: () => ({ courseId: 'course-1' }),
  useRouter: () => ({ push: jest.fn() }),
}));
jest.mock('@/components/study/SplitPane', () => ({
  SplitPane: ({ left, right }: { left: ReactNode; right: ReactNode }) => (
    <div>{left}{right}</div>
  ),
}));
const showToast = jest.fn();
jest.mock('@/components/ui/Toast', () => ({ useToast: () => ({ showToast }) }));
jest.mock('@/lib/services/courses', () => ({ getCourse: jest.fn() }));
jest.mock('@/lib/services/chapterTests', () => ({ generateChapterTest: jest.fn() }));
jest.mock('@/lib/services/courseBuilder');

import CourseReviewPage from '@/app/courses/[courseId]/review/page';
import { getCourse } from '@/lib/services/courses';
import * as courseBuilder from '@/lib/services/courseBuilder';

const api = courseBuilder as jest.Mocked<typeof courseBuilder>;

const content = (id: string, text = `Text of ${id}`) =>
  ({
    id,
    title: `Lesson ${id}`,
    content: text,
    status: 'draft',
    source_refs: [],
    review_issues: [],
    quiz: null,
  }) as unknown as courseBuilder.LessonContent;

const inOutline = (id: string) => ({
  id,
  title: `Lesson ${id}`,
  order_index: 0,
  status: 'draft',
  source_refs: [],
  sources: [],
});

const open = (id: string) => fireEvent.click(screen.getByRole('button', { name: `Lesson ${id}` }));
const editor = () => screen.getByRole('textbox');
const type = (value: string) => fireEvent.change(editor(), { target: { value } });

beforeEach(async () => {
  jest.clearAllMocks();
  (getCourse as jest.Mock).mockResolvedValue({ id: 'course-1', title: 'Course' });
  api.getOutline.mockResolvedValue({
    course_id: 'course-1',
    chapters: [{ id: 'chapter-1', title: 'Chapter', lessons: [inOutline('A'), inOutline('B')] }],
  } as unknown as courseBuilder.OutlineResponse);
  api.getLessonContent.mockImplementation(async (id) => content(id));
  render(<CourseReviewPage />);
  await screen.findByRole('button', { name: 'Lesson A' });
});

afterEach(() => jest.useRealTimers());

it('does not leave another lesson on screen when a lesson cannot be loaded', async () => {
  open('A');
  await screen.findByDisplayValue('Text of A');

  api.getLessonContent.mockRejectedValueOnce(new Error('offline'));
  open('B');

  await waitFor(() => expect(showToast).toHaveBeenCalledWith('Could not load lesson.', 'err'));
  expect(screen.queryByDisplayValue('Text of A')).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Save' })).not.toBeInTheDocument();
});

it('shows the lesson chosen last, also when an earlier one arrives after it', async () => {
  let answerA!: (value: courseBuilder.LessonContent) => void;
  api.getLessonContent.mockImplementationOnce(
    () => new Promise((resolve) => { answerA = resolve; })
  );
  open('A');
  open('B');
  await screen.findByDisplayValue('Text of B');

  await act(async () => answerA(content('A')));

  expect(editor()).toHaveValue('Text of B');
});

it('stays on the lesson opened while another one is being saved', async () => {
  let saved!: (value: courseBuilder.LessonContent) => void;
  api.patchLesson.mockImplementationOnce(
    () => new Promise((resolve) => { saved = resolve; })
  );
  open('A');
  await screen.findByDisplayValue('Text of A');
  type('New text of A');
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  open('B');
  await screen.findByDisplayValue('Text of B');

  await act(async () => saved(content('A', 'New text of A')));

  expect(api.patchLesson).toHaveBeenCalledWith('A', { content: 'New text of A' }, 'token');
  expect(editor()).toHaveValue('Text of B');
});

it('keeps the open lesson and its unsaved text when a generation ends', async () => {
  api.generateContent.mockResolvedValue({ run_id: 'run-1' } as never);
  api.getGenerationRun.mockResolvedValue({ status: 'running' } as never);
  open('A');
  await screen.findByDisplayValue('Text of A');
  jest.useFakeTimers();
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Generate content' }));
  });
  await act(async () => { await jest.advanceTimersByTimeAsync(5000); });
  await act(async () => open('B'));
  type('My notes on B');

  api.getGenerationRun.mockResolvedValue({ status: 'done' } as never);
  await act(async () => { await jest.advanceTimersByTimeAsync(5000); });

  expect(showToast).toHaveBeenCalledWith('Content generation finished.', 'ok');
  expect(editor()).toHaveValue('My notes on B');
});

it('shows the new text of the open lesson when its generation ends', async () => {
  api.generateContent.mockResolvedValue({ run_id: 'run-1' } as never);
  api.getGenerationRun.mockResolvedValue({ status: 'done' } as never);
  open('A');
  await screen.findByDisplayValue('Text of A');
  type('Unsaved text');
  api.getLessonContent.mockResolvedValue(content('A', 'Generated text'));
  jest.useFakeTimers();
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: '↺ Regenerate' }));
  });
  await act(async () => { await jest.advanceTimersByTimeAsync(5000); });

  expect(editor()).toHaveValue('Generated text');
});

it('does not put the text of a lesson into the one opened while its generation starts', async () => {
  let started!: (value: never) => void;
  api.generateContent.mockImplementationOnce(
    () => new Promise((resolve) => { started = resolve; })
  );
  open('A');
  await screen.findByDisplayValue('Text of A');
  fireEvent.click(screen.getByRole('button', { name: '↺ Regenerate' }));
  open('B');
  await screen.findByDisplayValue('Text of B');

  await act(async () => started({ run_id: 'run-1' } as never));

  expect(editor()).toHaveValue('Text of B');
});
