"""Read-only Strawberry GraphQL gateway with JWT and request-local DataLoaders."""

from collections import defaultdict

import strawberry
from asgiref.sync import async_to_sync, sync_to_async
from strawberry.dataloader import DataLoader
from strawberry.types import Info

from rest_framework import permissions, serializers
from rest_framework.decorators import (
    api_view, authentication_classes, permission_classes,
)
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework_simplejwt.authentication import JWTAuthentication

from .models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    BudgetEnvelope,
    CitizenProposal,
    Milestone,
    Municipality,
    OnChainCommitmentReceipt,
    QuadraticVote,
    StakeholderUser,
    WorksProject,
)
from .policies import (
    visible_anomalies,
    visible_commitment_receipts,
    visible_executions,
)


@strawberry.type
class AuthorNode:
    id: strawberry.ID
    username: str


@strawberry.type
class AnomalyNode:
    id: strawberry.ID
    anomaly_type: str
    severity: str
    disbursement_lag_pct: float
    geo_distance_km: float
    forecasted_lag_24h: float
    isolation_forest_score: float | None


@strawberry.type
class MilestoneNode:
    id: strawberry.ID
    sequence: int
    title: str
    expected_progress: str
    status: str

    @strawberry.field
    async def anomalies(self, info: Info) -> list[AnomalyNode]:
        return await info.context["milestone_anomalies"].load(int(self.id))


@strawberry.type
class WorksProjectNode:
    id: strawberry.ID
    reference: str
    status: str

    @strawberry.field
    async def milestones(self, info: Info) -> list[MilestoneNode]:
        return await info.context["project_milestones"].load(int(self.id))


@strawberry.type
class BudgetEnvelopeNode:
    id: strawberry.ID
    year: int
    total_amount: str


@strawberry.type
class CommitmentReceiptNode:
    id: strawberry.ID
    commitment_hash: str
    nullifier_hash: str
    commitment_scheme: str
    is_zero_knowledge_proof: bool
    tx_hash: str
    contract_address: str
    block_number: int
    network_name: str
    is_verified_on_chain: bool


@strawberry.type
class AgentExecutionNode:
    id: strawberry.ID
    thread_id: str
    trigger_source: str
    status: str
    darja_transcript: str
    retry_count: int
    final_recommendation: str
    confidence_score: float | None
    human_approved: bool
    human_approver: str

    @strawberry.field
    async def commitment_receipt(self, info: Info) -> CommitmentReceiptNode | None:
        return await info.context["execution_receipts"].load(int(self.id))


@strawberry.type
class MunicipalityNode:
    id: strawberry.ID
    name: str
    governorate: str
    code: str

    @strawberry.field
    async def budgets(self, info: Info) -> list[BudgetEnvelopeNode]:
        return await info.context["municipality_budgets"].load(int(self.id))

    @strawberry.field
    async def agent_executions(self, info: Info) -> list[AgentExecutionNode]:
        return await info.context["municipality_executions"].load(int(self.id))


@strawberry.type
class ProposalNode:
    id: strawberry.ID
    title: str
    status: str
    estimated_cost: str | None
    author_key: strawberry.Private[int]
    municipality_key: strawberry.Private[int]

    @strawberry.field
    async def author(self, info: Info) -> AuthorNode | None:
        return await info.context["authors"].load(self.author_key)

    @strawberry.field
    async def municipality(self, info: Info) -> MunicipalityNode | None:
        return await info.context["municipalities"].load(self.municipality_key)

    @strawberry.field
    async def works_project(self, info: Info) -> WorksProjectNode | None:
        return await info.context["proposal_projects"].load(int(self.id))

    @strawberry.field
    async def quadratic_votes_total(self, info: Info) -> int:
        return await info.context["proposal_vote_totals"].load(int(self.id))


@sync_to_async(thread_sensitive=True)
def author_batch(keys):
    rows = StakeholderUser.objects.filter(pk__in=keys).values("pk", "username")
    by_id = {
        row["pk"]: AuthorNode(id=strawberry.ID(str(row["pk"])), username=row["username"])
        for row in rows
    }
    return [by_id.get(key) for key in keys]


@sync_to_async(thread_sensitive=True)
def municipality_batch(keys):
    rows = Municipality.objects.filter(pk__in=keys).values("pk", "name", "governorate", "code")
    by_id = {
        row["pk"]: MunicipalityNode(
            id=strawberry.ID(str(row["pk"])),
            name=row["name"],
            governorate=row["governorate"],
            code=row["code"],
        )
        for row in rows
    }
    return [by_id.get(key) for key in keys]


@sync_to_async(thread_sensitive=True)
def budget_batch(keys):
    grouped = defaultdict(list)
    for row in BudgetEnvelope.objects.filter(municipality_id__in=keys).values(
        "pk", "municipality_id", "year", "total_amount",
    ):
        grouped[row["municipality_id"]].append(
            BudgetEnvelopeNode(
                id=strawberry.ID(str(row["pk"])),
                year=row["year"],
                total_amount=str(row["total_amount"]),
            )
        )
    return [grouped.get(key, []) for key in keys]


@sync_to_async(thread_sensitive=True)
def execution_batch(keys, user):
    grouped = defaultdict(list)
    scoped = visible_executions(user).filter(municipality_id__in=keys)
    for row in scoped.order_by("-created_at").values(
        "pk", "municipality_id", "thread_id", "trigger_source", "status",
        "darja_transcript", "retry_count", "final_recommendation", "confidence_score",
        "human_approved", "human_approver",
    ):
        if len(grouped[row["municipality_id"]]) < 10:
            grouped[row["municipality_id"]].append(
                AgentExecutionNode(
                    id=strawberry.ID(str(row["pk"])),
                    thread_id=row["thread_id"],
                    trigger_source=row["trigger_source"],
                    status=row["status"],
                    darja_transcript=row["darja_transcript"],
                    retry_count=row["retry_count"],
                    final_recommendation=row["final_recommendation"],
                    confidence_score=row["confidence_score"],
                    human_approved=row["human_approved"],
                    human_approver=row["human_approver"],
                )
            )
    return [grouped.get(key, []) for key in keys]


@sync_to_async(thread_sensitive=True)
def receipt_batch(keys, user):
    rows = visible_commitment_receipts(user).filter(
        agent_execution_id__in=keys
    ).values(
        "pk", "agent_execution_id", "commitment_hash", "nullifier_hash",
        "commitment_scheme", "tx_hash", "contract_address", "block_number",
        "network_name", "is_verified_on_chain",
    )
    by_exec = {
        row["agent_execution_id"]: CommitmentReceiptNode(
            id=strawberry.ID(str(row["pk"])),
            commitment_hash=row["commitment_hash"],
            nullifier_hash=row["nullifier_hash"],
            commitment_scheme=row["commitment_scheme"] or "SHA-256 salted hash commitment",
            is_zero_knowledge_proof=False,
            tx_hash=row["tx_hash"],
            contract_address=row["contract_address"],
            block_number=row["block_number"],
            network_name=row["network_name"],
            is_verified_on_chain=row["is_verified_on_chain"],
        )
        for row in rows
    }
    return [by_exec.get(key) for key in keys]


@sync_to_async(thread_sensitive=True)
def proposal_project_batch(keys):
    rows = WorksProject.objects.filter(proposal_id__in=keys).values("pk", "proposal_id", "reference", "status")
    by_prop = {
        row["proposal_id"]: WorksProjectNode(
            id=strawberry.ID(str(row["pk"])),
            reference=row["reference"],
            status=row["status"],
        )
        for row in rows
    }
    return [by_prop.get(key) for key in keys]


@sync_to_async(thread_sensitive=True)
def project_milestone_batch(keys):
    grouped = defaultdict(list)
    for row in Milestone.objects.filter(project_id__in=keys).order_by("sequence").values(
        "pk", "project_id", "sequence", "title", "expected_progress", "status",
    ):
        grouped[row["project_id"]].append(
            MilestoneNode(
                id=strawberry.ID(str(row["pk"])),
                sequence=row["sequence"],
                title=row["title"],
                expected_progress=str(row["expected_progress"]),
                status=row["status"],
            )
        )
    return [grouped.get(key, []) for key in keys]


@sync_to_async(thread_sensitive=True)
def milestone_anomaly_batch(keys, user):
    grouped = defaultdict(list)
    for row in visible_anomalies(user).filter(milestone_id__in=keys).order_by("-detected_at").values(
        "pk", "milestone_id", "anomaly_type", "severity",
        "disbursement_lag_pct", "geo_distance_km", "forecasted_lag_24h", "isolation_forest_score",
    ):
        if len(grouped[row["milestone_id"]]) < 10:
            grouped[row["milestone_id"]].append(
                AnomalyNode(
                    id=strawberry.ID(str(row["pk"])),
                    anomaly_type=row["anomaly_type"],
                    severity=row["severity"],
                    disbursement_lag_pct=row["disbursement_lag_pct"],
                    geo_distance_km=row["geo_distance_km"],
                    forecasted_lag_24h=row["forecasted_lag_24h"],
                    isolation_forest_score=row["isolation_forest_score"],
                )
            )
    return [grouped.get(key, []) for key in keys]


@sync_to_async(thread_sensitive=True)
def proposal_vote_total_batch(keys):
    totals = defaultdict(int)
    for row in QuadraticVote.objects.filter(proposal_id__in=keys).values("proposal_id", "votes"):
        totals[row["proposal_id"]] += int(row["votes"])
    return [totals.get(key, 0) for key in keys]


def visible_proposals(user):
    queryset = CitizenProposal.objects.all()
    if user.role not in StakeholderUser.Role.values:
        return queryset.none()
    if user.role == StakeholderUser.Role.NATIONAL_ADMIN:
        return queryset
    if user.municipality_id is None:
        return queryset.none()
    queryset = queryset.filter(municipality_id=user.municipality_id)
    if user.role == StakeholderUser.Role.COOP_MEMBER:
        queryset = queryset.filter(author=user)
    return queryset


@sync_to_async(thread_sensitive=True)
def fetch_proposals(user, first, proposal_id=None):
    queryset = visible_proposals(user).order_by("pk")
    if proposal_id is not None:
        queryset = queryset.filter(pk=proposal_id)
    rows = queryset.values(
        "pk", "title", "status", "estimated_cost", "author_id", "municipality_id",
    )[:first]
    return [
        ProposalNode(
            id=strawberry.ID(str(row["pk"])),
            title=row["title"],
            status=row["status"],
            estimated_cost=str(row["estimated_cost"]) if row["estimated_cost"] is not None else None,
            author_key=row["author_id"],
            municipality_key=row["municipality_id"],
        )
        for row in rows
    ]


@sync_to_async(thread_sensitive=True)
def fetch_municipalities(user, governorate=None):
    qs = Municipality.objects.all().order_by("name")
    if user.role != StakeholderUser.Role.NATIONAL_ADMIN:
        if user.municipality_id is None:
            return []
        qs = qs.filter(pk=user.municipality_id)
    if governorate:
        qs = qs.filter(governorate__iexact=governorate)
    return [
        MunicipalityNode(
            id=strawberry.ID(str(m.pk)),
            name=m.name,
            governorate=m.governorate,
            code=m.code,
        )
        for m in qs
    ]


@sync_to_async(thread_sensitive=True)
def fetch_executions(user, first=20):
    qs = visible_executions(user).order_by("-created_at")
    return [
        AgentExecutionNode(
            id=strawberry.ID(str(e.pk)),
            thread_id=e.thread_id,
            trigger_source=e.trigger_source,
            status=e.status,
            darja_transcript=e.darja_transcript,
            retry_count=e.retry_count,
            final_recommendation=e.final_recommendation,
            confidence_score=e.confidence_score,
            human_approved=e.human_approved,
            human_approver=e.human_approver,
        )
        for e in qs[:first]
    ]


@strawberry.type
class Query:
    @strawberry.field
    def me(self, info: Info) -> AuthorNode:
        user = info.context["user"]
        return AuthorNode(id=strawberry.ID(str(user.pk)), username=user.username)

    @strawberry.field
    async def proposals(self, info: Info, first: int = 20) -> list[ProposalNode]:
        if not 1 <= first <= 100:
            raise ValueError("first doit être compris entre 1 et 100.")
        return await fetch_proposals(info.context["user"], first)

    @strawberry.field
    async def proposal(self, info: Info, id: strawberry.ID) -> ProposalNode | None:
        try:
            proposal_id = int(id)
        except (ValueError, TypeError):
            return None
        if not 1 <= proposal_id <= 2**63 - 1:
            return None
        rows = await fetch_proposals(info.context["user"], 1, proposal_id)
        return rows[0] if rows else None

    @strawberry.field
    async def municipalities(
        self, info: Info, governorate: str | None = None,
    ) -> list[MunicipalityNode]:
        return await fetch_municipalities(info.context["user"], governorate=governorate)

    @strawberry.field
    async def agent_executions(self, info: Info, first: int = 20) -> list[AgentExecutionNode]:
        return await fetch_executions(info.context["user"], first=min(100, max(1, first)))


schema = strawberry.Schema(query=Query)


class GraphQLRequest(serializers.Serializer):
    query = serializers.CharField(max_length=12000)
    variables = serializers.JSONField(default=dict, allow_null=True)
    operationName = serializers.CharField(required=False, allow_null=True)

    def validate_variables(self, value):
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise serializers.ValidationError("variables doit être un objet JSON.")
        return value


async def execute_query(user, data):
    # New user-bound loaders for every execution: no cache shared between users,
    # and every batch enforces the same visibility policy as REST.
    context = {
        "user": user,
        "authors": DataLoader(load_fn=author_batch),
        "municipalities": DataLoader(load_fn=municipality_batch),
        "municipality_budgets": DataLoader(load_fn=budget_batch),
        "municipality_executions": DataLoader(
            load_fn=lambda keys: execution_batch(keys, user)
        ),
        "execution_receipts": DataLoader(
            load_fn=lambda keys: receipt_batch(keys, user)
        ),
        "proposal_projects": DataLoader(load_fn=proposal_project_batch),
        "project_milestones": DataLoader(load_fn=project_milestone_batch),
        "milestone_anomalies": DataLoader(
            load_fn=lambda keys: milestone_anomaly_batch(keys, user)
        ),
        "proposal_vote_totals": DataLoader(load_fn=proposal_vote_total_batch),
    }
    result = await schema.execute(
        data["query"],
        variable_values=data["variables"],
        operation_name=data.get("operationName"),
        context_value=context,
    )
    response = {"data": result.data}
    if result.errors:
        response["errors"] = [error.formatted for error in result.errors]
    return response


@api_view(["POST"])
@authentication_classes([JWTAuthentication])
@permission_classes([permissions.IsAuthenticated])
def graphql_api(request):
    if request.user.role not in StakeholderUser.Role.values:
        raise PermissionDenied("Rôle non autorisé.")
    serializer = GraphQLRequest(data=request.data)
    serializer.is_valid(raise_exception=True)
    return Response(async_to_sync(execute_query)(request.user, serializer.validated_data))
