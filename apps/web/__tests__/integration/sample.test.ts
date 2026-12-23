/**
 * Integration tests for sendChatMessageStream — verifies SSE parsing logic
 * end-to-end with a mocked fetch, covering token delivery, citation extraction,
 * and error handling without hitting the network.
 */
import { TextDecoder } from 'util';
import { sendChatMessageStream, submitFeedback } from '../../src/lib/services/chat';

// jsdom does not expose TextDecoder globally; polyfill from Node's util module.
Object.assign(global, { TextDecoder });

function makeStreamResponse(lines: string[]): Response {
  const body = lines.join('\n') + '\n';
  const chunks = [Buffer.from(body)];
  let idx = 0;

  const mockReader = {
    read: jest.fn().mockImplementation(() => {
      if (idx < chunks.length) {
        return Promise.resolve({ done: false, value: chunks[idx++] });
      }
      return Promise.resolve({ done: true, value: undefined });
    }),
    releaseLock: jest.fn(),
  };

  const mockResponse = {
    ok: true,
    status: 200,
    body: { getReader: () => mockReader },
  } as unknown as Response;

  return mockResponse;
}

const mockFetch = jest.fn();

beforeAll(() => {
  global.fetch = mockFetch;
});

afterAll(() => {
  // @ts-expect-error restoring
  delete global.fetch;
});

describe('sendChatMessageStream', () => {
  beforeEach(() => {
    mockFetch.mockReset();
  });

  it('delivers tokens in order via onToken callback', async () => {
    mockFetch.mockResolvedValue(makeStreamResponse([
      'data: "Hello"',
      'data: " world"',
      'data: [DONE]',
    ]));

    const tokens: string[] = [];
    await sendChatMessageStream('c1', 'hi', (t) => tokens.push(t), jest.fn(), 'tok');

    expect(tokens).toEqual(['Hello', ' world']);
  });

  it('delivers citations via onCitations when [CITATIONS] line appears', async () => {
    const citations = [{ snippet: 'UTXO basics', score: 0.9 }];
    mockFetch.mockResolvedValue(makeStreamResponse([
      'data: "answer"',
      `data: [CITATIONS]${JSON.stringify(citations)}`,
      'data: [DONE]',
    ]));

    const received: unknown[] = [];
    await sendChatMessageStream('c1', 'q', jest.fn(), (c) => received.push(c), 'tok');

    expect(received).toHaveLength(1);
    expect((received[0] as typeof citations)[0].snippet).toBe('UTXO basics');
  });

  it('ignores lines that do not start with "data: "', async () => {
    mockFetch.mockResolvedValue(makeStreamResponse([
      'event: start',
      ': keep-alive',
      'data: "token1"',
      'data: [DONE]',
    ]));

    const tokens: string[] = [];
    await sendChatMessageStream('c1', 'q', (t) => tokens.push(t), jest.fn(), 'tok');

    expect(tokens).toEqual(['token1']);
  });

  it('stops processing after [DONE] even if more lines follow', async () => {
    mockFetch.mockResolvedValue(makeStreamResponse([
      'data: "first"',
      'data: [DONE]',
      'data: "should not arrive"',
    ]));

    const tokens: string[] = [];
    await sendChatMessageStream('c1', 'q', (t) => tokens.push(t), jest.fn());

    expect(tokens).toEqual(['first']);
  });

  // OutputPane recognises the rate limit by this wording.
  it.each([
    [429, {}, 'Troppe richieste'],
    [403, { error: { message: 'You cannot open this course.' } }, 'You cannot open this course.'],
    [502, null, '502'],
  ])('explains a refused request (%s)', async (status, body, message) => {
    mockFetch.mockResolvedValue({
      ok: false,
      status,
      json: async () => {
        if (!body) throw new Error('not JSON');
        return body;
      },
    } as Response);

    await expect(sendChatMessageStream('c1', 'q', jest.fn(), jest.fn())).rejects.toThrow(message);
  });

  it('reports an answer that stops before [DONE], after delivering what arrived', async () => {
    mockFetch.mockResolvedValue(makeStreamResponse(['data: "Half an"']));
    const onToken = jest.fn();

    await expect(sendChatMessageStream('c1', 'q', onToken, jest.fn())).rejects.toThrow(
      'interrupted'
    );
    expect(onToken).toHaveBeenCalledWith('Half an');
  });

  it('reports a failure sent by the server, without adding it to the answer', async () => {
    mockFetch.mockResolvedValue(
      makeStreamResponse(['data: "Half an"', 'data: "[ERROR] Please retry."', 'data: [DONE]'])
    );
    const onToken = jest.fn();

    await expect(sendChatMessageStream('c1', 'q', onToken, jest.fn())).rejects.toThrow(
      /^Please retry\.$/
    );
    expect(onToken.mock.calls).toEqual([['Half an']]);
  });

  it('reports a connection lost while reading', async () => {
    const read = jest.fn().mockRejectedValue(new TypeError('network error'));
    mockFetch.mockResolvedValue({ ok: true, body: { getReader: () => ({ read }) } });

    await expect(sendChatMessageStream('c1', 'q', jest.fn(), jest.fn())).rejects.toThrow(
      'network error'
    );
  });

  it('keeps the answer when the citations are malformed', async () => {
    mockFetch.mockResolvedValue(
      makeStreamResponse(['data: "ok"', 'data: [CITATIONS]{broken', 'data: [DONE]'])
    );
    const onToken = jest.fn();
    const onCitations = jest.fn();

    await sendChatMessageStream('c1', 'q', onToken, onCitations);

    expect(onToken.mock.calls).toEqual([['ok']]);
    expect(onCitations).not.toHaveBeenCalled();
  });

  it('passes courseId, message, history, and auth header to fetch', async () => {
    mockFetch.mockResolvedValue(makeStreamResponse(['data: [DONE]']));

    await sendChatMessageStream(
      'btc-101',
      'What is mining?',
      jest.fn(),
      jest.fn(),
      'my-token',
      [{ role: 'user', content: 'prev question' }],
    );

    const [url, init] = mockFetch.mock.calls[0] as [string, RequestInit];
    expect(url).toContain('btc-101');
    expect((init.headers as Record<string, string>)['Authorization']).toBe('Bearer my-token');
    const body = JSON.parse(init.body as string);
    expect(body.message).toBe('What is mining?');
    expect(body.history).toHaveLength(1);
  });
});

it('sends the rating with its question and answer', async () => {
  mockFetch.mockReset().mockResolvedValue({ ok: true, status: 200, json: async () => ({}) });

  await submitFeedback('c1', 'session-1', 'What is a UTXO?', 'An output.', -1, 'tok', 'Too short');

  const [url, init] = mockFetch.mock.calls[0];
  expect(url).toMatch(/\/courses\/c1\/chat\/feedback$/);
  expect(JSON.parse(init.body)).toEqual({
    session_id: 'session-1',
    question: 'What is a UTXO?',
    answer: 'An output.',
    rating: -1,
    comment: 'Too short',
  });
});
