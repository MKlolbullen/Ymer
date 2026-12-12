"""HTTP API. All routes live under ``/api``; add feature blueprints here."""

import contextlib

from flask import Blueprint, current_app, request

from ymer import ratelimit
from ymer.api.ai import ai_bp, ai_status_bp
from ymer.api.ai_models import bp as ai_models_bp
from ymer.api.ai_models import providers_bp
from ymer.api.ai_settings import bp as ai_settings_bp
from ymer.api.auth import auth_bp
from ymer.api.billing import public_bp as billing_public_bp
from ymer.api.billing import team_bp as billing_team_bp
from ymer.api.billing import workspace_bp as billing_workspace_bp
from ymer.api.connectors import bp as connectors_bp
from ymer.api.dashboard import dashboard_bp
from ymer.api.databases import databases_bp
from ymer.api.documents import documents_bp
from ymer.api.factory import factory_bp
from ymer.api.factory_changes import budget_bp, changes_bp
from ymer.api.factory_ci import ci_bp
from ymer.api.factory_deliver import deliver_bp, preview_bp
from ymer.api.factory_deploy import deploy_bp
from ymer.api.factory_import import import_bp
from ymer.api.files import files_bp
from ymer.api.health import health_bp
from ymer.api.lineage import lineage_bp
from ymer.api.live_preview import host_bp as preview_host_bp
from ymer.api.mcp import gateway_bp as mcp_gateway_bp
from ymer.api.mcp import requests_bp as mcp_requests_bp
from ymer.api.mcp import tokens_bp as mcp_tokens_bp
from ymer.api.pages import pages_bp
from ymer.api.polish import polish_bp
from ymer.api.portal import customer_bp, portal_admin_bp, public_bp
from ymer.api.proposals import proposals_bp
from ymer.api.search import search_bp
from ymer.api.templates import templates_bp
from ymer.api.workspaces import workspaces_bp
from ymer.app import settings_for
from ymer.auth.cookies import ACCESS_COOKIE
from ymer.auth.tokens import TokenError, decode_token
from ymer.database_events import publish_change, workspace_change

api_bp = Blueprint("api", __name__, url_prefix="/api")


@api_bp.before_request
def _api_rate_limit() -> None:
    """A ceiling on all API traffic per user (or per address when signed out)."""
    if request.path.startswith("/api/health") or request.method == "OPTIONS":
        return
    settings = settings_for(current_app)
    if not settings.rate_limit_enabled or settings.rate_limit_api <= 0:
        return
    who = f"ip:{ratelimit.client_ip()}"
    token = request.cookies.get(ACCESS_COOKIE)
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        token = header[7:].strip()
    if token:
        # Signature and expiry only; the view still checks the user properly.
        with contextlib.suppress(TokenError):
            who = f"user:{decode_token(token, 'access')[0]}"
    ratelimit.hit(
        "api", who, settings.rate_limit_api, 60, "Too many requests. Slow down and try again."
    )


@api_bp.after_request
def _notify_database_change(response):
    # All selected handlers commit before returning a successful mutation response.
    if 200 <= response.status_code < 300:
        workspace_id = workspace_change(request.endpoint, request.method, request.view_args)
        if workspace_id is not None:
            publish_change(workspace_id)
    return response


api_bp.register_blueprint(health_bp)
api_bp.register_blueprint(auth_bp)
api_bp.register_blueprint(workspaces_bp)
api_bp.register_blueprint(pages_bp)
api_bp.register_blueprint(polish_bp)
api_bp.register_blueprint(proposals_bp)
api_bp.register_blueprint(lineage_bp)
api_bp.register_blueprint(documents_bp)
api_bp.register_blueprint(files_bp)
api_bp.register_blueprint(databases_bp)
api_bp.register_blueprint(dashboard_bp)
api_bp.register_blueprint(search_bp)
api_bp.register_blueprint(ai_status_bp)
api_bp.register_blueprint(ai_settings_bp)
api_bp.register_blueprint(ai_models_bp)
api_bp.register_blueprint(connectors_bp)
api_bp.register_blueprint(providers_bp)
api_bp.register_blueprint(ai_bp)
api_bp.register_blueprint(templates_bp)
api_bp.register_blueprint(factory_bp)
api_bp.register_blueprint(deliver_bp)
api_bp.register_blueprint(preview_bp)
api_bp.register_blueprint(import_bp)
api_bp.register_blueprint(deploy_bp)
api_bp.register_blueprint(preview_host_bp)
api_bp.register_blueprint(changes_bp)
api_bp.register_blueprint(budget_bp)
api_bp.register_blueprint(mcp_gateway_bp)
api_bp.register_blueprint(mcp_tokens_bp)
api_bp.register_blueprint(mcp_requests_bp)
api_bp.register_blueprint(ci_bp)
api_bp.register_blueprint(portal_admin_bp)
api_bp.register_blueprint(customer_bp)
api_bp.register_blueprint(public_bp)
api_bp.register_blueprint(billing_workspace_bp)
api_bp.register_blueprint(billing_team_bp)
api_bp.register_blueprint(billing_public_bp)

__all__ = ["api_bp"]
