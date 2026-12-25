/**
 * A study result without citations means that retrieval found no passages, or
 * that the model cited none. The notice must be true in both cases.
 */
import '@testing-library/jest-dom';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { StudyOutput } from '../../src/components/study/StudyOutput';

jest.mock('next/navigation', () => ({ useRouter: () => ({ push: jest.fn() }) }));

describe('StudyOutput without evidence', () => {
  const noEvidence = {
    answer: 'No relevant content found.',
    citations: [],
    retrieval_used: false,
    action: 'explain' as const,
  };

  it('says that no passage is cited and suggests a specific topic', () => {
    render(<StudyOutput result={noEvidence} courseId="course-1" />);

    expect(screen.getByText(/cites no passage of the course/i)).toBeInTheDocument();
    expect(screen.getByText(/specific concept, term or section/i)).toBeInTheDocument();
  });

  it('does not deny an answer that the model wrote without citations', () => {
    render(<StudyOutput result={{ ...noEvidence, answer: 'Miners build blocks.' }} courseId="course-1" />);

    expect(screen.getByText('Miners build blocks.')).toBeInTheDocument();
    expect(screen.getByText(/cites no passage of the course/i)).toBeInTheDocument();
    expect(screen.queryByText(/no answer was generated/i)).not.toBeInTheDocument();
  });

  it('does not claim the retrieval service is unavailable', () => {
    render(<StudyOutput result={noEvidence} courseId="course-1" />);

    expect(screen.queryByText(/temporarily unavailable/i)).not.toBeInTheDocument();
  });
});

const show = (action: string, answer: string, citations: object[] = []) =>
  render(
    <StudyOutput
      result={
        { action, answer, citations, retrieval_used: true } as Parameters<
          typeof StudyOutput
        >[0]['result']
      }
      courseId="course-1"
    />
  );
const citation = { snippet: 'Satoshi wrote', score: 0.9, label: 'Intro', page: 1, doc_id: 'd1' };

describe('quiz', () => {
  // The format the backend asks the model for (study_service.py).
  const quiz = [
    'Q: What does a miner produce?\nA) Blocks\nB) Keys\nAnswer: A) Miners assemble blocks. [ref_1]',
    'Q: What is a UTXO?\nA) A key\nB) An unspent output\nAnswer: B) It can be spent. [ref_2]',
  ].join('\n\n');

  it('hides the answer until the student checks a choice', () => {
    show('quiz', quiz);
    expect(screen.getByText('What is a UTXO?')).toBeInTheDocument();
    expect(screen.queryByText(/Miners assemble/)).not.toBeInTheDocument();
    expect(screen.queryByText('Check answer')).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('A) Blocks'));
    fireEvent.click(screen.getByText('Check answer'));
    expect(screen.getByText('✓ Correct')).toBeInTheDocument();
    expect(screen.getByText('Miners assemble blocks.')).toBeInTheDocument();
    expect(screen.queryByText('It can be spent.')).not.toBeInTheDocument();
  });

  it('shows the right letter after a wrong choice and locks the question', () => {
    show('quiz', quiz);
    fireEvent.click(screen.getByText('A) A key'));
    fireEvent.click(screen.getByText('Check answer'));
    expect(screen.getByText('✗ Correct: B')).toBeInTheDocument();
    expect(screen.getByText('B) An unspent output')).toBeDisabled();
  });

  it('reads numbered questions separated by single lines', () => {
    show('quiz', 'Q1: One?\nA) x\nAnswer: A) y\nQ2. Two?\nA) z\nAnswer: A) w');
    expect(screen.getByText('One?')).toBeInTheDocument();
    expect(screen.getByText('Two?')).toBeInTheDocument();
  });

  it('does not call a choice wrong when the model gave no answer', () => {
    show('quiz', 'Q: What is a UTXO?\nA) A key\nB) An unspent output');
    fireEvent.click(screen.getByText('B) An unspent output'));
    fireEvent.click(screen.getByText('Check answer'));
    expect(screen.queryByText(/✗/)).not.toBeInTheDocument();
    expect(screen.getByText('No answer was given for this question.')).toBeInTheDocument();
  });

  it('reveals the answer of a question without options', () => {
    show('quiz', 'Q: Explain mining.\nAnswer: A) Hashing.');
    expect(screen.queryByText('Hashing.')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('Reveal answer'));
    expect(screen.getByText('Hashing.')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Hide answer'));
    expect(screen.queryByText('Hashing.')).not.toBeInTheDocument();
  });
});

describe('oral exam', () => {
  const oral = [
    'Q1: Why proof of work?\nModel answer: It makes rewriting costly.\nFollow-up: What if hashing got cheaper?',
    'Q2: What is a fork?\nModel answer: Two valid tips.\nFollow-up: Who decides?',
  ].join('\n\n');

  it('reveals the model answer and the follow-up only after the student answers', () => {
    show('oral', oral);
    const [first] = screen.getAllByPlaceholderText(/type your answer/i);
    expect(screen.queryByText(/Submit answer/)).not.toBeInTheDocument();
    fireEvent.change(first, { target: { value: 'It costs energy' } });
    fireEvent.click(screen.getByText(/Submit answer/));
    expect(screen.getByText('It costs energy')).toBeInTheDocument();
    expect(screen.queryByText('It makes rewriting costly.')).not.toBeInTheDocument();

    fireEvent.click(screen.getByText(/See model answer/));
    expect(screen.getByText('It makes rewriting costly.')).toBeInTheDocument();
    expect(screen.getByText('What if hashing got cheaper?')).toBeInTheDocument();
    expect(screen.queryByText('Two valid tips.')).not.toBeInTheDocument();
  });

  it('shows an answer without questions, such as a refusal, as text', () => {
    show('oral', 'The topic is not covered in the course material.');
    expect(screen.getByText(/not covered in the course material/)).toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/type your answer/i)).not.toBeInTheDocument();
  });

  it('does not turn an introduction into a question', () => {
    show('oral', `Here are your questions.\n\n${oral}`);
    expect(screen.getAllByPlaceholderText(/type your answer/i)).toHaveLength(2);
  });
});

describe('sources and other answers', () => {
  it('lists open questions one per line', () => {
    show('open_questions', '1. Why?\n\n2. How?');
    expect(screen.getByText('1. Why?')).toBeInTheDocument();
    expect(screen.getByText('2. How?')).toBeInTheDocument();
  });

  it('keeps the sources of an answer closed until asked', () => {
    show('explain', 'Because.', [citation]);
    expect(screen.queryByText(/Satoshi wrote/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('Show 1 source'));
    expect(screen.getByText(/Satoshi wrote/)).toBeInTheDocument();
    fireEvent.click(screen.getByText('Hide 1 source'));
    expect(screen.queryByText(/Satoshi wrote/)).not.toBeInTheDocument();
  });

  it('shows the passages of a search directly', () => {
    show('retrieve', '', [citation]);
    expect(screen.getByText(/Satoshi wrote/)).toBeInTheDocument();
    expect(screen.queryByText(/LLM generation unavailable/)).not.toBeInTheDocument();
  });

  it('says when only the passages are available', () => {
    show('explain', '', [citation]);
    expect(screen.getByText(/LLM generation unavailable/)).toBeInTheDocument();
  });

  it('says when nothing was found', () => {
    show('retrieve', '');
    expect(screen.getByText(/no results found/i)).toBeInTheDocument();
  });

  it('copies the whole answer and confirms it', async () => {
    const writeText = jest.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    show('explain', 'Because.');
    await act(async () => {
      fireEvent.click(screen.getByTitle('Copy to clipboard'));
    });
    expect(writeText).toHaveBeenCalledWith('Because.');
    expect(screen.getByText('✓')).toBeInTheDocument();
  });
});
