"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from pathlib import Path

from django.contrib import admin
from django.urls import include, path
from django.views.generic import TemplateView
from django.views.static import serve as static_serve
from tunisovereign_core.api_proposal_clustering import SimilarProposalsView
from tunisovereign_core.api_proposal_reviews import proposal_similarity_review

from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView
from tunisovereign_core.registration import CitizenRegistrationView 
from tunisovereign_core.api_rest import CitizenProposalViewSet
from tunisovereign_core.api_milestones import validate_milestone
from tunisovereign_core.api_inspections import InspectionViewSet
from tunisovereign_core.api_graphql import graphql_api
from tunisovereign_core.api_voting import proposal_vote
from tunisovereign_core.api_funding_tranches import (
    project_funding,
    release_tranche,
)
from tunisovereign_core.api_cost_estimation import estimate_proposal_cost
from tunisovereign_core.api_reviews import InspectionReviewView
from tunisovereign_core.api_v1_extra import (
    agent_execution_decision_endpoint,
    agent_executions_endpoint,
    anomalies_endpoint,
    commitment_receipt_verify_endpoint,
    commitment_receipts_list_endpoint,
    darja_intent_endpoint,
    external_context_endpoint,
    sse_events_stream,
    telemetry_list_endpoint,
)
from tunisovereign_core.api_residency import residency_verify_endpoint
from tunisovereign_core.auth_api import (
    BaladiyaLoginView,
    current_user,
)


router = DefaultRouter()
router.register(
    "proposals",
    CitizenProposalViewSet,
    basename="proposal",
)
router.register(
    "inspections",
    InspectionViewSet,
    basename="inspection",
)

urlpatterns = [
    path(
        "",
        TemplateView.as_view(template_name="tunisovereign_core/portal.html"),
        name="portal",
    ),
    path("admin/", admin.site.urls),

    path(
        "api/auth/login/",
        BaladiyaLoginView.as_view(),
        name="login",
    ),

    path(
        "api/auth/refresh/",
        TokenRefreshView.as_view(),
        name="token_refresh",
    ),

    path(
        "api/auth/me/",
        current_user,
        name="current_user",
    ),
    path(
        "api/auth/register/",
        CitizenRegistrationView.as_view(),
        name="register",
    ),
    path("api/v1/", include(router.urls)),
]
urlpatterns += [
    path(
        "api/v1/inspections/<int:pk>/review/",
        InspectionReviewView.as_view(),
        name="inspection-review",
    ),
]
urlpatterns += [
    path(
        "api/v1/proposals/<int:pk>/similar/",
        SimilarProposalsView.as_view(),
        name="proposal-similar",
    ),
]
urlpatterns += [
    path(
        "api/v1/proposals/<int:pk>/similar/<int:other_pk>/review/",
        proposal_similarity_review,
        name="proposal-similarity-review",
    ),
]
urlpatterns += [
    path(
        "api/v1/proposals/<int:pk>/estimate-cost/",
        estimate_proposal_cost,
        name="proposal-estimate-cost",
    ),
]
urlpatterns += [
    path(
        "api/v1/proposals/<int:pk>/vote/",
        proposal_vote,
        name="proposal-vote",
    ),
]
urlpatterns += [
    path(
        "api/v1/milestones/<int:pk>/validate/",
        validate_milestone,
        name="milestone-validate",
    ),
]
urlpatterns += [
    path(
        "api/v1/projects/<int:pk>/funding/",
        project_funding,
        name="project-funding",
    ),
    path(
        "api/v1/milestones/<int:pk>/release-tranche/",
        release_tranche,
        name="release-tranche",
    ),
]
urlpatterns += [
    path(
        "api/v1/darja-intent/",
        darja_intent_endpoint,
        name="darja-intent",
    ),
    path(
        "api/v1/telemetry/",
        telemetry_list_endpoint,
        name="telemetry-list",
    ),
    path(
        "api/v1/anomalies/",
        anomalies_endpoint,
        name="anomalies-list",
    ),
    path(
        "api/v1/commitment-receipts/",
        commitment_receipts_list_endpoint,
        name="commitment-receipts-list",
    ),
    path(
        "api/v1/commitment-receipts/<int:pk>/verify/",
        commitment_receipt_verify_endpoint,
        name="commitment-receipt-verify",
    ),
    path(
        "api/v1/agent-executions/",
        agent_executions_endpoint,
        name="agent-executions",
    ),
    path(
        "api/v1/agent-executions/<str:thread_id>/decision/",
        agent_execution_decision_endpoint,
        name="agent-execution-decision",
    ),
    path(
        "api/v1/external-context/",
        external_context_endpoint,
        name="external-context",
    ),
    path(
        "api/v1/stream/events/",
        sse_events_stream,
        name="sse-events-stream",
    ),
    path(
        "api/v1/residency/<int:user_id>/verify/",
        residency_verify_endpoint,
        name="residency-verify",
    ),
]
# Serve the portal's own static assets (no inline JS/CSS under the strict CSP).
# In a larger deployment a reverse proxy or WhiteNoise would serve these files.
_APP_STATIC_DIR = Path(__file__).resolve().parent.parent / "tunisovereign_core" / "static"
urlpatterns += [
    path(
        "static/<path:path>",
        static_serve,
        {"document_root": _APP_STATIC_DIR},
        name="app-static",
    ),
]

urlpatterns += [
    path(
        "graphql/",
        graphql_api,
        name="graphql",
    ),
    path(
        "api/graphql/",
        graphql_api,
        name="graphql-api",
    ),
]