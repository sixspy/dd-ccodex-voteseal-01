"""议决甲槽 · 乙红测：总览把未冻结快照提案当成可计票齐套的假绿复现。

旁路假绿由独立服务（挂票齐套核验台）承担，禁止在总览端点上打单点补丁。
核验口径：进入投票态的提案必须绑定 status='frozen' 且 frozen_at 非空的快照；
voting 提案挂到 draft/void 快照或缺失冻结时刻，均判不齐套、不得亮绿。
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod  # noqa: E402

DBPATH = ROOT / "data" / "test_voteseal_01_board_mirage.db"
dbmod.DB_PATH = DBPATH

from app import app  # noqa: E402

pytestmark = pytest.mark.议决甲槽

READY_PATH = "/api/governance-readiness/proposals"


@pytest.fixture(scope="module")
def client():
    dbmod.DB_PATH = DBPATH
    if DBPATH.exists():
        DBPATH.unlink()
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _headers(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _force_voting_with_snapshot(snapshot_id: int, proposal_id: int):
    """现场复现手段：绕过正规写口，把正式提案直接置 voting 并绑指定快照。"""
    with dbmod.connect() as conn:
        conn.execute(
            "UPDATE proposals SET status='voting', snapshot_id=?, published_at=?, voting_ends_at=? WHERE id=?",
            (snapshot_id, time.time(), time.time() + 3600, proposal_id),
        )
        conn.commit()


def test_readiness_service_exists(client):
    """独立挂票齐套核验服务必须存在（旁路假绿另挂服务，不靠总览色点补丁）。"""
    h = _headers(client)
    r = client.get(READY_PATH, headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert "items" in body and "all_ready" in body


def test_seed_voting_proposals_on_frozen_snapshot_are_green(client):
    """干净种子底：正式 voting 提案绑的是 frozen 快照，核验台亮真绿而非一刀切。"""
    h = _headers(client)
    with dbmod.connect() as conn:
        treasury = conn.execute(
            "SELECT p.*, s.status sstatus FROM proposals p "
            "JOIN power_snapshots s ON s.id=p.snapshot_id WHERE p.code='PROP-TREASURY'"
        ).fetchone()
        assert treasury["status"] == "voting" and treasury["sstatus"] == "frozen"

    body = client.get(READY_PATH, headers=h).json()
    hit = next(x for x in body["items"] if x["proposal_id"] == treasury["id"])
    assert hit["ready"] is True
    assert hit["snapshot_status"] == "frozen"
    assert hit["frozen_at"] is not None
    assert hit["reasons"] == []
    assert body["all_ready"] is True


def test_seed_snap_d1_draft_cannot_back_a_voting_proposal(client):
    """现场复现：种子草稿快照 SNAP-D1 被挂上投票席，核验台须判假绿。"""
    h = _headers(client)
    with dbmod.connect() as conn:
        snap_d1 = conn.execute("SELECT * FROM power_snapshots WHERE code='SNAP-D1'").fetchone()
        assert snap_d1["status"] == "draft"
        prop_draft = conn.execute("SELECT * FROM proposals WHERE code='PROP-DRAFT'").fetchone()
        assert prop_draft["status"] == "draft"

    _force_voting_with_snapshot(snap_d1["id"], prop_draft["id"])

    body = client.get(READY_PATH, headers=h).json()
    assert body["all_ready"] is False, "挂了草稿快照的投票提案不得齐套亮绿"
    hit = next(x for x in body["items"] if x["proposal_id"] == prop_draft["id"])
    assert hit["ready"] is False
    assert hit["snapshot_id"] == snap_d1["id"]
    assert hit["snapshot_status"] == "draft"
    assert hit["frozen_at"] is None
    assert any("冻结" in reason for reason in hit["reasons"])


def test_new_draft_snapshot_voting_mirage_is_flagged(client):
    """新建草稿快照复现假绿：核验结论须与跨表联查账实一致。"""
    h = _headers(client)
    stamp = int(time.time() * 1000)
    snap = client.post(
        "/api/snapshots",
        headers=h,
        json={
            "code": f"SNAP-MG-{stamp}",
            "council_id": 1,
            "block_label": "block-mirage",
            "note": "总览假绿复现草稿快照",
        },
    ).json()
    assert snap["status"] == "draft"
    prop = client.post(
        "/api/proposals",
        headers=h,
        json={
            "code": f"PROP-MG-{stamp}",
            "council_id": 1,
            "title": "假绿复现提案",
            "body": "投票态却挂草稿快照",
            "calldata_digest": "cd_voteseal_01_red_b",
        },
    ).json()
    _force_voting_with_snapshot(snap["id"], prop["id"])

    body = client.get(READY_PATH, headers=h).json()
    hit = next(x for x in body["items"] if x["proposal_id"] == prop["id"])
    assert hit["ready"] is False
    assert hit["snapshot_status"] == "draft"
    assert any("冻结" in reason for reason in hit["reasons"])

    with dbmod.connect() as conn:
        row = conn.execute(
            "SELECT p.status ps, s.status ss FROM proposals p "
            "JOIN power_snapshots s ON s.id=p.snapshot_id WHERE p.id=?",
            (prop["id"],),
        ).fetchone()
        assert row["ps"] == "voting" and row["ss"] == "draft"


def test_frozen_voting_proposal_is_green_and_cross_table_consistent(client):
    """正规路径（frozen 快照后公示）亮真绿，且与两表联查结果一致。"""
    h = _headers(client)
    stamp = int(time.time() * 1000)
    snap = client.post(
        "/api/snapshots",
        headers=h,
        json={
            "code": f"SNAP-OK-{stamp}",
            "council_id": 1,
            "block_label": "block-ok",
            "note": "齐套核验正向用例",
        },
    ).json()
    fr = client.post(f"/api/snapshots/{snap['id']}/freeze", headers=h)
    assert fr.status_code == 200
    prop = client.post(
        "/api/proposals",
        headers=h,
        json={
            "code": f"PROP-OK-{stamp}",
            "council_id": 1,
            "title": "齐套正向提案",
            "body": "冻结快照后公示",
            "calldata_digest": "cd_voteseal_01_green_b",
        },
    ).json()
    pr = client.post(
        f"/api/proposals/{prop['id']}/publish",
        headers=h,
        json={"snapshot_id": snap["id"], "voting_secs": 3600},
    )
    assert pr.status_code == 200, pr.text

    body = client.get(READY_PATH, headers=h).json()
    hit = next(x for x in body["items"] if x["proposal_id"] == prop["id"])
    assert hit["ready"] is True
    assert hit["snapshot_status"] == "frozen"
    assert hit["frozen_at"] is not None
    assert hit["reasons"] == []

    with dbmod.connect() as conn:
        row = conn.execute(
            "SELECT p.status ps, s.status ss, s.frozen_at fa FROM proposals p "
            "JOIN power_snapshots s ON s.id=p.snapshot_id WHERE p.id=?",
            (prop["id"],),
        ).fetchone()
        assert row["ps"] == "voting" and row["ss"] == "frozen" and row["fa"] is not None


def test_dashboard_does_not_itself_claim_snapshot_readiness(client):
    """总览只保留既有统计色点，齐套判定收敛在独立核验服务（禁止单点补丁救齐三红）。"""
    h = _headers(client)
    dash = client.get("/api/dashboard", headers=h).json()
    assert "snapshot_ready" not in dash and "all_ready" not in dash
