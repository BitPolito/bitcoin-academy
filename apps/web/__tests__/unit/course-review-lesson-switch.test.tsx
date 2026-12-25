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
    chapters: [{ id: 'chapter-1', title: 'Chapter', status: 'draft', lessons: [inOutline('A'), inOutline('B')] }],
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
  jest.spyOn(window, 'confirm').mockReturnValueOnce(true);
  open('B');
  await screen.findByDisplayValue('Text of B');

  await act(async () => saved(content('A', 'New text of A')));

  expect(api.patchLesson).toHaveBeenCalledWith('A', { content: 'New text of A' }, 'token');
  expect(editor()).toHaveValue('Text of B');
});

/** Generate, let *status* reach the page, and return to real time. */
async function runGeneration(button: string, status: string, meanwhile?: () => void) {
  api.generateContent.mockResolvedValue({ run_id: 'run-1' } as never);
  api.getGenerationRun.mockResolvedValue({ status: 'running' } as never);
  jest.useFakeTimers();
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: button }));
  });
  await act(async () => { await jest.advanceTimersByTimeAsync(5000); });
  if (meanwhile) await act(async () => meanwhile());
  api.getGenerationRun.mockResolvedValue({ status } as never);
  await act(async () => { await jest.advanceTimersByTimeAsync(5000); });
  jest.useRealTimers();
}

it('stays on the lesson opened while a generation runs', async () => {
  open('A');
  await screen.findByDisplayValue('Text of A');

  await runGeneration('Generate content', 'done', () => open('B'));

  expect(showToast).toHaveBeenCalledWith('Content generation finished.', 'ok');
  expect(editor()).toHaveValue('Text of B');
});

it('keeps unsaved text when a generation ends, and does not approve the text it hides', async () => {
  open('A');
  await screen.findByDisplayValue('Text of A');
  type('My notes');
  expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
  api.getLessonContent.mockResolvedValue(content('A', 'Generated text'));

  await runGeneration('Generate content', 'done');

  expect(editor()).toHaveValue('My notes');
  // The text from before the generation is not the one that approving would publish.
  type('Text of A');
  expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled();
  type('Generated text');
  expect(screen.getByRole('button', { name: 'Approve' })).toBeEnabled();
});

it('shows the text that a generation wrote before it failed', async () => {
  open('A');
  await screen.findByDisplayValue('Text of A');
  api.getLessonContent.mockResolvedValue(content('A', 'Generated text'));

  await runGeneration('Generate content', 'error');

  expect(editor()).toHaveValue('Generated text');
});

it('keeps unsaved text after the regeneration of this lesson and then of all', async () => {
  open('A');
  await screen.findByDisplayValue('Text of A');
  await runGeneration('↺ Regenerate', 'done');
  type('My notes');

  await runGeneration('Generate content', 'done');

  expect(editor()).toHaveValue('My notes');
});

describe('regenerating a lesson with unsaved text', () => {
  beforeEach(async () => {
    open('A');
    await screen.findByDisplayValue('Text of A');
    type('Unsaved text');
    api.getLessonContent.mockResolvedValue(content('A', 'Generated text'));
  });
  afterEach(() => jest.restoreAllMocks());

  it('asks first', () => {
    jest.spyOn(window, 'confirm').mockReturnValue(false);
    fireEvent.click(screen.getByRole('button', { name: '↺ Regenerate' }));
    expect(api.generateContent).not.toHaveBeenCalled();
  });

  it('shows the new text at the end', async () => {
    jest.spyOn(window, 'confirm').mockReturnValue(true);
    await runGeneration('↺ Regenerate', 'done');
    expect(editor()).toHaveValue('Generated text');
  });

  it('keeps what is typed while it runs', async () => {
    jest.spyOn(window, 'confirm').mockReturnValue(true);
    await runGeneration('↺ Regenerate', 'done', () => type('Typed meanwhile'));
    expect(editor()).toHaveValue('Typed meanwhile');
  });

  it('keeps the unsaved text when it fails', async () => {
    jest.spyOn(window, 'confirm').mockReturnValue(true);
    await runGeneration('↺ Regenerate', 'error');
    expect(editor()).toHaveValue('Unsaved text');
  });
});

it('stays on the lesson opened while another one is being approved', async () => {
  let approved!: (value: never) => void;
  api.approveLesson.mockImplementationOnce(
    () => new Promise((resolve) => { approved = resolve; })
  );
  open('A');
  await screen.findByDisplayValue('Text of A');
  fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
  open('B');
  await screen.findByDisplayValue('Text of B');

  await act(async () => approved({} as never));

  expect(api.approveLesson).toHaveBeenCalledWith('A', 'token');
  expect(editor()).toHaveValue('Text of B');
});

it('does not accept text that the end of a save would drop', async () => {
  api.patchLesson.mockReturnValueOnce(new Promise(() => {}));
  open('A');
  await screen.findByDisplayValue('Text of A');
  type('New text of A');
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  expect(editor()).toHaveAttribute('readonly');
});

it('ignores the second answer when a lesson is clicked twice', async () => {
  const answers: ((value: courseBuilder.LessonContent) => void)[] = [];
  api.getLessonContent.mockImplementation(() => new Promise((resolve) => answers.push(resolve)));
  open('A');
  open('A');
  await act(async () => answers[1](content('A')));
  type('My notes');
  await act(async () => answers[0](content('A')));
  expect(editor()).toHaveValue('My notes');
});

describe('choosing a lesson with unsaved text', () => {
  beforeEach(async () => {
    open('A');
    await screen.findByDisplayValue('Text of A');
    type('My notes');
  });
  afterEach(() => jest.restoreAllMocks());

  it('keeps the text when the lesson is the open one', async () => {
    await act(async () => open('A'));
    expect(editor()).toHaveValue('My notes');
  });

  it('asks before it opens another one', async () => {
    const confirm = jest.spyOn(window, 'confirm').mockReturnValue(false);
    await act(async () => open('B'));
    expect(editor()).toHaveValue('My notes');

    confirm.mockReturnValue(true);
    open('B');
    expect(await screen.findByDisplayValue('Text of B')).toBeInTheDocument();
  });
});
