"""Domain models package.

The models are split by bounded context instead of living in a single
monolithic file.  Importing this package registers every model with Django,
so existing ``from tunisovereign_core.models import ...`` imports keep working.
"""

from .funding import FundingTranche, MilestoneValidation, ProjectFundingPlan
from .organization import (
    BudgetEnvelope,
    Municipality,
    ResidencyVerificationAudit,
    StakeholderUser,
    StakeholderUserManager,
)
from .proposals import (
    CitizenProposal,
    Contribution,
    InspectionReport,
    InspectionReview,
    Milestone,
    ProposalSimilarityReview,
    QuadraticVote,
    WorksProject,
)
from .telemetry import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    ExternalContextEvent,
    MunicipalTelemetryReading,
    OnChainCommitmentReceipt,
)

__all__ = [
    "AgentLoopExecution",
    "AnomalyAndForecastEvent",
    "BudgetEnvelope",
    "CitizenProposal",
    "Contribution",
    "ExternalContextEvent",
    "FundingTranche",
    "InspectionReport",
    "InspectionReview",
    "Milestone",
    "MilestoneValidation",
    "MunicipalTelemetryReading",
    "Municipality",
    "OnChainCommitmentReceipt",
    "ProjectFundingPlan",
    "ProposalSimilarityReview",
    "QuadraticVote",
    "ResidencyVerificationAudit",
    "StakeholderUser",
    "StakeholderUserManager",
    "WorksProject",
]
