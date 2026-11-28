"""议决甲槽 · 甲红测：草稿快照直接 publish 提案的现场复现。

主链路 voteseal-01「投票权快照须冻结后方可挂投票」。
口径：甲路径——草稿快照挂投票整笔拒写，正式提案零增并回滚。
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

DBPATH = ROOT / "data" / "test_voteseal_01_snap_pub.db"
dbmod.DB_PATH = DBPATH
if DBPATH.exists():
    DBPATH.unlink()

from app import app  # noqa: E402

pytestmark = pytest.mark.议决甲槽


@pytest.fixture(scope="module")
def client():
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _headers(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _draft_snapshot(client, headers):
    r = client.post(
        "/api/snapshots",
        headers=headers,
        json={
            "code": f"SNAP-D1-R-{int(time.time()*1000)}",
            "council_id": 1,
            "block_label": "block-draft-repro",
            "note": "草稿快照现场复现 SNAP-D1",
        },
    )
    assert r.status_code == 200, r.text
    snap = r.json()
    assert snap["status"] == "draft"
    return snap


def _draft_proposal(client, headers):
    r = client.post(
        "/api/proposals",
        headers=headers,
        json={
            "code": f"PROP-D1-R-{int(time.time()*1000)}",
            "council_id": 1,
            "title": "草稿挂票复现提案",
            "body": "复现草稿快照被直接挂上投票席",
            "calldata_digest": "cd_voteseal_01_red_a",
        },
    )
    assert r.status_code == 200, r.text
    prop = r.json()
    assert prop["status"] == "draft"
    return prop


def test_draft_snapshot_publish_is_rejected(client):
    """草稿快照挂投票：整笔拒写，HTTP 409。"""
    h = _headers(client)
    snap = _draft_snapshot(client, h)
    prop = _draft_proposal(client, h)

    r = client.post(
        f"/api/proposals/{prop['id']}/publish",
        headers=h,
        json={"snapshot_id": snap["id"], "voting_secs": 3600},
    )
    assert r.status_code == 409, r.text
    assert "快照" in r.json()["detail"] and "冻结" in r.json()["detail"]


def test_formal_proposal_zero_change_after_rejection(client):
    """拒写后正式提案零增零改：仍为 draft，未绑快照、未挂投票时刻。"""
    h = _headers(client)
    snap = _draft_snapshot(client, h)
    prop = _draft_proposal(client, h)
    before = client.get(f"/api/proposals/{prop['id']}", headers=h).json()

    r = client.post(
        f"/api/proposals/{prop['id']}/publish",
        headers=h,
        json={"snapshot_id": snap["id"], "voting_secs": 3600},
    )
    assert r.status_code == 409, r.text

    after = client.get(f"/api/proposals/{prop['id']}", headers=h).json()
    assert after["status"] == "draft", "草稿挂票不得把正式提案改成 voting"
    assert after["snapshot_id"] is None, "拒写后正式提案不得绑定草稿快照"
    assert after["published_at"] is None, "拒写不得落公示时刻"
    assert after["voting_ends_at"] is None, "拒写不得落投票截止时刻"
    for col in ("yes_power", "no_power", "abstain_power"):
        assert after[col] == before[col]


def test_no_new_formal_rows_and_rejection_audited(client):
    """回滚口径：正式提案数量零增；拒写原因与锁键名可审计回看。"""
    h = _headers(client)
    snap = _draft_snapshot(client, h)
    prop = _draft_proposal(client, h)

    with dbmod.connect() as conn:
        prop_count_before = conn.execute("SELECT COUNT(*) c FROM proposals").fetchone()["c"]
        ballot_count_before = conn.execute("SELECT COUNT(*) c FROM ballots").fetchone()["c"]

    r = client.post(
        f"/api/proposals/{prop['id']}/publish",
        headers=h,
        json={"snapshot_id": snap["id"], "voting_secs": 3600},
    )
    assert r.status_code == 409, r.text

    with dbmod.connect() as conn:
        prop_count_after = conn.execute("SELECT COUNT(*) c FROM proposals").fetchone()["c"]
        ballot_count_after = conn.execute("SELECT COUNT(*) c FROM ballots").fetchone()["c"]
        assert prop_count_after == prop_count_before, "正式提案零增"
        assert ballot_count_after == ballot_count_before, "拒写不得产生票面"
        audit_rows = conn.execute(
            "SELECT * FROM audit_logs WHERE action='proposal.publish.rejected' ORDER BY id DESC"
        ).fetchall()
        assert audit_rows, "拒写须留审计痕"
        latest = audit_rows[0]
        assert prop["code"] in latest["target"] or str(prop["id"]) in latest["detail"]
        assert "快照挂票互斥" in latest["detail"], "交班单须写清锁键名"
        assert "冻结" in latest["detail"], "交班单须写清拒写原因"
        # 落败会话不得留下正式成功审计
        assert not conn.execute(
            "SELECT 1 FROM audit_logs WHERE action='proposal.publish' AND target=?",
            (prop["code"],),
        ).fetchone()


def test_frozen_snapshot_still_publishes_after_rejection(client):
    """同一条写路径：快照冻结后同提案可原子升正为 voting（甲路径不误伤正规流程）。"""
    h = _headers(client)
    snap = _draft_snapshot(client, h)
    prop = _draft_proposal(client, h)

    r1 = client.post(
        f"/api/proposals/{prop['id']}/publish",
        headers=h,
        json={"snapshot_id": snap["id"], "voting_secs": 3600},
    )
    assert r1.status_code == 409

    rf = client.post(f"/api/snapshots/{snap['id']}/freeze", headers=h)
    assert rf.status_code == 200
    assert rf.json()["status"] == "frozen"
    assert rf.json()["frozen_at"] is not None

    r2 = client.post(
        f"/api/proposals/{prop['id']}/publish",
        headers=h,
        json={"snapshot_id": snap["id"], "voting_secs": 3600},
    )
    assert r2.status_code == 200, r2.text
    body = r2.json()
    assert body["status"] == "voting"
    assert body["snapshot_id"] == snap["id"]
    assert body["published_at"] is not None and body["voting_ends_at"] is not None

    # 跨表账实：公示提案绑定的快照在同一库内确为 frozen
    with dbmod.connect() as conn:
        row = conn.execute(
            "SELECT p.id pid, p.status pstatus, p.snapshot_id sid, s.status sstatus, s.frozen_at "
            "FROM proposals p JOIN power_snapshots s ON s.id=p.snapshot_id WHERE p.id=?",
            (prop["id"],),
        ).fetchone()
        assert row["pstatus"] == "voting"
        assert row["sstatus"] == "frozen"
        assert row["frozen_at"] is not None
