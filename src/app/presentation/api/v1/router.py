from fastapi import APIRouter

from src.app.presentation.api.install.router import router as install_router
from src.app.presentation.api.pull.router import router as pull_router
from src.app.presentation.api.v1.routers.ai import router as ai_router
from src.app.presentation.api.v1.routers.alerts import router as alerts_router
from src.app.presentation.api.v1.routers.api_tokens import router as api_tokens_router
from src.app.presentation.api.v1.routers.assistant import router as assistant_router
from src.app.presentation.api.v1.routers.auth import router as auth_router
from src.app.presentation.api.v1.routers.catalog import router as catalog_router
from src.app.presentation.api.v1.routers.change_requests import router as change_requests_router
from src.app.presentation.api.v1.routers.fleet import router as fleet_router
from src.app.presentation.api.v1.routers.generation import router as generation_router
from src.app.presentation.api.v1.routers.health import ready_router
from src.app.presentation.api.v1.routers.health import router as health_router
from src.app.presentation.api.v1.routers.inspections import router as inspections_router
from src.app.presentation.api.v1.routers.inventory import router as inventory_router
from src.app.presentation.api.v1.routers.jobs import router as jobs_router
from src.app.presentation.api.v1.routers.live import router as live_router
from src.app.presentation.api.v1.routers.machine_changes import router as machine_changes_router
from src.app.presentation.api.v1.routers.machine_health import router as machine_health_router
from src.app.presentation.api.v1.routers.machines import router as machines_router
from src.app.presentation.api.v1.routers.metrics import router as metrics_router
from src.app.presentation.api.v1.routers.mfa import router as mfa_router
from src.app.presentation.api.v1.routers.modules import router as modules_router
from src.app.presentation.api.v1.routers.operators import router as operators_router
from src.app.presentation.api.v1.routers.organizations import (
    invitations_router as organization_invitations_router,
)
from src.app.presentation.api.v1.routers.organizations import router as organizations_router
from src.app.presentation.api.v1.routers.overview import router as overview_router
from src.app.presentation.api.v1.routers.playbooks import router as playbooks_router
from src.app.presentation.api.v1.routers.policies import router as policies_router
from src.app.presentation.api.v1.routers.recommendations import router as recommendations_router
from src.app.presentation.api.v1.routers.short_ids import router as short_ids_router
from src.app.presentation.api.v1.routers.signing import router as signing_router
from src.app.presentation.api.v1.routers.tags import router as tags_router
from src.app.presentation.api.v1.routers.topology import router as topology_router
from src.app.presentation.api.v1.routers.users import router as users_router
from src.app.presentation.api.v1.routers.versions import router as versions_router
from src.app.presentation.api.v1.routers.workspaces import invitations_router
from src.app.presentation.api.v1.routers.workspaces import router as workspaces_router

router = APIRouter()
# Health stays at the root so probes do not depend on an API version.
router.include_router(health_router)
router.include_router(ready_router)
# So does /pull: the URL is embedded in other people's deploy scripts forever, and /api/v1 in
# it would be a promise we do not intend to keep.
router.include_router(pull_router)
# The installer's address goes into a one-line command people paste; it stays short.
router.include_router(install_router)

v1_router = APIRouter(prefix="/api/v1")
v1_router.include_router(auth_router)
v1_router.include_router(mfa_router)
v1_router.include_router(api_tokens_router)
v1_router.include_router(users_router)
v1_router.include_router(generation_router)
v1_router.include_router(playbooks_router)
v1_router.include_router(versions_router)
v1_router.include_router(short_ids_router)
v1_router.include_router(tags_router)
v1_router.include_router(modules_router)
v1_router.include_router(signing_router)
v1_router.include_router(overview_router)
v1_router.include_router(workspaces_router)
v1_router.include_router(invitations_router)
v1_router.include_router(organizations_router)
v1_router.include_router(organization_invitations_router)
v1_router.include_router(machines_router)
v1_router.include_router(fleet_router)
v1_router.include_router(machine_changes_router)
v1_router.include_router(machine_health_router)
v1_router.include_router(metrics_router)
v1_router.include_router(alerts_router)
v1_router.include_router(inventory_router)
v1_router.include_router(recommendations_router)
v1_router.include_router(inspections_router)
v1_router.include_router(topology_router)
v1_router.include_router(jobs_router)
v1_router.include_router(live_router)
v1_router.include_router(operators_router)
v1_router.include_router(change_requests_router)
v1_router.include_router(catalog_router)
v1_router.include_router(policies_router)
v1_router.include_router(ai_router)
v1_router.include_router(assistant_router)
router.include_router(v1_router)
