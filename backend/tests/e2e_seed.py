"""Seed a completed mock Overview step into the isolated E2E database."""

import argparse
import asyncio
import os
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy.engine import make_url

from ahoy.harness.context import captain_frame
from ahoy.harness.runner import OVERVIEW_INSTRUCTION, OVERVIEW_WEDGE, step_mode
from ahoy.harness.schemas import GraphNode, Steer
from ahoy.providers.mock import demo_answer
from ahoy.store import auth as auth_store
from ahoy.store import repo
from ahoy.store.db import make_engine, make_sessionmaker


async def seed_overview(session_id: UUID) -> UUID:
    database_url = os.environ.get("DATABASE_URL")
    if os.environ.get("AHOY_ENV") != "test" or not database_url:
        raise RuntimeError("Overview seed requires AHOY_ENV=test and DATABASE_URL")
    if not (make_url(database_url).database or "").endswith("_e2e"):
        raise RuntimeError("Overview seed requires a *_e2e database")

    engine = make_engine(database_url)
    maker = make_sessionmaker(engine)
    try:
        async with maker() as db:
            session = await repo.get_session(db, session_id)
            if session is None:
                raise ValueError(f"session {session_id} not found")
            nodes = await repo.load_nodes(db, session_id)
            steps = await repo.session_steps(db, session_id)
            for step in steps:
                if step.wedge == OVERVIEW_WEDGE:
                    waypoint = next(
                        (
                            node
                            for node in nodes
                            if node.step_id == step.id and node.kind == "waypoint"
                        ),
                        None,
                    )
                    if waypoint is not None:
                        return waypoint.id

            intake = next((node for node in nodes if node.kind == "intake"), None)
            if intake is None:
                raise ValueError(f"session {session_id} has no Intake node")
            owner = await auth_store.get_user(db, session.owner_id)
            if owner is None:
                raise ValueError(f"session {session_id} owner not found")

            path = await repo.root_path(db, intake.id)
            claims = await repo.claims_on_path(db, session_id, intake.id) if path else []
            frame = captain_frame(OVERVIEW_WEDGE, session.goal, claims)
            frame_ids = [] if frame is None else frame.claim_ids
            step = await repo.create_step(
                db,
                session_id=session_id,
                parent_node_id=intake.id,
                steered_by=owner.id,
                wedge=OVERVIEW_WEDGE,
                instruction=OVERVIEW_INSTRUCTION,
                mode=step_mode(session, owner),
                provider="mock",
                model=owner.settings.model,
            )
            step = await repo.start_step(db, step.id, frame_claim_ids=frame_ids)
            answer = demo_answer(OVERVIEW_WEDGE).answer
            waypoint = GraphNode(
                id=uuid4(),
                session_id=session_id,
                step_id=step.id,
                parent_id=None,
                kind="waypoint",
                waypoint=answer,
                steer=Steer(
                    wedge=OVERVIEW_WEDGE,
                    instruction=OVERVIEW_INSTRUCTION,
                    steered_by=owner.id,
                ),
                mode=step.mode,
                model=step.model,
                created_at=datetime.now(UTC),
            )
            _, stored, _ = await repo.close_step_at_tip(db, step.id, "done", waypoint)
            return stored.id
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=["overview"])
    parser.add_argument("session_id", type=UUID)
    args = parser.parse_args()
    print(asyncio.run(seed_overview(args.session_id)))


if __name__ == "__main__":
    main()
