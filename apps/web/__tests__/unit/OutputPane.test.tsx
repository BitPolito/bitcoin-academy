import '@testing-library/jest-dom';
import { StrictMode } from 'react';
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
jest.mock('../../src/lib/services/studySessions', () => ({
  ...jest.requireActual('../../src/lib/services/studySessions'),
  createStudySession: jest.fn(),
  importStudyTurn: jest.fn(),
}));

import { OutputPane } from '../../src/components/study/OutputPane';
import { ToastProvider } from '../../src/components/ui/Toast';
import { ApiError } from '../../src/lib/api';

// scrollIntoView is not implemented in jsdom
beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = jest.fn();
});

jest.mock('next/navigation', () => ({ useRouter: () => ({ push: jest.fn() }) }));

// Mock the chat service so no real HTTP calls are made
jest.mock('../../src/lib/services/chat', () => ({
  sendChatMessageStream: jest.fn(),
  submitFeedback: jest.fn(),
}));

// Mock the study service so study actions never hit the network
jest.mock('../../src/lib/services/study', () => ({
  sendStudyAction: jest.fn(),
  sendStudyActionStream: jest.fn(),
}));

import { sendChatMessageStream, submitFeedback } from '../../src/lib/services/chat';
import { sendStudyAction, sendStudyActionStream } from '../../src/lib/services/study';
const mockSend = sendChatMessageStream as jest.MockedFunction<typeof sendChatMessageStream>;
const mockStudyStream = sendStudyActionStream as jest.MockedFunction<typeof sendStudyActionStream>;
const mockStudyAction = sendStudyAction as jest.MockedFunction<typeof sendStudyAction>;
const mockFeedback = submitFeedback as jest.MockedFunction<typeof submitFeedback>;

const passage = (doc: string, snippet: string) => ({
  snippet, score: 0.8, label: `${doc}.pdf`, page: 3, slide: 0, section: '', doc_id: doc,
});
const retrieved = {
  answer: '',
  citations: [passage('mining', 'First'), passage('mining', 'Second'), passage('wallets', 'Third')],
  retrieval_used: true,
  action: 'retrieve',
};

describe('OutputPane', () => {
  const defaultProps = { courseId: 'course-123', userId: 'user-1', accessToken: 'tok' };

  beforeEach(() => {
    jest.clearAllMocks();
    localStorage.clear();
  });

  describe('initial render', () => {
    it('renders the AI Tutor heading', () => {
      render(<OutputPane {...defaultProps} />);
      expect(screen.getByText('AI Tutor')).toBeInTheDocument();
    });

    it('renders the message input area', () => {
      render(<OutputPane {...defaultProps} />);
      expect(screen.getByRole('textbox', { name: /message input/i })).toBeInTheDocument();
    });

    it('renders the send button', () => {
      render(<OutputPane {...defaultProps} />);
      expect(screen.getByRole('button', { name: /send message/i })).toBeInTheDocument();
    });

    it('disables send button when input is empty', () => {
      render(<OutputPane {...defaultProps} />);
      expect(screen.getByRole('button', { name: /send message/i })).toBeDisabled();
    });

    it('shows the empty-state prompt when no messages', () => {
      render(<OutputPane {...defaultProps} />);
      // The prompt is the textarea's placeholder attribute, not rendered text,
      // so getByText would never match it.
      expect(screen.getByPlaceholderText(/type a topic/i)).toBeInTheDocument();
    });

    it('shows lesson-specific placeholder when a lesson is selected', () => {
      render(
        <OutputPane
          {...defaultProps}
          selectedLesson={{ id: 1, title: 'How Mining Works' }}
        />
      );
      const textarea = screen.getByRole('textbox', { name: /message input/i });
      expect(textarea).toHaveAttribute('placeholder', 'Ask about "How Mining Works" or pick an action above…');
    });
  });

  describe('sending a message', () => {
    it('enables send button when input has text', async () => {
      render(<OutputPane {...defaultProps} />);
      const textarea = screen.getByRole('textbox', { name: /message input/i });
      await userEvent.type(textarea, 'What is a UTXO?');
      expect(screen.getByRole('button', { name: /send message/i })).not.toBeDisabled();
    });

    it('shows user message in the thread after send', async () => {
      mockSend.mockImplementation(async () => {});

      render(<OutputPane {...defaultProps} />);
      const textarea = screen.getByRole('textbox', { name: /message input/i });
      await userEvent.type(textarea, 'What is a UTXO?');
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      expect(screen.getByText('What is a UTXO?')).toBeInTheDocument();
    });

    it('clears the input after send', async () => {
      mockSend.mockImplementation(async () => {});

      render(<OutputPane {...defaultProps} />);
      const textarea = screen.getByRole('textbox', { name: /message input/i });
      await userEvent.type(textarea, 'Hello');
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      expect(textarea).toHaveValue('');
    });

    it('shows loading dots while waiting for response', async () => {
      mockSend.mockImplementation(() => new Promise(() => {})); // never resolves

      render(<OutputPane {...defaultProps} />);
      const textarea = screen.getByRole('textbox', { name: /message input/i });
      await userEvent.type(textarea, 'Question?');
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      expect(screen.getByLabelText(/loading response/i)).toBeInTheDocument();
    });

    it('shows assistant reply after response arrives', async () => {
      mockSend.mockImplementation(async (_c, _m, onToken) => {
        onToken('Bitcoin is a peer-to-peer currency.');
      });

      render(<OutputPane {...defaultProps} />);
      const textarea = screen.getByRole('textbox', { name: /message input/i });
      await userEvent.type(textarea, 'What is Bitcoin?');
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      await waitFor(() => {
        expect(screen.getByText('Bitcoin is a peer-to-peer currency.')).toBeInTheDocument();
      });
    });

    it('sends via Enter key (without Shift)', async () => {
      mockSend.mockImplementation(async () => {});

      render(<OutputPane {...defaultProps} />);
      const textarea = screen.getByRole('textbox', { name: /message input/i });
      await userEvent.type(textarea, 'Question?{Enter}');

      expect(mockSend).toHaveBeenCalledWith(
        'course-123',
        'Question?',
        expect.any(Function),
        expect.any(Function),
        'tok',
        expect.any(Array),
        expect.any(AbortSignal),
      );
    });

    it('keeps the history of a long chat within the limits of the API', async () => {
      mockSend.mockImplementation(async () => {});
      const stored = Array.from({ length: 12 }, (_, i) => ({
        role: i % 2 ? 'assistant' : 'user',
        content: `${i} `.padEnd(2500, 'x'),
      }));
      localStorage.setItem('study:user-1:course-123', JSON.stringify(stored));

      render(<OutputPane {...defaultProps} />);
      await userEvent.type(screen.getByRole('textbox', { name: /message input/i }), 'And then?{Enter}');

      const history = mockSend.mock.calls[0][5] ?? [];
      expect(history).toHaveLength(10);
      expect(history[0].content).toMatch(/^2 /);
      expect(history[9].content).toMatch(/^11 /);
      expect(history.every((entry) => entry.content.length === 2000)).toBe(true);
    });

    it('calls sendChatMessageStream with correct courseId and accessToken', async () => {
      mockSend.mockImplementation(async () => {});

      render(<OutputPane courseId="my-course" accessToken="my-token" />);
      const textarea = screen.getByRole('textbox', { name: /message input/i });
      await userEvent.type(textarea, 'Test question');
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      expect(mockSend).toHaveBeenCalledWith(
        'my-course',
        'Test question',
        expect.any(Function),
        expect.any(Function),
        'my-token',
        expect.any(Array),
        expect.any(AbortSignal),
      );
    });
  });

  describe('history', () => {
    const history = (content: string) => JSON.stringify([{ role: 'user', content }]);

    it('shows a user their own history only', async () => {
      mockSend.mockImplementation(async (_c, _m, onToken) => onToken('An answer.'));
      const first = render(<OutputPane {...defaultProps} />);
      await userEvent.type(screen.getByRole('textbox', { name: /message input/i }), 'My question{Enter}');
      await screen.findByText('An answer.');
      first.unmount();

      const other = render(<OutputPane {...defaultProps} userId="user-2" />);
      expect(screen.queryByText('My question')).not.toBeInTheDocument();
      other.unmount();

      render(<OutputPane {...defaultProps} />);
      expect(screen.getByText('My question')).toBeInTheDocument();
    });

    it('neither shows nor sends the history saved without a user', async () => {
      mockSend.mockImplementation(async () => {});
      localStorage.setItem('study:course-123', history('Old question'));
      localStorage.setItem('study:undefined:course-123', history('Old question'));

      const { unmount } = render(<OutputPane {...defaultProps} userId={undefined} />);
      expect(screen.queryByText('Old question')).not.toBeInTheDocument();
      unmount();
      render(<OutputPane {...defaultProps} />);
      expect(screen.queryByText('Old question')).not.toBeInTheDocument();
      await userEvent.type(screen.getByRole('textbox', { name: /message input/i }), 'New question{Enter}');

      expect(mockSend.mock.calls[0][5]).toEqual([]);
      expect(localStorage.getItem('study:course-123')).toBeNull();
    });

    it('starts over when asked, for this user only', async () => {
      localStorage.setItem('study:user-1:course-123', history('Mine'));
      localStorage.setItem('study:user-2:course-123', history('Theirs'));

      render(<OutputPane {...defaultProps} />);
      await userEvent.click(screen.getByRole('button', { name: /start over/i }));

      expect(localStorage.getItem('study:user-1:course-123')).toBeNull();
      expect(localStorage.getItem('study:user-2:course-123')).not.toBeNull();
    });
  });

  describe('after a reload in the middle of an answer', () => {
    const forever = () => new Promise<void>(() => {});
    const complete = [
      { role: 'user', content: 'What is a block?' },
      { role: 'assistant', content: 'A list of transactions.' },
    ];

    beforeEach(() => localStorage.setItem('study:user-1:course-123', JSON.stringify(complete)));

    function reload(unmount: () => void) {
      unmount();
      mockSend.mockReset();
      mockStudyStream.mockReset();
      render(<OutputPane {...defaultProps} />);
      expect(screen.getByText('A list of transactions.')).toBeInTheDocument();
    }

    it.each([['cut', 'Every 37 sec'], ['not started', '']])(
      'says that a typed question was interrupted (%s) and asks it again',
      async (_name, part) => {
        mockSend.mockImplementation((_c, _m, onToken) => {
          if (part) onToken(part);
          return forever();
        });
        const { unmount } = render(<OutputPane {...defaultProps} />);
        await userEvent.type(screen.getByRole('textbox', { name: /message input/i }), 'How often?{Enter}');
        expect(screen.queryByText(/answer interrupted/i)).not.toBeInTheDocument();
        reload(unmount);

        expect(screen.getByText(/answer interrupted/i).textContent).toContain(part);
        mockSend.mockImplementation(async (_c, _m, onToken) => onToken('Every ten minutes.'));
        fireEvent.click(screen.getByRole('button', { name: /retry/i }));
        expect(await screen.findByText('Every ten minutes.')).toBeInTheDocument();
        expect(screen.getAllByText('How often?')).toHaveLength(1);
        expect(screen.queryByText(/answer interrupted/i)).not.toBeInTheDocument();
        expect(mockSend.mock.calls[0][5]).toEqual(complete);
      },
    );

    it('says that a study action was interrupted and runs the same one again', async () => {
      mockStudyStream.mockImplementation((_c, _a, _q, onToken) => {
        onToken('Half of the');
        return forever();
      });
      const { unmount } = render(<OutputPane {...defaultProps} />);
      fireEvent.change(screen.getByRole('textbox', { name: /message input/i }), { target: { value: 'Mining' } });
      fireEvent.click(screen.getByRole('button', { name: /explain/i }));
      await screen.findByText('Half of the');
      reload(unmount);

      expect(screen.getByText(/answer interrupted/i)).toBeInTheDocument();
      mockStudyStream.mockImplementation(async (_c, _a, _q, onToken) => onToken('The whole answer'));
      fireEvent.click(screen.getByRole('button', { name: /retry/i }));
      expect(await screen.findByText('Suggested next actions')).toBeInTheDocument();
      expect(screen.getByText('The whole answer')).toBeInTheDocument();
      expect(mockStudyStream.mock.calls[0].slice(0, 3)).toEqual(['course-123', 'explain', 'Mining']);
      expect(mockSend).not.toHaveBeenCalled();
    });

    it('leaves a complete answer as it is', async () => {
      mockSend.mockImplementation(async (_c, _m, onToken) => onToken('Every ten minutes.'));
      const { unmount } = render(<OutputPane {...defaultProps} />);
      await userEvent.type(screen.getByRole('textbox', { name: /message input/i }), 'How often?{Enter}');
      await screen.findByText('Every ten minutes.');
      reload(unmount);

      expect(screen.getByText('Every ten minutes.')).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /retry/i })).not.toBeInTheDocument();
    });
  });

  describe('a question asked while a study action streams', () => {
    async function askDuringSummary() {
      let fail!: (err: Error) => void;
      mockStudyStream.mockImplementationOnce((_c, _a, _q, onToken) => {
        onToken('Half of the summary');
        return new Promise((_resolve, reject) => { fail = reject; });
      });
      mockSend.mockImplementation(async (_c, _m, onToken) => onToken('A good answer.'));
      const page = render(<OutputPane {...defaultProps} />);
      const input = screen.getByRole('textbox', { name: /message input/i });
      fireEvent.change(input, { target: { value: 'Mining' } });
      fireEvent.click(screen.getAllByRole('button', { name: /summarize/i })[0]);
      await screen.findByText('Half of the summary');
      fireEvent.change(input, { target: { value: 'What is a block?' } });
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));
      await screen.findByText('A good answer.');
      return { ...page, fail };
    }

    it('retries the action that failed and keeps the good answer', async () => {
      const { fail } = await askDuringSummary();
      fail(new Error('Answer interrupted.'));
      mockStudyStream.mockImplementation(async (_c, _a, _q, onToken) => onToken('The whole summary'));
      fireEvent.click(await screen.findByRole('button', { name: /retry/i }));

      await screen.findByText('Suggested next actions');
      expect(screen.getByText('The whole summary')).toBeInTheDocument();
      expect(screen.getByText('A good answer.')).toBeInTheDocument();
      expect(mockSend).toHaveBeenCalledTimes(1);
      expect(mockStudyStream.mock.calls[1].slice(1, 3)).toEqual(['summarize', 'Mining']);
    });

    it('says after a reload that the action was interrupted, where it was asked', async () => {
      const { unmount } = await askDuringSummary();
      unmount();
      const { container } = render(<OutputPane {...defaultProps} />);

      expect(container.textContent).toMatch(
        /\[summarize\] Mining.*Answer interrupted.*What is a block\?.*A good answer\./s,
      );
      expect(screen.getAllByText(/answer interrupted/i)).toHaveLength(1);
    });
  });

  it('offers Retry when a typed question gets no text', async () => {
    mockSend.mockImplementationOnce(async () => {});
    render(<OutputPane {...defaultProps} />);
    await userEvent.type(screen.getByRole('textbox', { name: /message input/i }), 'How often?{Enter}');

    expect(await screen.findByText(/no response received/i)).toBeInTheDocument();
    mockSend.mockImplementation(async (_c, _m, onToken) => onToken('Every ten minutes.'));
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText('Every ten minutes.')).toBeInTheDocument();
    expect(screen.queryByText(/no response received/i)).not.toBeInTheDocument();
  });

  it('runs the action of the address once, also after a reload', async () => {
    window.history.replaceState(null, '', '/courses/course-123/study?q=Blocks&action=explain');
    mockStudyStream.mockImplementation(async (_c, _a, _q, onToken) => onToken('An answer'));
    render(<OutputPane {...defaultProps} initialQuery="Blocks" initialAction="explain" />);

    expect(await screen.findByText('An answer')).toBeInTheDocument();
    expect(window.location.pathname + window.location.search).toBe('/courses/course-123/study');
  });

  describe('citations', () => {
    it('renders citation snippets when the response includes sources', async () => {
      mockSend.mockImplementation(async (_c, _m, onToken, onCitations) => {
        onToken('Answer with sources.');
        onCitations([
          { snippet: 'The first source text.', score: 0.95 },
          { snippet: 'The second source text.', score: 0.80 },
        ]);
      });

      render(<OutputPane {...defaultProps} />);
      const textarea = screen.getByRole('textbox', { name: /message input/i });
      await userEvent.type(textarea, 'Question?');
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      await waitFor(() => {
        fireEvent.click(screen.getByRole('button', { name: /show 2 sources/i }));
      });
      await waitFor(() => {
        expect(screen.getByText(/the first source text/i)).toBeInTheDocument();
        expect(screen.getByText(/the second source text/i)).toBeInTheDocument();
      });
    });

    it('shows relevance percentage for each citation', async () => {
      mockSend.mockImplementation(async (_c, _m, onToken, onCitations) => {
        onToken('Answer.');
        onCitations([{ snippet: 'Snippet.', score: 0.92 }]);
      });

      render(<OutputPane {...defaultProps} />);
      await userEvent.type(
        screen.getByRole('textbox', { name: /message input/i }),
        'Question?'
      );
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      await waitFor(() => {
        fireEvent.click(screen.getByRole('button', { name: /show 1 source/i }));
      });
      await waitFor(() => {
        expect(screen.getByText(/92%/)).toBeInTheDocument();
      });
    });

    it('shows source toggle button when citations are present', async () => {
      mockSend.mockImplementation(async (_c, _m, onToken, onCitations) => {
        onToken('Answer.');
        onCitations([{ snippet: 'Source.', score: 0.9 }]);
      });

      render(<OutputPane {...defaultProps} />);
      await userEvent.type(
        screen.getByRole('textbox', { name: /message input/i }),
        'Q?'
      );
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      await waitFor(() => {
        expect(screen.getByRole('button', { name: /show 1 source/i })).toBeInTheDocument();
      });
    });

    it('does not render Sources section when citations array is empty', async () => {
      mockSend.mockImplementation(async () => {});

      render(<OutputPane {...defaultProps} />);
      await userEvent.type(
        screen.getByRole('textbox', { name: /message input/i }),
        'Q?'
      );
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      await waitFor(() => {
        expect(screen.queryByRole('button', { name: /show.*source/i })).not.toBeInTheDocument();
      });
    });
  });

  describe('error handling', () => {
    it.each(['explain', 'quiz'] as const)(
      'shows a retrieval service failure for %s without claiming no passages matched',
      async (action) => {
        const message = 'The course search service is unavailable. Please try again shortly.';
        jest.mocked(sendStudyAction).mockRejectedValue(new Error(message));
        mockStudyStream.mockRejectedValue(new Error(message));
        const onActionResult = jest.fn();

        render(<OutputPane {...defaultProps} onActionResult={onActionResult} />);
        fireEvent.click(screen.getAllByRole('button', { name: new RegExp(action, 'i') })[0]);

        expect(await screen.findByText(`Error: ${message}`)).toBeInTheDocument();
        expect(screen.queryByText(/cites no passage of the course/i)).not.toBeInTheDocument();
        expect(screen.queryByText(/no response received/i)).not.toBeInTheDocument();
        expect(screen.queryByLabelText(/loading response/i)).not.toBeInTheDocument();
        expect(onActionResult).not.toHaveBeenCalled();
      },
    );

    it('tells a user who asks too often to wait, not that the connection was lost', async () => {
      mockSend.mockRejectedValue(new ApiError(429, 'Too many requests. Please try again in a few seconds.'));
      render(<ToastProvider><OutputPane {...defaultProps} /></ToastProvider>);
      await userEvent.type(screen.getByRole('textbox', { name: /message input/i }), 'Question?{Enter}');

      expect(await screen.findByRole('alert')).toHaveTextContent('Too many requests.');
      expect(screen.queryByText(/connection lost/i)).not.toBeInTheDocument();
    });

    it('shows an error message in the thread when the API call fails', async () => {
      mockSend.mockRejectedValue(new Error('Network error'));

      render(<OutputPane {...defaultProps} />);
      const textarea = screen.getByRole('textbox', { name: /message input/i });
      await userEvent.type(textarea, 'Question?');
      fireEvent.click(screen.getByRole('button', { name: /send message/i }));

      await waitFor(() => {
        expect(screen.getByText(/network error/i)).toBeInTheDocument();
      });
    });
  });
  describe('streaming study actions', () => {
    it('marks a partial action interrupted and retries the same action and query', async () => {
      const onActionResult = jest.fn();
      mockStudyStream
        .mockImplementationOnce(async (_course, _action, _query, onToken) => {
          onToken('Partial answer');
          throw new Error('Answer interrupted. Please retry.');
        })
        .mockImplementationOnce(async (_course, _action, _query, onToken, onCitations) => {
          onToken('Complete answer');
          onCitations([]);
        });
      render(<StrictMode><OutputPane {...defaultProps} onActionResult={onActionResult} /></StrictMode>);
      fireEvent.change(screen.getByRole('textbox', { name: /message input/i }), { target: { value: 'Original question' } });
      fireEvent.click(screen.getAllByRole('button', { name: /explain/i })[0]);
      expect(await screen.findByText('Error: Answer interrupted. Please retry.')).toBeInTheDocument();
      expect(screen.getByText('Partial answer')).toBeInTheDocument();
      expect(screen.getByText('Interrupted')).toBeInTheDocument();
      expect(onActionResult).not.toHaveBeenCalled();
      fireEvent.change(screen.getByRole('textbox', { name: /message input/i }), { target: { value: 'Different question' } });
      fireEvent.click(screen.getByRole('button', { name: /retry/i }));
      await waitFor(() => expect(screen.getByText('Complete answer')).toBeInTheDocument());
      expect(mockStudyStream).toHaveBeenLastCalledWith('course-123', 'explain', 'Original question', expect.any(Function), expect.any(Function), 'tok', false, expect.any(AbortSignal), undefined);
      expect(onActionResult).toHaveBeenCalledTimes(1);
      expect(mockSend).not.toHaveBeenCalled();
    });

    it('offers a retry when generation fails before any output', async () => {
      const onActionResult = jest.fn();
      mockStudyStream.mockRejectedValueOnce(new Error('Answer generation failed. Please try again.'));
      render(<OutputPane {...defaultProps} onActionResult={onActionResult} />);
      fireEvent.click(screen.getAllByRole('button', { name: /derive/i })[0]);
      expect(await screen.findByText('Error: Answer generation failed. Please try again.')).toBeInTheDocument();
      expect(onActionResult).not.toHaveBeenCalled();
      fireEvent.click(screen.getByRole('button', { name: /retry/i }));
      await waitFor(() => expect(mockStudyStream).toHaveBeenCalledTimes(2));
      expect(mockStudyStream.mock.calls[1][1]).toBe('derive');
    });

    it('renders the streamed answer under React StrictMode', async () => {
      // StrictMode invokes state updaters twice in development. An updater with
      // side effects dropped every token and showed "No response received.".
      mockStudyStream.mockImplementation(async (_course, _action, _query, onToken, onCitations) => {
        onToken('Hello');
        onToken(' world');
        onCitations([]);
      });

      const { container } = render(
        <StrictMode>
          <OutputPane {...defaultProps} />
        </StrictMode>
      );
      fireEvent.click(screen.getAllByRole('button', { name: /explain/i })[0]);

      await waitFor(() => expect(mockStudyStream).toHaveBeenCalled());
      await waitFor(() => expect(screen.queryByLabelText(/loading response/i)).not.toBeInTheDocument());
      expect(container).toHaveTextContent(/Hello\s*world/);
      expect(container).not.toHaveTextContent(/no response received/i);
    });

    it('reports an empty stream as no response', async () => {
      mockStudyStream.mockImplementation(async () => {});

      render(
        <StrictMode>
          <OutputPane {...defaultProps} />
        </StrictMode>
      );
      fireEvent.click(screen.getAllByRole('button', { name: /explain/i })[0]);

      expect(await screen.findByText(/no response received/i)).toBeInTheDocument();
    });

    it.each(['quiz', 'oral'] as const)(
      'streams %s without revealing the answer before the practice card is ready',
      async (action) => {
        const hiddenAnswer = 'The answer should stay hidden.';
        const question = 'What does a wallet track?';
        const output = action === 'quiz'
          ? `Q1: ${question}\nA) Transactions\nB) Outputs\nAnswer: B) ${hiddenAnswer}`
          : `Q1: ${question}\nModel answer: ${hiddenAnswer}`;
        let finish!: () => void;
        const pending = new Promise<void>((resolve) => { finish = resolve; });
        mockStudyStream.mockImplementation(async (_course, _action, _query, onToken, onCitations) => {
          onToken(output);
          await pending;
          onCitations([]);
        });

        render(
          <OutputPane
            {...defaultProps}
            hasIndexedDocs
            initialAction={action}
            initialQuery="Bitcoin"
          />
        );

        expect(await screen.findByText('Preparing practice questions…')).toBeInTheDocument();
        expect(screen.queryByText(hiddenAnswer, { exact: false })).not.toBeInTheDocument();
        expect(mockStudyStream).toHaveBeenCalledWith(
          'course-123', action, 'Bitcoin', expect.any(Function), expect.any(Function), 'tok', false, expect.any(AbortSignal), undefined,
        );
        expect(sendStudyAction).not.toHaveBeenCalled();
        finish();
        expect(await screen.findByText(question)).toBeInTheDocument();
        expect(screen.queryByText(hiddenAnswer, { exact: false })).not.toBeInTheDocument();
      },
    );

    it.each(['quiz', 'oral'] as const)(
      'hides unfinished answers after a %s stream is interrupted',
      async (action) => {
        mockStudyStream.mockImplementationOnce(async (_course, _action, _query, onToken) => {
          onToken('Answer: unfinished response');
          throw new Error('Answer interrupted. Please retry.');
        });
        render(<OutputPane {...defaultProps} hasIndexedDocs initialAction={action} initialQuery="Bitcoin" />);

        expect(await screen.findByText('Error: Answer interrupted. Please retry.')).toBeInTheDocument();
        expect(screen.getByText('Interrupted')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument();
        expect(screen.queryByText(/unfinished response/i)).not.toBeInTheDocument();
      },
    );
  });

  describe('without documents', () => {
    it('sends the reader to the workspace and blocks the study actions', () => {
      render(<OutputPane {...defaultProps} hasIndexedDocs={false} />);
      expect(screen.getByText('No documents indexed yet')).toBeInTheDocument();
      expect(screen.getByRole('link', { name: /go to workspace/i })).toHaveAttribute(
        'href', '/courses/course-123',
      );
      expect(screen.getByRole('button', { name: /explain/i })).toBeDisabled();
    });
  });

  describe('retrieval without generation', () => {
    const lesson = { id: 1, title: 'How Mining Works' };

    it('retrieves for the selected lesson, reports it and shows the share of each document', async () => {
      mockStudyAction.mockResolvedValue(retrieved);
      const onActionResult = jest.fn();
      render(<OutputPane {...defaultProps} selectedLesson={lesson} onActionResult={onActionResult} />);
      fireEvent.click(screen.getByRole('button', { name: /retrieve/i }));

      fireEvent.click(await screen.findByRole('button', { name: /evidence · 3/i }));
      const bySource = screen.getByText('By source').parentElement;
      expect(bySource).toHaveTextContent('mining.pdf67%');
      expect(bySource).toHaveTextContent('wallets.pdf33%');
      expect(mockStudyAction).toHaveBeenCalledWith(
        'course-123', 'retrieve', 'How Mining Works', 'tok', false, undefined,
      );
      expect(onActionResult).toHaveBeenCalledWith(retrieved, lesson);
      expect(screen.queryByLabelText(/loading response/i)).not.toBeInTheDocument();
    });

    it.each(['retrieve', 'explain'])('leaves the room to the answer of %s', async (action) => {
      mockStudyAction.mockResolvedValue(retrieved);
      mockStudyStream.mockImplementation(async (_course, _action, _query, onToken, onCitations) => {
        onCitations(retrieved.citations);
        onToken('Study answer');
      });
      render(<OutputPane {...defaultProps} selectedLesson={lesson} />);
      fireEvent.click(screen.getAllByRole('button', { name: new RegExp(action, 'i') })[0]);

      const evidence = await screen.findByRole('button', { name: /evidence · 3/i });
      expect(evidence).toHaveTextContent('▸');
      expect(screen.queryByText('By source')).not.toBeInTheDocument();
    });

    it('opens one drawer at a time and closes it again', async () => {
      mockStudyAction.mockResolvedValue(retrieved);
      render(<OutputPane {...defaultProps} />);
      fireEvent.click(screen.getByRole('button', { name: /retrieve/i }));
      fireEvent.click(await screen.findByRole('button', { name: /evidence · 3/i }));
      expect(screen.getByText('By source')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /inspect/i }));
      expect(screen.queryByText('By source')).not.toBeInTheDocument();
      expect(screen.getByText(/chunks_found: 3/)).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /evidence · 3/i }));
      expect(screen.queryByText(/chunks_found/)).not.toBeInTheDocument();
      expect(screen.getByText('By source')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /evidence · 3/i }));
      expect(screen.queryByText('By source')).not.toBeInTheDocument();
    });

    it('runs a study action without the model in RAG-only mode', async () => {
      mockStudyAction.mockResolvedValue({ ...retrieved, action: 'explain' });
      render(<OutputPane {...defaultProps} />);
      fireEvent.click(screen.getByRole('button', { name: /rag only/i }));
      fireEvent.change(screen.getByRole('textbox', { name: /message input/i }), { target: { value: 'Mining' } });
      fireEvent.click(screen.getAllByRole('button', { name: /explain/i })[0]);

      expect(await screen.findByText(/showing source passages below/i)).toBeInTheDocument();
      expect(mockStudyAction).toHaveBeenCalledWith('course-123', 'explain', 'Mining', 'tok', true, undefined);
      expect(mockStudyStream).not.toHaveBeenCalled();
    });

    it('answers a typed question with passages only in RAG-only mode', async () => {
      mockStudyAction.mockResolvedValue(retrieved);
      render(<OutputPane {...defaultProps} />);
      fireEvent.click(screen.getByRole('button', { name: /rag only/i }));
      const input = screen.getByRole('textbox', { name: /message input/i });
      fireEvent.change(input, { target: { value: 'What is mining?' } });
      fireEvent.keyDown(input, { key: 'Enter' });

      await waitFor(() =>
        expect(mockStudyAction).toHaveBeenCalledWith('course-123', 'retrieve', 'What is mining?', 'tok', true, undefined),
      );
      expect(mockSend).not.toHaveBeenCalled();
    });

    it('shows why a retrieval failed and accepts another request', async () => {
      mockStudyAction.mockRejectedValue(new Error('The course search service is unavailable.'));
      render(<OutputPane {...defaultProps} />);
      fireEvent.click(screen.getByRole('button', { name: /retrieve/i }));

      expect(
        await screen.findByText('Error: The course search service is unavailable.'),
      ).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /retrieve/i })).toBeEnabled();
      fireEvent.click(screen.getByRole('button', { name: /retry/i }));
      await waitFor(() => expect(mockStudyAction).toHaveBeenCalledTimes(2));
    });
  });

  describe('after an answer', () => {
    async function ask(question: string) {
      const user = userEvent.setup();
      render(<ToastProvider><OutputPane {...defaultProps} /></ToastProvider>);
      await user.type(screen.getByRole('textbox', { name: /message input/i }), `${question}{Enter}`);
      return user;
    }

    it('leaves a failed question out of the conversation sent with the next one', async () => {
      mockSend
        .mockRejectedValueOnce(new Error('Network error'))
        .mockImplementationOnce(async (_c, _m, onToken) => onToken('A chain of blocks.'));
      const user = await ask('What is Bitcoin?');
      await screen.findByRole('button', { name: /retry/i });
      await user.type(screen.getByRole('textbox', { name: /message input/i }), 'What is a block?{Enter}');

      await screen.findByText('A chain of blocks.');
      expect(mockSend.mock.calls[1][5]).toEqual([]);
    });

    it('retries a failed question in place of the failed answer', async () => {
      mockSend
        .mockRejectedValueOnce(new Error('Network error'))
        .mockImplementationOnce(async (_c, _m, onToken) => onToken('A chain of blocks.'));
      const user = await ask('What is Bitcoin?');
      expect(await screen.findByRole('alert')).toHaveTextContent('Network error');
      await user.click(screen.getByRole('button', { name: /retry/i }));

      expect(await screen.findByText('A chain of blocks.')).toBeInTheDocument();
      expect(screen.getAllByText('What is Bitcoin?')).toHaveLength(1);
      expect(screen.queryByText('⚠ Network error')).not.toBeInTheDocument();
      expect(mockSend.mock.calls[1][1]).toBe('What is Bitcoin?');
      expect(mockSend.mock.calls[1][5]).toEqual([]);
      expect(screen.queryByRole('button', { name: /retry/i })).not.toBeInTheDocument();
    });

    it.each([['Helpful', 1], ['Not helpful', -1]])(
      'sends the rating "%s" with its question and answer',
      async (label, rating) => {
        mockSend.mockImplementation(async (_c, _m, onToken) => onToken('A chain of blocks.'));
        mockFeedback.mockResolvedValue(undefined);
        const user = await ask('What is Bitcoin?');
        await user.click(await screen.findByTitle(label));

        expect(await screen.findByText('Thanks for the feedback')).toBeInTheDocument();
        expect(mockFeedback).toHaveBeenCalledWith(
          'course-123', expect.any(String), 'What is Bitcoin?', 'A chain of blocks.', rating, 'tok',
        );
      },
    );

    it('lets the student rate the answer that takes the place of a rated one', async () => {
      mockSend
        .mockRejectedValueOnce(new Error('Network error'))
        .mockImplementationOnce(async (_c, _m, onToken) => onToken('A chain of blocks.'));
      mockFeedback.mockResolvedValue(undefined);
      const user = await ask('What is Bitcoin?');
      await user.click(await screen.findByTitle('Not helpful'));
      await screen.findByText('Thanks for the feedback');
      await user.click(screen.getByRole('button', { name: /retry/i }));

      await screen.findByText('A chain of blocks.');
      expect(screen.queryByText('Thanks for the feedback')).not.toBeInTheDocument();
      expect(screen.getByTitle('Helpful')).toBeInTheDocument();
    });

    it('does not thank for a rating that was not saved', async () => {
      mockSend.mockImplementation(async (_c, _m, onToken) => onToken('A chain of blocks.'));
      mockFeedback.mockRejectedValue(new Error('Internal error'));
      const user = await ask('What is Bitcoin?');
      await user.click(await screen.findByTitle('Helpful'));

      expect(await screen.findByRole('alert')).toHaveTextContent('Could not save feedback.');
      expect(screen.queryByText('Thanks for the feedback')).not.toBeInTheDocument();
      expect(screen.getByTitle('Helpful')).toBeInTheDocument();
    });

    it('copies the answer of a question and of a study action', async () => {
      mockSend.mockImplementation(async (_c, _m, onToken) => onToken('Chat answer'));
      mockStudyStream.mockImplementation(async (_c, _a, _q, onToken) => onToken('Study answer'));
      const user = await ask('What is Bitcoin?');
      await screen.findByText('Chat answer');
      await user.click(screen.getByRole('button', { name: /explain/i }));
      await screen.findByText('Suggested next actions');
      const [chat, study] = screen.getAllByTitle('Copy answer');

      await user.click(chat);
      expect(await navigator.clipboard.readText()).toBe('Chat answer');
      expect(await within(chat).findByText('✓')).toBeInTheDocument();
      await user.click(study);
      expect(await navigator.clipboard.readText()).toBe('Study answer');
    });

    it('suggests other actions on the same topic', async () => {
      mockStudyStream.mockImplementation(async (_c, _a, _q, onToken) => onToken('Study answer'));
      render(<OutputPane {...defaultProps} initialAction="derive" initialQuery="Halving" />);
      const suggestions = (await screen.findByText('Suggested next actions')).parentElement!;
      expect(within(suggestions).queryByRole('button', { name: /derive/i })).not.toBeInTheDocument();
      fireEvent.change(screen.getByRole('textbox', { name: /message input/i }), { target: { value: 'Something else' } });
      fireEvent.click(within(suggestions).getByRole('button', { name: /oral follow-ups/i }));

      await waitFor(() => expect(mockStudyStream).toHaveBeenCalledTimes(2));
      expect(mockStudyStream.mock.calls[1].slice(0, 3)).toEqual(['course-123', 'oral', 'Halving']);
    });
  });

  describe('scrolling', () => {
    const scrolled = () => (window.HTMLElement.prototype.scrollIntoView as jest.Mock).mock.contexts;

    it('leaves an empty page at the top, with the study actions on the screen', () => {
      render(<OutputPane {...defaultProps} />);
      expect(scrolled()).toEqual([]);
    });

    it('brings the evidence and the inspector into view when they are opened', async () => {
      mockStudyStream.mockImplementation(async (_c, _a, _q, onToken, onCitations) => {
        onToken('Study answer');
        onCitations(retrieved.citations);
      });
      render(<OutputPane {...defaultProps} initialAction="derive" initialQuery="Halving" />);

      fireEvent.click(await screen.findByRole('button', { name: /evidence · 3/i }));
      expect(scrolled().at(-1)).toContainElement(screen.getByText('By source'));

      fireEvent.click(screen.getByRole('button', { name: /inspect/i }));
      expect(scrolled().at(-1)).toContainElement(screen.getByText('retrieval.trace'));
    });

    it('moves the page for a new message, not for each part of the answer', async () => {
      let send = (_token: string) => {};
      mockStudyStream.mockImplementation((_c, _a, _q, onToken) => {
        send = onToken;
        return new Promise(() => {});
      });
      render(<OutputPane {...defaultProps} initialAction="derive" initialQuery="Halving" />);
      await waitFor(() => expect(mockStudyStream).toHaveBeenCalled());
      act(() => send('First '));
      await screen.findByText(/First/);
      const before = scrolled().length;

      act(() => send('and second.'));

      expect(await screen.findByText(/and second/)).toBeInTheDocument();
      expect(scrolled()).toHaveLength(before);
    });

    it('closes the evidence for a new question', async () => {
      mockStudyStream.mockImplementation(async (_c, _a, _q, onToken, onCitations) => {
        onToken('Study answer');
        onCitations(retrieved.citations);
      });
      mockSend.mockImplementation(async (_c, _m, onToken) => onToken('Chat answer'));
      render(<OutputPane {...defaultProps} initialAction="derive" initialQuery="Halving" />);
      fireEvent.click(await screen.findByRole('button', { name: /evidence · 3/i }));
      expect(screen.getByText('By source')).toBeInTheDocument();

      const user = userEvent.setup();
      await user.type(screen.getByRole('textbox', { name: /message input/i }), 'And then?{Enter}');

      await screen.findByText('Chat answer');
      expect(screen.queryByText('By source')).not.toBeInTheDocument();
    });
  });

  describe('legacy localStorage migration', () => {
    it('passes accessToken to importStudyTurn and preserves localStorage when a turn import fails', async () => {
      const { createStudySession, importStudyTurn } = jest.requireMock('../../src/lib/services/studySessions');
      createStudySession.mockResolvedValueOnce({
        id: 'sess-migrated',
        course_id: 'course-123',
        title: null,
        started_at: '2026-01-01T00:00:00Z',
        last_active_at: '2026-01-01T00:00:00Z',
        turn_count: 0,
      });
      importStudyTurn.mockRejectedValueOnce(new Error('401 Unauthorized'));

      const storageKey = 'study:user-1:course-123';
      localStorage.setItem(
        storageKey,
        JSON.stringify([
          {
            role: 'action-result',
            action: 'explain',
            query: 'What is UTXO?',
            result: { answer: 'Unspent output', citations: [] },
          },
        ]),
      );

      render(<OutputPane {...defaultProps} hasIndexedDocs />);

      await waitFor(() => {
        expect(importStudyTurn).toHaveBeenCalledWith(
          'course-123',
          'sess-migrated',
          expect.objectContaining({ action: 'explain', query: 'What is UTXO?' }),
          'tok',
        );
      });
      expect(localStorage.getItem(storageKey)).not.toBeNull();
      localStorage.removeItem(storageKey);
    });
  });
});
