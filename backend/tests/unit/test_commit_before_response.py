"""
Regression test for the stale-view bug (issues #194, #195, #196).

FastAPI runs the cleanup of `yield` dependencies (get_db's commit) after the
response has been sent. CommitBeforeResponseRoute commits first, so by the
time the client sees a 2xx, a fresh read from another connection already
returns the new data.
"""

import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.core.database as database
from app.core.database import get_db
from app.core.routing import CommitBeforeResponseRoute


@pytest.fixture
async def file_engine(tmp_path, monkeypatch):
    # A file database so a second connection really sees only committed data.
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'commit.db'}")
    async with engine.begin() as conn:
        await conn.execute(text("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)"))
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "async_session", factory)
    yield engine
    await engine.dispose()


def _make_app() -> FastAPI:
    router = APIRouter(prefix="/items", route_class=CommitBeforeResponseRoute)

    @router.post("/", status_code=201)
    async def add_item(session: AsyncSession = Depends(get_db)):
        await session.execute(text("INSERT INTO items (name) VALUES ('a')"))
        return {"ok": True}

    @router.post("/fail")
    async def add_then_fail(session: AsyncSession = Depends(get_db)):
        await session.execute(text("INSERT INTO items (name) VALUES ('b')"))
        raise HTTPException(status_code=400, detail="nope")

    app = FastAPI()
    app.include_router(router)
    return app


async def _call(app: FastAPI, path: str, engine) -> tuple[int, int]:
    """POST to `path`; return (status, row count seen when the response starts)."""
    seen: dict[str, int] = {}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test")],
        "client": ("test", 1),
        "server": ("test", 80),
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            seen["status"] = message["status"]
            async with engine.connect() as conn:
                seen["rows"] = (await conn.execute(text("SELECT COUNT(*) FROM items"))).scalar_one()

    await app(scope, receive, send)
    return seen["status"], seen["rows"]


async def test_write_is_committed_before_response_starts(file_engine):
    status, rows = await _call(_make_app(), "/items/", file_engine)
    assert status == 201
    assert rows == 1


async def test_failed_request_is_not_committed(file_engine):
    status, rows = await _call(_make_app(), "/items/fail", file_engine)
    assert status == 400
    assert rows == 0
    async with file_engine.connect() as conn:
        assert (await conn.execute(text("SELECT COUNT(*) FROM items"))).scalar_one() == 0
