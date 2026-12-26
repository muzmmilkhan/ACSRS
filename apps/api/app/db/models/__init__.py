"""All ORM models. Importing this package registers every table on `Base.metadata`."""

from app.db.base import Base
from app.db.models.governance import (
    AuditLog,
    EvalRun,
    Feedback,
    MessageTemplate,
    Outbox,
    Policy,
)
from app.db.models.knowledge import (
    Escalation,
    KbChunk,
    KbDocument,
    KbSource,
    MemoryEpisode,
    MemoryFact,
    TicketSummary,
)
from app.db.models.runs import (
    ActionExecution,
    AgentRun,
    AgentStep,
    ApprovalRequest,
    ProposedAction,
)
from app.db.models.tenancy import (
    ApiKey,
    EmailMailbox,
    Permission,
    Role,
    RolePermission,
    Tenant,
    User,
    UserRole,
    WidgetSite,
)
from app.db.models.tickets import Customer, EmailMessageId, Message, Ticket

__all__ = [
    "ActionExecution",
    "AgentRun",
    "AgentStep",
    "ApiKey",
    "ApprovalRequest",
    "AuditLog",
    "Base",
    "Customer",
    "EmailMailbox",
    "EmailMessageId",
    "Escalation",
    "EvalRun",
    "Feedback",
    "KbChunk",
    "KbDocument",
    "KbSource",
    "MemoryEpisode",
    "MemoryFact",
    "Message",
    "MessageTemplate",
    "Outbox",
    "Permission",
    "Policy",
    "ProposedAction",
    "Role",
    "RolePermission",
    "Tenant",
    "Ticket",
    "TicketSummary",
    "User",
    "UserRole",
    "WidgetSite",
]
