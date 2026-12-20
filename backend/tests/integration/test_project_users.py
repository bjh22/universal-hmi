"""Users live in the project: saved in the project file, replaced when another
project is opened, and a new install gets a starting project with the default
users (no seed step)."""

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.security import create_access_token, hash_password, verify_password
from app.models.project import Project
from app.models.reason_code import ReasonCode
from app.models.user import User, UserRole


@pytest.fixture
def projects_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "projects_dir", str(tmp_path))
    return tmp_path


@pytest.fixture
def services_stubbed(monkeypatch):
    """Project load/create reload the tag engine, alarms and trends; the lifespan
    sets those up in production, so stub them here."""
    from app.main import app
    from app.services.tag_engine import tag_engine

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(tag_engine, "reload", _noop)
    app.state.alarm_service = SimpleNamespace(
        load_alarm_configs=_noop, broadcast_alarms_snapshot=lambda: None,
    )
    app.state.trend_service = SimpleNamespace(reload_trending_tags=_noop)
    yield
    del app.state.alarm_service
    del app.state.trend_service


def _auth(username: str, role: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token({'sub': username, 'role': role})}"}


ADMIN = _auth("admin", "designer")


async def _make_project(client, name="Line 1") -> int:
    resp = await client.post("/api/projects/create-blank", json={"name": name}, headers=ADMIN)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


# ─── Starting project (replaces the seed script) ───


class TestStartingProject:
    async def test_new_install_gets_default_users_and_blank_project(self, db_engine, projects_dir):
        from app.api.projects import ensure_starting_project

        factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
        async with factory() as session:
            await ensure_starting_project(session)
            await session.commit()

        async with factory() as session:
            users = {u.username: u for u in (await session.execute(select(User))).scalars()}
            assert set(users) == {"admin", "engineer", "supervisor", "operator"}
            assert users["admin"].role == UserRole.DESIGNER
            assert verify_password("admin", users["admin"].hashed_password)
            assert verify_password("0000", users["operator"].hashed_password)

            projects = (await session.execute(select(Project))).scalars().all()
            assert len(projects) == 1
            assert projects[0].name == "New Project"
            assert projects[0].is_active

            codes = (await session.execute(select(ReasonCode))).scalars().all()
            assert len(codes) == 8

        saved = json.loads((projects_dir / "new_project.hmi.json").read_text())
        assert {u["username"] for u in saved["users"]} == {"admin", "engineer", "supervisor", "operator"}

    async def test_runs_once(self, db_engine, projects_dir):
        from app.api.projects import ensure_starting_project

        factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
        for _ in range(2):
            async with factory() as session:
                await ensure_starting_project(session)
                await session.commit()
        async with factory() as session:
            assert len((await session.execute(select(Project))).scalars().all()) == 1
            assert len((await session.execute(select(User))).scalars().all()) == 4

    async def test_existing_project_file_not_overwritten(self, db_engine, projects_dir):
        from app.api.projects import ensure_starting_project

        kept = projects_dir / "new_project.hmi.json"
        kept.write_text('{"keep": true}')
        factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
        async with factory() as session:
            await ensure_starting_project(session)
            await session.commit()
        assert json.loads(kept.read_text()) == {"keep": True}
        assert (projects_dir / "new_project_2.hmi.json").exists()

    async def test_install_with_users_and_project_left_alone(self, seeded_db, projects_dir):
        from app.api.projects import ensure_starting_project

        seeded_db.add(Project(name="Existing", is_active=True))
        await seeded_db.commit()
        await ensure_starting_project(seeded_db)
        await seeded_db.commit()
        names = [p.name for p in (await seeded_db.execute(select(Project))).scalars()]
        assert names == ["Existing"]
        assert not list(projects_dir.iterdir())


# ─── Users in the project file ───


class TestUsersInSnapshot:
    async def test_export_includes_users_with_hashes(self, test_client, projects_dir, services_stubbed):
        pid = await _make_project(test_client)
        resp = await test_client.get(f"/api/projects/{pid}/export", headers=ADMIN)
        assert resp.status_code == 200
        users = {u["username"]: u for u in resp.json()["users"]}
        assert set(users) == {"admin", "engineer", "supervisor", "operator"}
        assert users["engineer"]["role"] == "engineer"
        assert users["engineer"]["is_active"] is True
        assert verify_password("engineer", users["engineer"]["hashed_password"])

    async def test_new_project_keeps_current_users(self, test_client, seeded_db, projects_dir, services_stubbed):
        seeded_db.add(User(username="ben", display_name="Ben", hashed_password=hash_password("x"), role=UserRole.DESIGNER))
        await seeded_db.commit()
        for endpoint in ("create-blank", "create-demo"):
            resp = await test_client.post(f"/api/projects/{endpoint}", json={"name": endpoint}, headers=ADMIN)
            assert resp.status_code == 201, resp.text
            export = await test_client.get(f"/api/projects/{resp.json()['id']}/export", headers=ADMIN)
            assert "ben" in {u["username"] for u in export.json()["users"]}

    async def test_user_changes_show_as_unsaved(self, test_client, projects_dir, services_stubbed):
        await _make_project(test_client)
        resp = await test_client.get("/api/projects/active/dirty", headers=ADMIN)
        assert resp.json()["dirty"] is False

        resp = await test_client.post(
            "/api/users/",
            json={"username": "tech", "display_name": "Tech", "password": "pw", "role": "operator"},
            headers=ADMIN,
        )
        assert resp.status_code == 201
        users_list = (await test_client.get("/api/users/", headers=ADMIN)).json()
        op_id = next(u["id"] for u in users_list if u["username"] == "operator")
        await test_client.put(f"/api/users/{op_id}", json={"password": "9999"}, headers=ADMIN)

        dirty = (await test_client.get("/api/projects/active/dirty", headers=ADMIN)).json()
        assert dirty["dirty"] is True
        section = next(c for c in dirty["changes"] if c["section"] == "Users")
        assert section["added"] == ["tech"]
        modified = {m["name"]: m["fields"] for m in section["modified"]}
        assert modified["operator"] == ["password changed"]


# ─── Opening a project replaces the users ───


def _file_with_users(name: str, users: list[dict] | None) -> dict:
    data = {"format_version": "1.0", "project": {"name": name, "version": "1.0.0"}}
    if users is not None:
        data["users"] = users
    return data


class TestOpeningProject:
    async def test_open_file_replaces_users(self, test_client, projects_dir, services_stubbed):
        await _make_project(test_client)
        file_users = [
            {"username": "admin", "display_name": "Admin", "role": "engineer", "is_active": True,
             "hashed_password": hash_password("newpw")},
            {"username": "night", "display_name": "Night shift", "role": "operator", "is_active": True,
             "hashed_password": hash_password("1111")},
        ]
        (projects_dir / "other.hmi.json").write_text(json.dumps(_file_with_users("Other", file_users)))
        resp = await test_client.post("/api/projects/open-file", json={"filename": "other.hmi.json"}, headers=ADMIN)
        assert resp.status_code == 200, resp.text

        users = (await test_client.get("/api/auth/me", headers=ADMIN)).json()
        # Still signed in as admin, now with this project's role
        assert users["username"] == "admin"
        assert users["role"] == "engineer"

        # The operator from the old project is gone, so their session ends
        me = await test_client.get("/api/auth/me", headers=_auth("operator", "operator"))
        assert me.status_code == 401

        login = await test_client.post("/api/auth/login", json={"username": "admin", "password": "newpw"})
        assert login.status_code == 200
        login_old = await test_client.post("/api/auth/login", json={"username": "admin", "password": "admin"})
        assert login_old.status_code == 401

    async def test_load_saved_project_restores_its_users(self, test_client, projects_dir, services_stubbed):
        pid = await _make_project(test_client, "Line 1")
        await test_client.post(
            "/api/users/",
            json={"username": "tech", "display_name": "Tech", "password": "pw", "role": "operator"},
            headers=ADMIN,
        )
        assert (await test_client.post(f"/api/projects/{pid}/save", headers=ADMIN)).status_code == 200

        # Switch away to a project without "tech"
        (projects_dir / "bare.hmi.json").write_text(json.dumps(_file_with_users("Bare", [
            {"username": "admin", "display_name": "Admin", "role": "designer", "hashed_password": hash_password("a")},
        ])))
        await test_client.post("/api/projects/open-file", json={"filename": "bare.hmi.json"}, headers=ADMIN)
        names = {u["username"] for u in (await test_client.get("/api/users/", headers=ADMIN)).json()}
        assert names == {"admin"}

        resp = await test_client.post(f"/api/projects/{pid}/load", headers=ADMIN)
        assert resp.status_code == 200, resp.text
        names = {u["username"] for u in (await test_client.get("/api/users/", headers=ADMIN)).json()}
        assert names == {"admin", "engineer", "supervisor", "operator", "tech"}

    async def test_file_without_users_keeps_current_users(self, test_client, projects_dir, services_stubbed):
        await _make_project(test_client)
        (projects_dir / "old.hmi.json").write_text(json.dumps(_file_with_users("Old", None)))
        resp = await test_client.post("/api/projects/open-file", json={"filename": "old.hmi.json"}, headers=ADMIN)
        assert resp.status_code == 200
        names = {u["username"] for u in (await test_client.get("/api/users/", headers=ADMIN)).json()}
        assert names == {"admin", "engineer", "supervisor", "operator"}
        # The users count as unsaved until the project is saved
        dirty = (await test_client.get("/api/projects/active/dirty", headers=ADMIN)).json()
        assert any(c["section"] == "Users" for c in dirty["changes"])

    async def test_bad_user_entries_ignored(self, test_client, projects_dir, services_stubbed):
        await _make_project(test_client)
        (projects_dir / "bad.hmi.json").write_text(json.dumps(_file_with_users("Bad", [
            {"username": "x", "role": "superuser", "hashed_password": "h"},
            {"username": "", "role": "operator", "hashed_password": "h"},
        ])))
        await test_client.post("/api/projects/open-file", json={"filename": "bad.hmi.json"}, headers=ADMIN)
        # No usable users in the file: current users stay, nobody is locked out
        names = {u["username"] for u in (await test_client.get("/api/users/", headers=ADMIN)).json()}
        assert names == {"admin", "engineer", "supervisor", "operator"}


class TestTokens:
    async def test_login_token_uses_username(self, test_client):
        from app.core.security import decode_access_token

        resp = await test_client.post("/api/auth/login", json={"username": "supervisor", "password": "1234"})
        assert resp.status_code == 200
        assert decode_access_token(resp.json()["access_token"])["sub"] == "supervisor"

    async def test_me(self, test_client):
        resp = await test_client.get("/api/auth/me", headers=_auth("engineer", "engineer"))
        assert resp.status_code == 200
        assert resp.json()["role"] == "engineer"
        assert (await test_client.get("/api/auth/me")).status_code == 401

    async def test_old_numeric_token_rejected(self, test_client):
        resp = await test_client.get("/api/auth/me", headers=_auth("1", "designer"))
        assert resp.status_code == 401
