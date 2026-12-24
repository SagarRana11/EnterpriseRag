"""Graph switch routes (FR-GRF-01), Super Admin only. Tenant comes from the JWT."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.modules.access.service import AccessService, get_access
from app.modules.auth.schemas import CurrentUser
from app.modules.auth.service import require_user
from app.modules.graphrag.schemas import DepartmentGraph, GraphSwitch
from app.modules.graphrag.service import GraphAdmin, UnknownDepartmentError


def require_super_admin(user: Annotated[CurrentUser, Depends(require_user)]) -> CurrentUser:
    if not AccessService.is_super_admin(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden")
    return user


def get_graph_admin(request: Request) -> GraphAdmin:
    admin: GraphAdmin = request.app.state.graph_admin  # set by main.py
    return admin


router = APIRouter(prefix="/admin/graph", tags=["graph"])

SuperAdmin = Annotated[CurrentUser, Depends(require_super_admin)]
Graph = Annotated[GraphAdmin, Depends(get_graph_admin)]
Access = Annotated[AccessService, Depends(get_access)]


@router.get("/departments")
async def list_graph_departments(
    user: SuperAdmin, graph: Graph, access: Access
) -> list[DepartmentGraph]:
    return await graph.list(user.tenant_id, await access.list_departments(user))


@router.put("/departments/{department_id}")
async def switch_graph(
    department_id: uuid.UUID, body: GraphSwitch, user: SuperAdmin, graph: Graph, access: Access
) -> DepartmentGraph:
    """Returns at once; the work runs in the background. Progress is in the list."""
    try:
        return await graph.switch(
            user.tenant_id, department_id, body.enabled, await access.list_departments(user)
        )
    except UnknownDepartmentError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found") from None
