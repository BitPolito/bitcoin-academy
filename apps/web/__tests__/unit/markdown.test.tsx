import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';
import { Markdown } from '@/components/study/Markdown';
import { OutputPane } from '@/components/study/OutputPane';
import { SourcePane } from '@/components/study/SourcePane';
import { StudyOutput } from '@/components/study/StudyOutput';
import type { StudyAction } from '@/lib/api/types';
import { ToastProvider } from '@/components/ui/Toast';
import { sendChatMessageStream } from '@/lib/services/chat';
import { sendStudyActionStream } from '@/lib/services/study';

// The other suites replace the Markdown packages with stubs: these paths reach the real ones.
jest.mock('react-markdown', () => jest.requireActual('../../node_modules/react-markdown/index.js'));
jest.mock('remark-gfm', () => jest.requireActual('../../node_modules/remark-gfm/index.js'));
jest.mock('@/components/study/ContentChunks', () => ({ ContentChunks: () => null }));
jest.mock('@/lib/services/chat', () => ({ sendChatMessageStream: jest.fn(), submitFeedback: jest.fn() }));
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

const LESSON = [
  '## Glossary',
  '**Block**: a list of transactions.\n**Miner**: who adds a block.',
  '- First\n- Second',
  '| Halving | Reward |\n| --- | --- |\n| 1 | 25 |',
  '[the site](https://links.example/page) and https://links.example/other',
  '[run](javascript:alert(1))',
  '<script>alert(1)</script>',
  '<iframe src="https://images.example/f"></iframe>',
  '![pic](https://images.example/a.png)',
].join('\n\n');

const showLesson = () => {
  const lesson = { id: 1, title: 'Blocks', content: LESSON };
  return render(
    <SourcePane courseId="c1" lessons={[lesson]} selectedLesson={lesson} completedLessons={new Set()}
      onSelectLesson={jest.fn()} onMarkComplete={jest.fn()} />,
  );
};

const showTypedAnswer = () => {
  (sendChatMessageStream as jest.Mock).mockImplementation(async (_c, _m, onToken) => onToken(LESSON));
  const page = render(<OutputPane courseId="c1" accessToken="tok" />);
  fireEvent.change(screen.getByRole('textbox', { name: /message input/i }), { target: { value: 'Blocks?' } });
  fireEvent.click(screen.getByRole('button', { name: /send message/i }));
  return page;
};

it.each([['a lesson', showLesson], ['a typed answer', showTypedAnswer]])(
  'renders %s, and nothing in it runs or leads outside',
  async (_name, show) => {
    const { container } = show();

    expect(await screen.findByRole('heading', { name: 'Glossary' })).toBeInTheDocument();
    expect(screen.getByText('Miner').tagName).toBe('STRONG');
    expect(screen.getByText('Second').tagName).toBe('LI');
    expect(screen.getByRole('cell', { name: '25' })).toBeInTheDocument();
    expect(container).not.toHaveTextContent(/##|\*\*|\| ---/);

    expect(container.querySelector('script, iframe, img, a[href^="http"], a[href^="javascript"]')).toBeNull();
    expect(container).toHaveTextContent('<script>alert(1)</script>');
    expect(container).toHaveTextContent(
      'the site (https://links.example/page) and https://links.example/other run',
    );
  },
);

it.each([
  ['[bank.com](https://evil.com/bank.com)', 'bank.com (https://evil.com/bank.com)'],
  ['[the bank](HTTPS://evil.com/)', 'the bank (HTTPS://evil.com/)'],
  ['[the bank](//evil.com/)', 'the bank (//evil.com/)'],
  ['[https://bank.com/@evil.com](https://bank.com%2F@evil.com)', 'https://bank.com/@evil.com (https://bank.com%2F@evil.com)'],
  ['[100%](https://evil.com/100%)', '100% (https://evil.com/100%25)'],
  ['https://a.example/caff\u00e8', 'https://a.example/caff\u00e8'],
  ['www.a.example/x', 'www.a.example/x'],
  ['ann@a.example', 'ann@a.example'],
])('says where %s leads, unless the text is that address', (content, shown) => {
  const { container } = render(<Markdown>{content}</Markdown>);
  expect(container.textContent).toBe(shown);
});
