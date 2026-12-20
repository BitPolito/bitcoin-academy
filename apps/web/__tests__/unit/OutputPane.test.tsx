import '@testing-library/jest-dom';
import { StrictMode } from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
jest.mock('../../src/lib/services/studySessions', () => ({
  ...jest.requireActual('../../src/lib/services/studySessions'),
  createStudySession: jest.fn(),
  importStudyTurn: jest.fn(),
}));

import { OutputPane } from '../../src/components/study/OutputPane';

// scrollIntoView is not implemented in jsdom
beforeAll(() => {
  window.HTMLElement.prototype.scrollIntoView = jest.fn();
});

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

import { sendChatMessageStream } from '../../src/lib/services/chat';
import { sendStudyAction, sendStudyActionStream } from '../../src/lib/services/study';
const mockSend = sendChatMessageStream as jest.MockedFunction<typeof sendChatMessageStream>;
const mockStudyStream = sendStudyActionStream as jest.MockedFunction<typeof sendStudyActionStream>;

describe('OutputPane', () => {
  const defaultProps = { courseId: 'course-123', accessToken: 'tok' };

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
      );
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
      );
    });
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
        expect(screen.queryByText(/no passages from this course matched/i)).not.toBeInTheDocument();
        expect(screen.queryByText(/no response received/i)).not.toBeInTheDocument();
        expect(screen.queryByLabelText(/loading response/i)).not.toBeInTheDocument();
        expect(onActionResult).not.toHaveBeenCalled();
      },
    );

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
      expect(mockStudyStream).toHaveBeenLastCalledWith(
        'course-123', 'explain', 'Original question', expect.any(Function), expect.any(Function), 'tok', false, undefined,
      );
      expect(onActionResult).toHaveBeenCalledTimes(1);
      expect(mockSend).not.toHaveBeenCalled();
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
          'course-123', action, 'Bitcoin', expect.any(Function), expect.any(Function), 'tok', false, undefined,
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

      const storageKey = 'bitpolito_study_history_course-123';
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
