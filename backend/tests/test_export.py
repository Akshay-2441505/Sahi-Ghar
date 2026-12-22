import json

import pytest
from sqlalchemy import select

from sahighar.db.models import Project
from sahighar.export import export_site
from tests.test_api_e2e import client  # noqa: F401 -- the same loaded database, behind the real API


def test_export_says_exactly_what_the_api_says(client, session, tmp_path):  # noqa: F811
    (tmp_path / "groups").mkdir()
    (tmp_path / "groups" / "9999.json").write_text("{}")  # a group that no longer exists
    count = export_site(session, tmp_path)
    load = lambda name: json.loads((tmp_path / name).read_text(encoding="utf-8"))
    assert load("coverage.json") == client.get("/coverage").json()
    rows = load("search.json")["projects"]
    assert count == len(rows) == len(session.scalars(select(Project)).all())
    for row in rows:
        api = client.get(f"/projects/{row['id']}").json()
        project = api.pop("project")
        assert load(f"groups/{row['group']}.json") == api
        assert load(f"projects/{row['id'] // 100}.json")[str(row["id"])] == row
        assert all(project[k] == row[k] for k in row if k != "group")
    assert not (tmp_path / "groups" / "9999.json").exists()


def test_export_refuses_an_empty_database(session, tmp_path):
    with pytest.raises(ValueError):
        export_site(session, tmp_path)
    assert not list(tmp_path.iterdir())
