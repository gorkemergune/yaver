"""ORM models. Import every model module here so Alembic autogenerate sees it."""

from app.db.models.academic import Course, Holiday, Term
from app.db.models.ads import AdMetric, AdReport
from app.db.models.audit import ChangeLog, LlmUsage
from app.db.models.auth import AuthSession, DeviceKey
from app.db.models.bugs import BugReport
from app.db.models.campus import CampusApplication
from app.db.models.conversation import Attachment, Conversation, Message
from app.db.models.google import GoogleEventLink, OAuthPending, OAuthToken
from app.db.models.health import HealthCheck
from app.db.models.integrations import IntegrationCall
from app.db.models.jobs import JobRun
from app.db.models.materials import (
    CourseBook,
    CourseMaterial,
    CourseSource,
    MaterialChunk,
    MaterialSection,
    SourceItem,
    SyllabusWeek,
)
from app.db.models.office import Employee, EmployeeNote, EmployeeState, EmployeeTask
from app.db.models.planning import Followup, Memory, Task
from app.db.models.projects import Project
from app.db.models.proposals import Proposal
from app.db.models.push import PushSubscription
from app.db.models.research import ResearchNote
from app.db.models.schedule import (
    Attendance,
    AttendanceBaseline,
    BlockOverride,
    Event,
    RecurringBlock,
)
from app.db.models.screen import ScreenTimeDay
from app.db.models.secrets import AppSecret
from app.db.models.study import StudySheet
from app.db.models.weeks import WeekLabel
from app.db.models.workouts import Workout

__all__ = [
    "AdMetric",
    "AdReport",
    "AppSecret",
    "Attachment",
    "Attendance",
    "AttendanceBaseline",
    "AuthSession",
    "BlockOverride",
    "BugReport",
    "CampusApplication",
    "ChangeLog",
    "Conversation",
    "Course",
    "CourseBook",
    "CourseMaterial",
    "CourseSource",
    "DeviceKey",
    "Employee",
    "EmployeeNote",
    "EmployeeState",
    "EmployeeTask",
    "Event",
    "Followup",
    "GoogleEventLink",
    "HealthCheck",
    "Holiday",
    "IntegrationCall",
    "JobRun",
    "LlmUsage",
    "MaterialChunk",
    "MaterialSection",
    "Memory",
    "Message",
    "OAuthPending",
    "OAuthToken",
    "Project",
    "Proposal",
    "PushSubscription",
    "RecurringBlock",
    "ResearchNote",
    "ScreenTimeDay",
    "SourceItem",
    "StudySheet",
    "SyllabusWeek",
    "Task",
    "Term",
    "WeekLabel",
    "Workout",
]
