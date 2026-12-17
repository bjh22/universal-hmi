from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_role
from app.core.database import get_db
from app.core.routing import CommitBeforeResponseRoute
from app.models.audit import AuditAction, AuditLog
from app.models.user import User, UserRole
from app.utils import iso_z

router = APIRouter(prefix="/api/audit", tags=["audit"], route_class=CommitBeforeResponseRoute)


@router.get("/")
async def get_audit_log(
    limit: int = 100,
    offset: int = 0,
    action: AuditAction | None = None,
    user: str | None = None,
    session: AsyncSession = Depends(get_db),
    _current_user: User = Depends(require_role(UserRole.ENGINEER, UserRole.DESIGNER)),
):
    query = select(AuditLog).order_by(AuditLog.timestamp.desc())
    if action:
        query = query.where(AuditLog.action == action)
    if user:
        query = query.where(AuditLog.user == user)
    query = query.offset(offset).limit(limit)
    result = await session.execute(query)
    rows = result.scalars().all()
    return [
        {
            "id": r.id,
            "timestamp": iso_z(r.timestamp),
            "user": r.user,
            "action": r.action.value if r.action else None,
            "details": r.details,
            "source_ip": r.source_ip,
        }
        for r in rows
    ]
