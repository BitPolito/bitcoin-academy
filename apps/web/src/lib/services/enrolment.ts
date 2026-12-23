import { apiFetch } from '@/lib/api';
import type { Course } from '@/lib/services/courses';

export const COURSE_NOT_FOUND =
  'This course does not exist, or you are not enrolled in it. Ask its owner for the link.';

export type CourseAccess = 'private' | 'link' | 'open';

export interface EnrolledStudent {
  user_id: string;
  email: string | null;
  display_name: string | null;
  enrolled_at: string;
}

export interface EnrolmentSettings {
  access: CourseAccess;
  join_code: string | null;
  students: EnrolledStudent[];
}

export interface CourseInvitation {
  course_id: string;
  title: string;
  description: string | null;
  can_read: boolean;
}

export async function getEnrolment(
  courseId: string,
  accessToken?: string
): Promise<EnrolmentSettings> {
  return apiFetch<EnrolmentSettings>(`/courses/${courseId}/enrolment`, { accessToken });
}

export async function setCourseAccess(
  courseId: string,
  access: CourseAccess,
  accessToken?: string
): Promise<EnrolmentSettings> {
  return apiFetch<EnrolmentSettings>(`/courses/${courseId}/enrolment`, {
    method: 'PATCH',
    body: { access },
    accessToken,
  });
}

export async function replaceCourseLink(
  courseId: string,
  accessToken?: string
): Promise<EnrolmentSettings> {
  return apiFetch<EnrolmentSettings>(`/courses/${courseId}/enrolment/link`, {
    method: 'POST',
    accessToken,
  });
}

export async function removeStudent(
  courseId: string,
  userId: string,
  accessToken?: string
): Promise<EnrolmentSettings> {
  return apiFetch<EnrolmentSettings>(`/courses/${courseId}/enrolment/students/${userId}`, {
    method: 'DELETE',
    accessToken,
  });
}

export async function enrolInCourse(courseId: string, accessToken?: string): Promise<Course> {
  return apiFetch<Course>(`/courses/${courseId}/enrol`, { method: 'POST', accessToken });
}

export async function getInvitation(code: string, accessToken?: string): Promise<CourseInvitation> {
  return apiFetch<CourseInvitation>(`/join/${encodeURIComponent(code)}`, { accessToken });
}

export async function joinWithLink(code: string, accessToken?: string): Promise<Course> {
  return apiFetch<Course>(`/join/${encodeURIComponent(code)}`, { method: 'POST', accessToken });
}
