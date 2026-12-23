import '@testing-library/jest-dom';
import { render, screen } from '@testing-library/react';
import { OutputPane } from '@/components/study/OutputPane';
import { StudyOutput } from '@/components/study/StudyOutput';
import type { StudyAction } from '@/lib/api/types';
import { ToastProvider } from '@/components/ui/Toast';
import { sendStudyActionStream } from '@/lib/services/study';

// The other suites replace the Markdown packages with stubs: these paths reach the real ones.
jest.mock('react-markdown', () => jest.requireActual('../../node_modules/react-markdown/index.js'));
jest.mock('remark-gfm', () => jest.requireActual('../../node_modules/remark-gfm/index.js'));
jest.mock('@/lib/services/study', () => ({ sendStudyAction: jest.fn(), sendStudyActionStream: jest.fn() }));

const ANSWER = [
  '**A block** ![of the chain](https://images.example/a.png)',
  '![by reference][1]',
  '<img src="https://images.example/b.png">',
  '[1]: https://images.example/c.png',
].join('\n\n');

beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = jest.fn();
});

function expectTextWithoutImages(container: HTMLElement) {
  expect(screen.getByText('A block').tagName).toBe('STRONG');
  expect(container).toHaveTextContent('of the chain');
  expect(container.querySelector('img')).toBeNull();
}

it.each<StudyAction>(['explain', 'oral', 'compare'])('shows the text of images, not the images, in %s', (action) => {
  const { container } = render(
    <StudyOutput result={{ answer: ANSWER, action, retrieval_used: true, citations: [] }} courseId="c1" />,
  );
  expectTextWithoutImages(container);
});

it('shows no images while an answer arrives', async () => {
  (sendStudyActionStream as jest.Mock).mockImplementation((_c, _a, _q, onToken: (t: string) => void) => {
    onToken(ANSWER);
    return new Promise(() => {});
  });
  const { container } = render(
    <ToastProvider>
      <OutputPane courseId="c1" accessToken="tok" initialQuery="Blocks" initialAction="explain" />
    </ToastProvider>,
  );
  await screen.findByText('A block');
  expectTextWithoutImages(container);
});
