'use client';

import { useCallback } from 'react';
import { useParams } from 'next/navigation';
import { QuizPage } from '@/components/assessment/QuizPage';
import { getLessonQuiz } from '@/lib/services/courseBuilder';

export default function LessonQuizPage() {
  const { courseId, lessonId } = useParams<{ courseId: string; lessonId: string }>();
  const loadQuiz = useCallback((token: string) => getLessonQuiz(lessonId, token), [lessonId]);
  return <QuizPage courseId={courseId} kind="Lesson Quiz" loadQuiz={loadQuiz} />;
}
