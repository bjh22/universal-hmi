import json

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, require_role
from app.core.database import get_db
from app.core.routing import CommitBeforeResponseRoute
from app.models.audit import AuditAction
from app.models.job import Job, JobHistory
from app.models.tag import Tag
from app.models.user import User, UserRole
from app.services.audit_service import log_audit
from app.services.tag_engine import tag_engine
from app.utils import iso_z

router = APIRouter(prefix="/api/jobs", tags=["jobs"], route_class=CommitBeforeResponseRoute)


def _numeric(value) -> float | None:
    """Return the setpoint as a number, or None when it isn't one (bool, text, blank)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _fmt(n: float) -> str:
    return f"{n:g}"


async def find_out_of_range_setpoints(session: AsyncSession, setpoints: dict) -> list[str]:
    """Check each numeric setpoint against its tag's min_value/max_value.

    Returns one message per setpoint that is outside its tag's limits.
    Setpoints whose tag has no limits, or that aren't numbers, are not checked.
    """
    if not setpoints:
        return []
    result = await session.execute(select(Tag).where(Tag.name.in_(list(setpoints.keys()))))
    tags = {t.name: t for t in result.scalars().all()}
    errors = []
    for name, value in setpoints.items():
        tag = tags.get(name)
        if tag is None or (tag.min_value is None and tag.max_value is None):
            continue
        num = _numeric(value)
        if num is None:
            continue
        lo, hi = tag.min_value, tag.max_value
        if (lo is not None and num < lo) or (hi is not None and num > hi):
            if lo is not None and hi is not None:
                limits = f"{_fmt(lo)} to {_fmt(hi)}"
            elif lo is not None:
                limits = f"at least {_fmt(lo)}"
            else:
                limits = f"at most {_fmt(hi)}"
            units = f" {tag.engineering_units}" if tag.engineering_units else ""
            label = tag.display_name or name
            errors.append(f"{label} = {_fmt(num)} is outside its range ({limits}{units})")
    return errors


async def _reject_out_of_range(session: AsyncSession, setpoints: dict, action: str) -> None:
    errors = await find_out_of_range_setpoints(session, setpoints)
    if errors:
        raise HTTPException(
            status_code=400,
            detail=f"{action}: setpoints out of range: " + "; ".join(errors),
        )


class JobCreate(BaseModel):
    name: str
    description: str | None = None
    setpoints: dict = {}
    download_conditions: dict | None = None


class JobOut(BaseModel):
    id: int
    name: str
    description: str | None
    version: int
    setpoints: str
    download_conditions: str | None = None
    created_by: str | None
    created_at: str

    model_config = {"from_attributes": True}


@router.get("/", response_model=list[JobOut])
async def list_jobs(session: AsyncSession = Depends(get_db)):
    result = await session.execute(select(Job).order_by(Job.name))
    jobs = result.scalars().all()
    return [_job_out(j) for j in jobs]


@router.get("/{job_id}")
async def get_job(job_id: int, session: AsyncSession = Depends(get_db)):
    job = await session.get(Job, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return _job_out(job)


@router.post("/", status_code=status.HTTP_201_CREATED)
async def create_job(
    body: JobCreate,
    session: AsyncSession = Depends(get_db),
    current_user: User = Depends(
        require_role(UserRole.SUPERVISOR, UserRole.ENGINEER, UserRole.DESIGNER)
    ),
):
    await _reject_out_of_range(session, body.setpoints, "Job not saved")
    job = Job(
        name=body.name,
        description=body.description,
        setpoints=json.dumps(body.setpoints),
        download_conditions=json.dumps(body.download_conditions) if body.download_conditions else None,
        created_by=current_user.username if current_user else None,
    )
    session.add(job)
    await session.flush()
    await log_audit(
        session, AuditAction.JOB_CREATE, user=current_user.username if current_user else None,
        details=f"Created job '{body.name}'",
    )
    return _job_out(job)


@router.put("/{job_id}")
async def update_job(
    job_id: int,
    body: JobCreate,
    session: AsyncSession = Depends(get_db),
    current_user: User = Depends(
        require_role(UserRole.SUPERVISOR, UserRole.ENGINEER, UserRole.DESIGNER)
    ),
):
    job = await session.get(Job, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    await _reject_out_of_range(session, body.setpoints, "Job not saved")

    # Save history before updating
    history = JobHistory(
        job_id=job.id, job_name=job.name, version=job.version,
        setpoints=job.setpoints,
        changed_by=current_user.username if current_user else None,
    )
    session.add(history)

    job.name = body.name
    job.description = body.description
    job.setpoints = json.dumps(body.setpoints)
    job.download_conditions = json.dumps(body.download_conditions) if body.download_conditions else None
    job.version += 1
    await session.flush()
    await log_audit(
        session, AuditAction.JOB_UPDATE, user=current_user.username if current_user else None,
        details=f"Updated job '{body.name}' to version {job.version}",
    )
    return _job_out(job)


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job(
    job_id: int,
    session: AsyncSession = Depends(get_db),
    current_user: User = Depends(
        require_role(UserRole.ENGINEER, UserRole.DESIGNER)
    ),
):
    job = await session.get(Job, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    await log_audit(
        session, AuditAction.JOB_DELETE, user=current_user.username if current_user else None,
        details=f"Deleted job '{job.name}'",
    )
    await session.delete(job)


@router.post("/{job_id}/download")
async def download_job(
    job_id: int,
    request: Request,
    session: AsyncSession = Depends(get_db),
    current_user: User | None = Depends(get_current_user),
):
    """Download job setpoints to the machine (write tag values)."""
    job = await session.get(Job, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    setpoints = json.loads(job.setpoints)

    # Never send a value outside its tag's limits to the machine. Tag limits can
    # change after a job is saved, and imported jobs skip the save check.
    await _reject_out_of_range(session, setpoints, "Job not downloaded")

    # Check download conditions if any
    if job.download_conditions:
        conditions = json.loads(job.download_conditions)
        guards = conditions.get("guards", [])
        # The machine's values at this moment (one read of just the guard tags)
        current = await tag_engine.read_now([g.get("tag") for g in guards if g.get("tag")])
        for cond in guards:
            tag_name = cond.get("tag")
            expected = cond.get("value")
            tv = current.get(tag_name)
            if tv and tv.quality == "bad":
                raise HTTPException(
                    status_code=400,
                    detail=f"Download condition could not be checked: {tag_name} "
                           f"could not be read from the machine",
                )
            if tv and str(tv.value) != str(expected):
                raise HTTPException(
                    status_code=400,
                    detail=f"Download condition not met: {tag_name} must be {expected} (current: {tv.value})",
                )

    # Write all setpoints. A write only counts once the device confirms it, so
    # a disconnected data source or a refused write shows up here as a failure.
    results = {}
    errors = {}
    for tag_name, value in setpoints.items():
        outcome = await tag_engine.write_value(tag_name, value)
        results[tag_name] = bool(outcome)
        if not outcome:
            errors[tag_name] = outcome.error or "write failed"

    if errors:
        written = [k for k, ok in results.items() if ok]
        failed_text = "; ".join(f"{k} ({why})" for k, why in errors.items())
        if written:
            outcome_text = (
                f"{len(written)} of {len(results)} settings were written; "
                f"these did not reach the machine: {failed_text}"
            )
        else:
            outcome_text = f"No settings were written: {failed_text}"
        # Some values may already be on the machine, so record what happened.
        # Returning (not raising) keeps this audit entry: a raised error rolls
        # back the request's database session.
        await log_audit(
            session, AuditAction.JOB_DOWNLOAD,
            user=current_user.username if current_user else "anonymous",
            details=f"Download of job '{job.name}' v{job.version} incomplete. {outcome_text}",
            source_ip=request.client.host if request.client else None,
        )
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "detail": f"Job not fully downloaded. {outcome_text}",
                "results": results,
                "errors": errors,
            },
        )

    # Set active job system tag
    tag_engine.set_value("$ACTIVE_JOB", job.name)

    setpoint_summary = ", ".join(f"{k}={v}" for k, v in setpoints.items())
    await log_audit(
        session, AuditAction.JOB_DOWNLOAD,
        user=current_user.username if current_user else "anonymous",
        details=f"Downloaded job '{job.name}' v{job.version}: {setpoint_summary}",
        source_ip=request.client.host,
    )
    return {"success": True, "results": results}


@router.post("/upload-from-machine")
async def upload_from_machine(
    body: dict,
    session: AsyncSession = Depends(get_db),
    current_user: User = Depends(
        require_role(UserRole.SUPERVISOR, UserRole.ENGINEER, UserRole.DESIGNER)
    ),
):
    """Capture current tag values as a new job."""
    name = body.get("name", "Uploaded Job")
    tag_names = body.get("tag_names", [])
    # The machine's values at this moment (one read of just these tags)
    current = await tag_engine.read_now(tag_names)
    unread = [tn for tn, tv in current.items() if tv.value is None and tv.quality == "bad"]
    if unread:
        raise HTTPException(
            status_code=400,
            detail=f"Job not captured: could not read {', '.join(unread)} from the machine",
        )
    setpoints = {}
    for tn in tag_names:
        tv = current.get(tn)
        if tv:
            setpoints[tn] = tv.value

    job = Job(
        name=name,
        description="Captured from machine",
        setpoints=json.dumps(setpoints),
        created_by=current_user.username if current_user else None,
    )
    session.add(job)
    await session.flush()
    await log_audit(
        session, AuditAction.JOB_UPLOAD,
        user=current_user.username if current_user else None,
        details=f"Uploaded job '{name}' from machine",
    )
    return _job_out(job)


@router.get("/{job_id}/history")
async def get_job_history(job_id: int, session: AsyncSession = Depends(get_db)):
    result = await session.execute(
        select(JobHistory).where(JobHistory.job_id == job_id).order_by(JobHistory.changed_at.desc())
    )
    return result.scalars().all()


def _job_out(job: Job) -> dict:
    return {
        "id": job.id,
        "name": job.name,
        "description": job.description,
        "version": job.version,
        "setpoints": job.setpoints,
        "download_conditions": job.download_conditions,
        "created_by": job.created_by,
        "created_at": iso_z(job.created_at) if job.created_at else "",
    }
