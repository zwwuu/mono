import enum
import json

from sqlalchemy import Enum as SAEnum
from sqlalchemy import Integer, String, Text, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Status(enum.Enum):
    INITIAL = "INITIAL"
    PROCESSING = "PROCESSING"
    STAGED = "STAGED"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String, unique=True, index=True, nullable=False)
    job: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[Status] = mapped_column(SAEnum(Status, native_enum=False), nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[str] = mapped_column(String, nullable=False, server_default=func.now())
    updated_at: Mapped[str] = mapped_column(String, nullable=False, server_default=func.now(), onupdate=func.now())

    def to_dict(self) -> dict:
        try:
            detail = json.loads(self.detail)
        except Exception:
            detail = self.detail

        return {
            "id": self.id,
            "task_id": self.task_id,
            "job": self.job,
            "status": self.status.value if isinstance(self.status, Status) else self.status,
            "detail": detail,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
