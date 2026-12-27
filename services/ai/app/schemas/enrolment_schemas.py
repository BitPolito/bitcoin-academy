"""Pydantic schemas for who can enrol in a course and who is enrolled."""
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict

CourseAccess = Literal["private", "link", "open"]


class UpdateAccessBody(BaseModel):
    access: CourseAccess


class EnrolledStudentSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: str
    email: Optional[str] = None
    display_name: Optional[str] = None
    enrolled_at: str


class EnrolmentSettingsSchema(BaseModel):
    """Only for who manages the course: it contains the code of the link."""

    access: CourseAccess
    join_code: Optional[str] = None
    students: List[EnrolledStudentSchema] = []


class CourseInvitationSchema(BaseModel):
    """What a link shows before the student enrols."""

    course_id: str
    title: str
    description: Optional[str] = None
    can_read: bool
