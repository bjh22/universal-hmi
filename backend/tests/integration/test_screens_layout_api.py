"""Integration tests for the default screen layout mode.

New screens use absolute (fixed pixel) layout unless the caller or the
saved preference asks for the grid.
"""


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


class TestDefaultLayout:
    async def test_preferences_default_to_absolute(self, test_client, seeded_db):
        resp = await test_client.get("/api/preferences/")
        assert resp.status_code == 200
        assert resp.json()["default_screen_layout"] == "absolute"

    async def test_saved_grid_preference_is_kept(self, test_client, seeded_db, admin_token):
        resp = await test_client.put(
            "/api/preferences/", json={"default_screen_layout": "grid"}, headers=_auth(admin_token),
        )
        assert resp.status_code == 200
        assert resp.json()["default_screen_layout"] == "grid"
        assert (await test_client.get("/api/preferences/")).json()["default_screen_layout"] == "grid"

    async def test_new_screen_without_mode_is_absolute(self, test_client, seeded_db, admin_token):
        resp = await test_client.post(
            "/api/screens/", json={"name": "Infeed", "slug": "infeed"}, headers=_auth(admin_token),
        )
        assert resp.status_code == 201
        screen = await test_client.get("/api/screens/by-slug/infeed", headers=_auth(admin_token))
        assert screen.status_code == 200
        assert screen.json()["layout_mode"] == "absolute"

    async def test_grid_screen_can_still_be_created(self, test_client, seeded_db, admin_token):
        resp = await test_client.post(
            "/api/screens/",
            json={"name": "Overview", "slug": "overview", "layout_mode": "grid"},
            headers=_auth(admin_token),
        )
        assert resp.status_code == 201
        screen = await test_client.get("/api/screens/by-slug/overview", headers=_auth(admin_token))
        assert screen.json()["layout_mode"] == "grid"

    async def test_unknown_layout_mode_is_rejected(self, test_client, seeded_db, admin_token):
        resp = await test_client.post(
            "/api/screens/",
            json={"name": "Bad", "slug": "bad", "layout_mode": "flex"},
            headers=_auth(admin_token),
        )
        assert resp.status_code == 422
