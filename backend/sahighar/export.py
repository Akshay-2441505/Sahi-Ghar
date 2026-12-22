"""Write everything the website shows as static JSON, so the site never waits for the API or the database to wake up."""
import json
from pathlib import Path

from fastapi.encoders import jsonable_encoder
from sqlalchemy import create_engine, insert, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from sahighar.api.main import coverage
from sahighar.api.payload import trust_payload
from sahighar.db.models import Base, GroupMembership, Project, Promoter


def _in_memory_copy(session: Session) -> Session:
    """One query per table instead of about ten per promoter group: hours versus seconds against a distant database."""
    engine = create_engine("sqlite://", poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with engine.begin() as copy:
        for table in Base.metadata.sorted_tables:
            if rows := [dict(r) for r in session.execute(select(table)).mappings()]:
                copy.execute(insert(table), rows)
    return Session(engine)


def export_site(session: Session, folder: Path) -> int:
    """coverage.json, search.json (every project, in search order), projects/<id // 100>.json (the same rows by id)
    and one groups/<key>.json per promoter group.

    Projects of one group share the same trust payload, so it is stored once; `group` in search.json says which file.
    Returns the number of projects exported.
    """
    session = _in_memory_copy(session)
    # sorted here, not in SQL: databases disagree on text order, and the files should not change with the database
    rows = sorted(session.execute(select(Project, Promoter.name).join(Promoter, Project.promoter_id == Promoter.id)).all(),
                  key=lambda row: (row[0].name, row[0].id))
    if not rows:
        raise ValueError("the database has no projects: refusing to replace the site's data with nothing")
    members: dict[int, list[int]] = {}
    group_of = {}
    for m in session.scalars(select(GroupMembership).where(GroupMembership.link_type == "filing_confirmed")):
        members.setdefault(m.group_id, []).append(m.promoter_id)
        group_of[m.promoter_id] = m.group_id
    key = {pid: min(members[gid]) for pid, gid in group_of.items()}  # group ids are rebuilt on refresh; promoter ids are not

    groups = folder / "groups"
    groups.mkdir(parents=True, exist_ok=True)

    def write(path: Path, data) -> None:
        path.write_text(json.dumps(jsonable_encoder(data), ensure_ascii=False, separators=(",", ":")), encoding="utf-8", newline="\n")

    wanted = {key[p.promoter_id] for p, _ in rows}
    for k in sorted(wanted):
        write(groups / f"{k}.json", trust_payload(session, session.get(Promoter, k)))
    for old in groups.glob("*.json"):
        if int(old.stem) not in wanted:
            old.unlink()
    write(folder / "coverage.json", coverage(session))
    listing = [
        {"id": p.id, "state": p.state, "name": p.name, "rera_reg_no": p.rera_reg_no, "city": p.city,
         "promoter_name": name, "group": key[p.promoter_id]} for p, name in rows]
    write(folder / "search.json", {"projects": listing})
    # The same rows, 100 ids to a file, so opening a project link does not download the whole search list first.
    shards: dict[int, dict] = {}
    for row in sorted(listing, key=lambda row: row["id"]):
        shards.setdefault(row["id"] // 100, {})[row["id"]] = row
    (folder / "projects").mkdir(exist_ok=True)
    for n, shard in shards.items():
        write(folder / "projects" / f"{n}.json", shard)
    return len(rows)
