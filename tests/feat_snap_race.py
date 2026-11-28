"""议决甲槽 · 争用红测：两路并发抢「快照挂票互斥」无锁双成的复现。

复现链：race_snap_publish 并发双请求争抢同一提案的挂票写口。
正确口径：占位键「快照挂票互斥」串行化，仅一路正式成功；
落败会话只留争用痕（可回看、不得伪装投票中、不得记正式成功）。
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

import db as dbmod  # noqa: E402

DBPATH = ROOT / "data" / "test_voteseal_01_race.db"
dbmod.DB_PATH = DBPATH
if DBPATH.exists():
    DBPATH.unlink()

from app import app  # noqa: E402
from locks import SNAPSHOT_PUBLISH_LOCK  # noqa: E402

pytestmark = pytest.mark.议决甲槽

LOCK_KEY = SNAPSHOT_PUBLISH_LOCK


@pytest.fixture(scope="module")
def client():
    dbmod.init_db()
    with TestClient(app) as c:
        yield c


def _token(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _make_frozen_snapshot(client, headers, stamp: str):
    r = client.post(
        "/api/snapshots",
        headers=headers,
        json={
            "code": f"SNAP-RACE-{stamp}",
            "council_id": 1,
            "block_label": f"block-race-{stamp}",
            "note": "争用红测冻结快照",
        },
    )
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    rf = client.post(f"/api/snapshots/{sid}/freeze", headers=headers)
    assert rf.status_code == 200 and rf.json()["status"] == "frozen"
    return sid


def _make_draft_proposal(client, headers, stamp: str):
    r = client.post(
        "/api/proposals",
        headers=headers,
        json={
            "code": f"PROP-RACE-{stamp}",
            "council_id": 1,
            "title": f"争用复现提案 {stamp}",
            "body": "两路并发抢同一挂票写口",
            "calldata_digest": f"cd_race_{stamp}",
        },
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def race_snap_publish(client, token: str, proposal_id: int, snapshot_id: int):
    """并发双请求：两个会话同时对同一提案发起挂票公示。"""
    barrier = threading.Barrier(2)
    results: list[dict] = []
    results_lock = threading.Lock()

    def worker(no: int):
        headers = {"Authorization": f"Bearer {token}"}
        barrier.wait()
        r = client.post(
            f"/api/proposals/{proposal_id}/publish",
            headers=headers,
            json={"snapshot_id": snapshot_id, "voting_secs": 3600},
        )
        with results_lock:
            results.append({"no": no, "status_code": r.status_code, "body": r.json() if r.content else {}})

    threads = [threading.Thread(target=worker, args=(i,)) for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def test_concurrent_publish_only_one_wins(client):
    """无锁双成是事故：同提案并发挂票只能一路 200，另一路必须 409。"""
    h = {"Authorization": f"Bearer {_token(client)}"}
    stamp = str(int(time.time() * 1000))
    sid = _make_frozen_snapshot(client, h, stamp)
    pid = _make_draft_proposal(client, h, stamp)

    results = race_snap_publish(client, h["Authorization"].split(" ", 1)[1], pid, sid)
    codes = sorted(r["status_code"] for r in results)
    assert codes == [200, 409], f"并发结果须为一成一败，实际={codes}"

    loser = next(r for r in results if r["status_code"] == 409)
    assert LOCK_KEY in loser["body"].get("detail", ""), "落败会话回执须带锁键名"

    # 正式提案只有一次升正，无重复时刻覆盖
    with dbmod.connect() as conn:
        prop = conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
        assert prop["status"] == "voting"
        assert prop["snapshot_id"] == sid
        assert prop["published_at"] is not None
        success_audits = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='proposal.publish' AND target=?",
            (f"PROP-RACE-{stamp}",),
        ).fetchone()["c"]
        assert success_audits == 1, "正式成功审计只能有一条"
        # 败方无论落在争用闸还是状态闸，都不得产生第二条正式成功
        rejected = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE target=? AND action IN "
            "('proposal.publish.contended','proposal.publish.rejected')",
            (f"PROP-RACE-{stamp}",),
        ).fetchone()["c"]
        assert rejected == 1, "落败会话须留且只留一条失败痕（争用痕或拒写痕）"


def test_loser_leaves_contention_trace_only(client):
    """预置占位确定性复现：争用落败只留争用痕，可回看、带锁键名、不伪装投票中。"""
    h = {"Authorization": f"Bearer {_token(client)}"}
    stamp = str(int(time.time() * 1000) + 1)
    sid = _make_frozen_snapshot(client, h, stamp)
    pid = _make_draft_proposal(client, h, stamp)
    key = f"{LOCK_KEY}:proposal:{pid}"

    # 模拟另一会话已持锁：直接在锁表占位并立即提交
    with dbmod.connect() as conn:
        conn.execute(
            "INSERT INTO resource_locks(resource_key,holder,reason,created_at) VALUES(?,?,?,?)",
            (key, "peer-session", "snapshot-publish", time.time()),
        )
        conn.commit()

    r = client.post(
        f"/api/proposals/{pid}/publish",
        headers=h,
        json={"snapshot_id": sid, "voting_secs": 3600},
    )
    assert r.status_code == 409, r.text
    assert LOCK_KEY in r.json()["detail"], "落败回执须带锁键名"

    with dbmod.connect() as conn:
        traces = conn.execute(
            "SELECT * FROM audit_logs WHERE action='proposal.publish.contended' ORDER BY id"
        ).fetchall()
        assert traces, "落败会话必须留争用痕"
        latest = traces[-1]
        assert LOCK_KEY in latest["detail"], "争用痕须写清占位键"
        assert str(pid) in latest["detail"] or f"PROP-RACE-{stamp}" in latest["target"]
        # 争用叙述与取舍叙述分开：争用痕不得冒充正式成功
        assert latest["action"] != "proposal.publish"

        # 正式提案零改：仍是 draft，未绑快照、未伪装投票中
        prop = conn.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
        assert prop["status"] == "draft"
        assert prop["snapshot_id"] is None
        assert prop["published_at"] is None and prop["voting_ends_at"] is None
        assert not conn.execute(
            "SELECT 1 FROM audit_logs WHERE action='proposal.publish' AND target=?",
            (f"PROP-RACE-{stamp}",),
        ).fetchone(), "败方不得记正式成功"

        # 清理对端占位，模拟对端正常释放
        conn.execute("DELETE FROM resource_locks WHERE resource_key=?", (key,))
        conn.commit()

    # 对端释放后，本会话可正常成案（争用失败不污染后续正规流程）
    r2 = client.post(
        f"/api/proposals/{pid}/publish",
        headers=h,
        json={"snapshot_id": sid, "voting_secs": 3600},
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["status"] == "voting"

    with dbmod.connect() as conn:
        stuck = conn.execute(
            "SELECT COUNT(*) c FROM resource_locks WHERE resource_key LIKE ?",
            (f"{LOCK_KEY}:%",),
        ).fetchone()["c"]
        assert stuck == 0, "挂票结束后不得残留互斥占位"


def test_lock_serializes_three_way_contention(client):
    """三连并发压一把：任意时刻至多一个持有者，正式成功始终只有一条。"""
    h = {"Authorization": f"Bearer {_token(client)}"}
    stamp = str(int(time.time() * 1000) + 2)
    sid = _make_frozen_snapshot(client, h, stamp)
    pid = _make_draft_proposal(client, h, stamp)

    barrier = threading.Barrier(3)
    outcomes = []
    out_lock = threading.Lock()

    def worker():
        barrier.wait()
        r = client.post(
            f"/api/proposals/{pid}/publish",
            headers=h,
            json={"snapshot_id": sid, "voting_secs": 3600},
        )
        with out_lock:
            outcomes.append(r.status_code)

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(outcomes) == [200, 409, 409], f"三连并发须一成两败，实际={sorted(outcomes)}"
    with dbmod.connect() as conn:
        wins = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='proposal.publish' AND target=?",
            (f"PROP-RACE-{stamp}",),
        ).fetchone()["c"]
        assert wins == 1
        failures = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE target=? AND action IN "
            "('proposal.publish.contended','proposal.publish.rejected')",
            (f"PROP-RACE-{stamp}",),
        ).fetchone()["c"]
        assert failures == 2
