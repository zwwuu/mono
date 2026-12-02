"""Infrastructure -- persistence: the ledger on SQLAlchemy ORM.

Implements against SQLite.

"""

import json
from typing import Optional

from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .entities import Base, Status, Task


class TaskRepository:
    """RunRepository on SQLite. One session per operation; the engine
    is created once and disposed on close(). With ``create=False``
    the database file is never created -- a dry Task reads the ledger
    (an absent file simply has no rows) without leaving one behind."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self.engine = create_engine(self.db_path, connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)

    def close(self) -> None:
        self.engine.dispose()

    def claim(self, *, task_id: str, job: str) -> bool:
        """Record a new Task. Returns False if this key was already seen."""
        with Session(self.engine) as session:
            session.add(
                Task(
                    task_id=task_id,
                    job=job,
                    status=Status.INITIAL,
                    detail="{}",
                )
            )
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                return False
        return True

    def set_status(self, task_id: str, status: Status, **detail) -> None:
        with Session(self.engine) as session:
            row = session.scalar(select(Task).where(Task.task_id == task_id))
            if row is None:
                return
            merged = json.loads(row.detail)
            merged.update(detail)
            row.status = status
            row.detail = json.dumps(merged)
            session.commit()

    def get(self, task_id: str) -> Task | None:
        with Session(self.engine) as session:
            return session.scalar(select(Task).where(Task.task_id == task_id))

    def list_by_status(self, status: Status) -> list[Task]:
        with Session(self.engine) as session:
            rows = session.scalars(
                select(Task).where(Task.status == status).order_by(Task.updated_at)
            ).all()
            return [r for r in rows]


class NullTaskRepository:
    """RunRepository with no ledger behind it. Every read answers
    empty (nothing was ever recorded, no key was ever seen) and
    every write is a no-op, so a job configured without ``db_url``
    runs without a ledger and without the dedup the ledger gives
    it: pull re-processes every file on every Task. The use cases
    call this exactly like the SQLAlchemy repository, so no Task
    path branches on whether a ledger exists."""

    def claim(self, *, task_id: str, job: str) -> bool:
        return True

    def set_status(self, task_id: str, status: Status, **detail) -> None:
        return None

    def get(self, task_id: str) -> Task | None:
        return None

    def list_by_status(self, status: Status) -> list[Task]:
        return []

    def close(self) -> None:
        return None


def build_repository(db_url: Optional[str] = None) -> NullTaskRepository | TaskRepository:
    """The ledger, or nothing"""
    if db_url is None:
        return NullTaskRepository()

    return TaskRepository(db_url)
