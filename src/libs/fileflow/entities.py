import enum
import json

from sqlalchemy import Integer, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Status(enum.Enum):
    INITIAL = "INITIAL"
    PROCESSING = "PROCESSING"
    STAGED = "STAGED"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


class Task(DeclarativeBase):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[str] = mapped_column(String, primary_key=True)
    job: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[Status] = mapped_column(String, nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[str] = mapped_column(String, nullable=False, server_default=func.now())
    updated_at: Mapped[str] = mapped_column(String, nullable=False, server_default=func.now(), onupdate=func.now())

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            "task_id": self.task_id,
            "job": self.job,
            "status": self.status,
            "detail": json.loads(self.detail),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
