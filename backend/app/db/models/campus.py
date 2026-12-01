"""NEXA Campus (nexacampus.tech): the applications seen in NEXA's inbox.

Only what the notification needs to be sent once is kept: the Gmail message id, the
program and when it arrived. The applicant's name goes into the push notification and
nowhere else (not the chat, the notebook or a model: the site's privacy notice promises
the data reaches no third party). Rows older than the notice's six months are deleted.
"""

import datetime as dt

from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class CampusApplication(Base):
    __tablename__ = "campus_applications"

    id: Mapped[int] = mapped_column(primary_key=True)
    gmail_id: Mapped[str] = mapped_column(String(100), unique=True)
    program: Mapped[str] = mapped_column(String(20))  # fellow | stajyer | other
    received_at: Mapped[dt.datetime] = mapped_column(index=True)
    notified_at: Mapped[dt.datetime | None]
