"""
Defaults a project starts with: the four default users and the default
downtime reason codes.

Users and reason codes are part of each project (they are saved in the
.hmi.json file). The defaults are only used when there is nothing to copy:
the very first project on a new install gets the default users, and any
project with no reason codes gets the default list.
"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.reason_code import ReasonCode
from app.models.user import User, UserRole

# (username, display name, password, role). Change these passwords after the
# first sign-in on a real machine.
DEFAULT_USERS: list[tuple[str, str, str, UserRole]] = [
    ("admin", "Administrator", "admin", UserRole.DESIGNER),
    ("engineer", "Engineer", "engineer", UserRole.ENGINEER),
    ("supervisor", "Supervisor", "1234", UserRole.SUPERVISOR),
    ("operator", "Operator", "0000", UserRole.OPERATOR),
]

DEFAULT_REASON_CODES = [
    {"code": "MECHANICAL", "description": "Mechanical failure or breakdown", "category": "Equipment", "sort_order": 0},
    {"code": "ELECTRICAL", "description": "Electrical fault or power issue", "category": "Equipment", "sort_order": 1},
    {"code": "MATERIAL", "description": "Raw material issue (jam, empty, defective)", "category": "Material", "sort_order": 2},
    {"code": "CHANGEOVER", "description": "Product or format changeover", "category": "Planned", "sort_order": 3},
    {"code": "OPERATOR", "description": "Operator-related stoppage", "category": "Operator", "sort_order": 4},
    {"code": "PLANNED_MAINTENANCE", "description": "Scheduled preventive maintenance", "category": "Planned", "sort_order": 5},
    {"code": "QUALITY_HOLD", "description": "Quality inspection or hold", "category": "Quality", "sort_order": 6},
    {"code": "OTHER", "description": "Other or unclassified reason", "category": "Other", "sort_order": 7},
]


async def add_default_users_if_none(session: AsyncSession) -> bool:
    """Add the four default users when the users table is empty.

    Returns True if users were added. Does NOT commit.
    """
    count = await session.scalar(select(func.count()).select_from(User))
    if count:
        return False
    for username, display_name, password, role in DEFAULT_USERS:
        session.add(User(
            username=username,
            display_name=display_name,
            hashed_password=hash_password(password),
            role=role,
        ))
    await session.flush()
    return True


async def add_default_reason_codes_if_none(session: AsyncSession) -> bool:
    """Add the default reason codes when there are none.

    Returns True if codes were added. Does NOT commit.
    """
    existing = await session.execute(select(ReasonCode).limit(1))
    if existing.scalar_one_or_none() is not None:
        return False
    for rc_data in DEFAULT_REASON_CODES:
        session.add(ReasonCode(**rc_data))
    await session.flush()
    return True
