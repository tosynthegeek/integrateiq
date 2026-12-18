from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from integrateiq.modules.identity import service
from integrateiq.modules.identity.auth import CurrentUser, Session
from integrateiq.modules.identity.models import Organization
from integrateiq.modules.identity.permissions import Permission, permissions_for

router = APIRouter(prefix="/api/v1", tags=["identity"])


class OrganizationInfo(BaseModel):
    id: UUID
    name: str


class MembershipInfo(BaseModel):
    organization: OrganizationInfo
    role: str
    permissions: list[Permission]


class Profile(BaseModel):
    id: UUID
    display_name: str
    memberships: list[MembershipInfo]


class RenameOrganization(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=120)


@router.get("/auth/config")
async def auth_config(request: Request) -> dict[str, str]:
    settings = request.app.state.settings
    config = settings.entra
    if settings.auth_backend == "entra" and config:
        return {
            "backend": "entra",
            "authority": config.issuer,
            "client_id": str(config.client_id),
            "scope": f"api://{config.api_id}/access_as_user",
        }
    return {"backend": settings.auth_backend}


@router.get("/me")
async def profile(user: CurrentUser, session: Session) -> Profile:
    rows = await session.execute(
        service.active_memberships(user.id).order_by(Organization.id)
    )
    return Profile(
        id=user.id,
        display_name=user.display_name,
        memberships=[
            MembershipInfo(
                organization=OrganizationInfo(id=org.id, name=org.name),
                role=role,
                permissions=sorted(permissions_for(role)),
            )
            for org, role in rows
        ],
    )


@router.patch("/organizations/{organization_id}")
async def rename(
    organization_id: UUID,
    update: RenameOrganization,
    user: CurrentUser,
    session: Session,
    request: Request,
) -> OrganizationInfo:
    try:
        organization = await service.rename_organization(
            session, user.id, organization_id, update.name, request.state.correlation_id
        )
    except service.OrganizationUnavailable:
        raise HTTPException(status_code=404, detail="Organization not found") from None
    except service.PermissionDenied:
        raise HTTPException(status_code=403, detail="Permission denied") from None
    await session.commit()
    return OrganizationInfo(id=organization.id, name=organization.name)
