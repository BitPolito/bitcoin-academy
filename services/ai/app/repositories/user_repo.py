"""User repository - data access for user aggregate."""
from typing import Optional

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Query, Session

from app.db.models import (
    AttemptAnswer,
    Certificate,
    Course,
    Enrolment,
    QuizAttempt,
    Resource,
    StudySession,
    StudyTurn,
    User,
    UserBadge,
    UserChapterProgress,
    UserCourseProgress,
    UserLessonProgress,
    UserRole,
)


class UserRepository:
    """Repository for User database operations."""

    def __init__(self, db: Session):
        """
        Initialize the repository with a database session.

        Args:
            db: SQLAlchemy database session.
        """
        self.db = db

    def get_by_id(self, user_id: str) -> Optional[User]:
        """
        Get a user by their ID.

        Args:
            user_id: The user's unique identifier.

        Returns:
            The User if found, None otherwise.
        """
        return self.db.query(User).filter(User.id == user_id).first()

    def _with_email(self, email: str) -> "Query[User]":
        """Accounts whose address is *email*, in any case. The database lowers both sides alike."""
        return self.db.query(User).filter(func.lower(User.email) == func.lower(email))

    def get_by_email(self, email: str) -> Optional[User]:
        """
        Get a user by their email address: the exact one, or the only one in any case.

        Older data can hold two accounts that differ only in case. With no exact
        match nothing tells which one is meant, so neither is returned.

        Args:
            email: The user's email address.

        Returns:
            The User if found, None otherwise.
        """
        users = self._with_email(email).all()
        exact = next((user for user in users if user.email == email), None)
        return exact or (users[0] if len(users) == 1 else None)

    def email_exists(self, email: str) -> bool:
        """
        Check if an email address is already registered, in any case.

        Args:
            email: The email address to check.

        Returns:
            True if the email exists, False otherwise.
        """
        return self._with_email(email).first() is not None

    def create(
        self,
        email: str,
        hashed_password: str,
        display_name: Optional[str] = None,
        role: UserRole = UserRole.STUDENT,
    ) -> User:
        """
        Create a new user in the database.

        Args:
            email: The user's email address.
            hashed_password: The bcrypt-hashed password.
            display_name: Optional display name.
            role: The user's role (defaults to STUDENT).

        Returns:
            The newly created User.
        """
        user = User(
            email=email,
            password_hash=hashed_password,
            display_name=display_name,
            role=role,
        )

        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)
        return user

    def is_only_admin(self, user: User) -> bool:
        """Whether no administrator would be left without this user."""
        if user.role != UserRole.ADMIN:
            return False
        # Locked, so that two administrators cannot leave at the same moment.
        return len(self.db.query(User).filter(User.role == UserRole.ADMIN).with_for_update().all()) == 1

    def replace_password(self, user: User, new_hash: str) -> bool:
        """Store a new hash, without committing. False if the password is no longer the one read."""
        result = self.db.execute(
            update(User)
            .where(User.id == user.id, User.password_hash == user.password_hash)
            .values(password_hash=new_hash)
        )
        return bool(result.rowcount == 1)  # type: ignore[attr-defined]

    def delete(self, user: User) -> None:
        """Delete the user and their personal data, without committing. Their courses stay online."""
        user_id = user.id
        attempts = select(QuizAttempt.id).where(QuizAttempt.user_id == user_id)
        self.db.execute(delete(AttemptAnswer).where(AttemptAnswer.attempt_id.in_(attempts)))
        sessions = select(StudySession.id).where(StudySession.user_id == user_id)
        self.db.execute(delete(StudyTurn).where(StudyTurn.session_id.in_(sessions)))
        for model in (
            QuizAttempt,
            StudySession,
            UserLessonProgress,
            UserChapterProgress,
            UserCourseProgress,
            UserBadge,
            Certificate,
            Enrolment,
        ):
            self.db.execute(delete(model).where(model.user_id == user_id))
        self.db.execute(update(Course).where(Course.owner_id == user_id).values(owner_id=None))
        self.db.execute(update(Resource).where(Resource.created_by == user_id).values(created_by=None))
        self.db.execute(delete(User).where(User.id == user_id))
