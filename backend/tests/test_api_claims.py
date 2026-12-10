"""T56 read APIs, including branch-local claims and tool coverage."""

from uuid import UUID, uuid4

import pytest

import test_api_document as document_api
import test_api_steer as harness
import test_claims_store as claim_store
from ahoy.api import coverage
from ahoy.epistemic.claims import CheckEvent, KeyPointClaim
from ahoy.store import repo

pytestmark = pytest.mark.db
sm = harness.sm
env = harness.env


async def test_claims_are_limited_to_the_selected_path(env: harness.Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    intake = await env.intake(session, owner)
    async with env.sm() as db:
        [first] = (await repo.claims_on_path(db, session.id, intake.id))[:1]
    submitted = await alice.post(
        f"/api/sessions/{session.id}/intake",
        headers=harness.CSRF,
        json={"marks": [{"claim_id": str(first.claim.id), "mark": "known"}]},
    )
    assert submitted.status_code == 201, submitted.text
    await env.runner.drain()
    overview = (await env.nodes(UUID(submitted.json()["step_id"])))[-1]

    async with env.sm() as db:
        waypoint_step = await repo.create_step(
            db,
            session_id=session.id,
            parent_node_id=overview.id,
            steered_by=session.owner_id,
            wedge="deeper",
            instruction="go",
            mode="read_only",
            provider="mock",
            model="mock",
            status="running",
        )
        _, waypoint_a, _ = await repo.close_step_at_tip(
            db, waypoint_step.id, "done", claim_store.final(waypoint_step)
        )
        step_a = await repo.create_step(
            db,
            session_id=session.id,
            parent_node_id=waypoint_a.id,
            steered_by=session.owner_id,
            wedge="quiz_answer",
            instruction="go",
            mode="read_only",
            provider="mock",
            model="mock",
            status="running",
        )
        branch_a, _, _, _ = await repo.insert_grading_node(
            db,
            step_a.id,
            claim_store.final(step_a),
            [KeyPointClaim(waypoint_a.id, 0, "A branch claim.")],
            [CheckEvent(first.claim.id, "check_passed")],
        )
        step_b = await repo.create_step(
            db,
            session_id=session.id,
            parent_node_id=overview.id,
            steered_by=session.owner_id,
            wedge="deeper",
            instruction="go",
            mode="read_only",
            provider="mock",
            model="mock",
            status="running",
        )
        _, branch_b, _ = await repo.close_step_at_tip(
            db, step_b.id, "done", claim_store.final(step_b)
        )

    async def claims(node_id: UUID):
        response = await alice.get(
            f"/api/sessions/{session.id}/claims", params={"node_id": str(node_id)}
        )
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store"
        return {item["id"]: item for item in response.json()}

    rows_a = await claims(branch_a.id)
    rows_b = await claims(branch_b.id)
    assert str(first.claim.id) in rows_a and str(first.claim.id) in rows_b
    assert rows_a[str(first.claim.id)]["status"] == "passed_once"
    assert rows_b[str(first.claim.id)]["status"] == "declared_known"
    key_point = next(item for item in rows_a.values() if item["origin"] == "key_point")
    assert key_point["text"] == "A branch claim."
    assert key_point["id"] not in rows_b
    assert len(rows_a[str(first.claim.id)]["event_ids"]) == 2
    assert len(rows_b[str(first.claim.id)]["event_ids"]) == 1
    assert rows_a[str(first.claim.id)]["event_ids"] != rows_b[str(first.claim.id)]["event_ids"]


async def test_claims_reject_unknown_and_cross_session_nodes(env: harness.Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    other = await env.session(owner)
    await env.overview(session, owner)
    other_root = await env.overview(other, owner)
    for node_id in (uuid4(), other_root.id):
        response = await alice.get(
            f"/api/sessions/{session.id}/claims", params={"node_id": str(node_id)}
        )
        assert response.status_code == 404
        assert response.json()["detail"] == {"reason": "node_not_found"}


async def test_coverage_rejects_unknown_and_cross_session_nodes(env: harness.Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    other = await env.session(owner)
    await env.overview(session, owner)
    other_root = await env.overview(other, owner)
    for node_id in (uuid4(), other_root.id):
        response = await alice.get(
            f"/api/sessions/{session.id}/coverage", params={"node_id": str(node_id)}
        )
        assert response.status_code == 404
        assert response.json()["detail"] == {"reason": "node_not_found"}


async def test_coverage_tracks_successful_file_reads_on_the_path(env: harness.Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    parent = await env.overview(session, owner)
    cache = env.app.state.repo_cache

    async def fetch(_destination):
        return None

    async with cache.lease(harness.DEMO, harness.SHA, fetch) as snapshot:
        (snapshot / "error").write_text("this file was read successfully\n")
    env.providers.add(
        "Read README",
        harness.ToolTurn(action="tool", tool="read_file", args={"path": "README.md"}, why="read"),
        harness.ToolTurn(action="tool", tool="read_file", args={"path": "error"}, why="read"),
        harness.ToolTurn(action="tool", tool="read_file", args={"path": "missing.txt"}, why="read"),
        harness.answer("Read README"),
    )
    stepped = await harness.steer(alice, session.id, parent.id, "Read README")
    assert stepped.status_code == 201, stepped.text
    await env.runner.drain()
    nodes = await env.nodes(UUID(stepped.json()["step_id"]))
    response = await alice.get(
        f"/api/sessions/{session.id}/coverage", params={"node_id": str(nodes[-1].id)}
    )
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    result = response.json()
    read_items = {item["id"]: item for item in result["read"]}
    assert set(read_items) == {"README.md", "error"}
    assert read_items["README.md"]["node_id"] == str(nodes[0].id)
    assert read_items["error"]["node_id"] == str(nodes[1].id)
    assert {item["id"] for item in result["unread"]} == {"src/app.py"}

    env.providers.add("Sibling", harness.answer("Sibling"))
    sibling = await harness.steer(alice, session.id, parent.id, "Sibling")
    assert sibling.status_code == 201, sibling.text
    await env.runner.drain()
    sibling_nodes = await env.nodes(UUID(sibling.json()["step_id"]))
    sibling_coverage = await alice.get(
        f"/api/sessions/{session.id}/coverage",
        params={"node_id": str(sibling_nodes[-1].id)},
    )
    assert sibling_coverage.status_code == 200, sibling_coverage.text
    sibling_result = sibling_coverage.json()
    assert sibling_result["read"] == []
    assert {item["id"] for item in sibling_result["unread"]} >= {"README.md", "error"}


async def test_document_coverage_tracks_read_sections(env: harness.Env) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    async with env.sm() as db:
        session = await document_api.seed_document(db, env.app, owner)
        [root] = await repo.load_nodes(db, session.id)
        env.providers.add(
            "Read section",
            harness.ToolTurn(
                action="tool",
                tool="read_section",
                args={"section_id": "s1", "start_par": 1},
                why="read",
            ),
            harness.answer("Read section"),
        )
        step = await env.runner.admit(
            db,
            session,
            owner,
            parent_node_id=root.id,
            wedge="deeper",
            instruction="Read section",
        )
    await env.runner.drain()
    nodes = await env.nodes(step.id)
    response = await alice.get(
        f"/api/sessions/{session.id}/coverage", params={"node_id": str(nodes[-1].id)}
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["truncated"] is False
    assert [item["id"] for item in result["read"]] == ["s1"]
    assert result["read"][0]["node_id"] == str(nodes[0].id)
    assert result["unread"] == []

    env.providers.add("Sibling section", harness.answer("Sibling"))
    async with env.sm() as db:
        sibling_step = await env.runner.admit(
            db,
            session,
            owner,
            parent_node_id=root.id,
            wedge="deeper",
            instruction="Sibling section",
        )
    await env.runner.drain()
    sibling_nodes = await env.nodes(sibling_step.id)
    sibling_coverage = await alice.get(
        f"/api/sessions/{session.id}/coverage",
        params={"node_id": str(sibling_nodes[-1].id)},
    )
    assert sibling_coverage.status_code == 200, sibling_coverage.text
    assert sibling_coverage.json()["read"] == []
    assert [item["id"] for item in sibling_coverage.json()["unread"]] == ["s1"]


async def test_coverage_caps_snapshot_listing_and_reports_overflow(
    env: harness.Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    alice = await env.client("alice")
    owner = await env.user(alice)
    session = await env.session(owner)
    cache = env.app.state.repo_cache

    async def fetch(_destination):
        return None

    async with cache.lease(harness.DEMO, harness.SHA, fetch) as snapshot:
        (snapshot / "extra.txt").write_text("extra\n")
        (snapshot / "another.txt").write_text("another\n")
    async with env.sm() as db:
        [root] = await repo.load_nodes(db, session.id)

    monkeypatch.setattr(coverage, "MAX_ENTRIES", 2)
    limited = await alice.get(
        f"/api/sessions/{session.id}/coverage", params={"node_id": str(root.id)}
    )
    assert limited.status_code == 200, limited.text
    limited_result = limited.json()
    assert limited_result["truncated"] is True
    assert limited_result["read"] == []
    assert {item["id"] for item in limited_result["unread"]} == {"another.txt", "README.md"}
    assert all(item["id"] != "src" for item in limited_result["read"] + limited_result["unread"])

    monkeypatch.setattr(coverage, "MAX_ENTRIES", 100)
    complete = await alice.get(
        f"/api/sessions/{session.id}/coverage", params={"node_id": str(root.id)}
    )
    assert complete.status_code == 200, complete.text
    complete_result = complete.json()
    assert complete_result["truncated"] is False
    assert len(complete_result["read"]) + len(complete_result["unread"]) == 4
