"""提案生命周期。"""
from __future__ import annotations

import secrets
import time

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import current_user, require_roles
from db import audit, connect, row_to_dict, rows_to_list
from locks import SNAPSHOT_PUBLISH_LOCK, release, try_acquire
from policies import assert_council_active, assert_proposal_status, quorum_ok

router = APIRouter(prefix="/api/proposals", tags=["proposals"])


class ProposalIn(BaseModel):
    code: str
    council_id: int
    title: str
    body: str
    calldata_digest: str
    note: str = ""


class PublishIn(BaseModel):
    snapshot_id: int
    voting_secs: int = Field(ge=60, default=3600)


@router.get("")
def list_proposals(user=Depends(current_user)):
    with connect() as conn:
        return rows_to_list(conn.execute("SELECT * FROM proposals ORDER BY id DESC").fetchall())


@router.get("/{proposal_id}")
def get_proposal(proposal_id: int, user=Depends(current_user)):
    with connect() as conn:
        row = conn.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        if not row:
            raise HTTPException(404, "提案不存在")
        data = row_to_dict(row)
        data["ballots"] = rows_to_list(
            conn.execute(
                "SELECT * FROM ballots WHERE proposal_id=? ORDER BY id", (proposal_id,)
            ).fetchall()
        )
        return data


@router.post("")
def create_proposal(body: ProposalIn, user=Depends(require_roles("admin", "delegate"))):
    with connect() as conn:
        council = conn.execute("SELECT * FROM councils WHERE id=?", (body.council_id,)).fetchone()
        assert_council_active(council)
        if conn.execute("SELECT 1 FROM proposals WHERE code=?", (body.code,)).fetchone():
            raise HTTPException(409, "提案编号已存在")
        cur = conn.execute(
            "INSERT INTO proposals(code,council_id,snapshot_id,title,body,calldata_digest,status,author,created_at,note) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                body.code,
                body.council_id,
                None,
                body.title,
                body.body,
                body.calldata_digest,
                "draft",
                user["username"],
                time.time(),
                body.note,
            ),
        )
        audit(conn, user["username"], "proposal.create", body.code, body.title)
        conn.commit()
        return get_proposal(cur.lastrowid, user)


def _publish_lock_key(proposal_id: int) -> str:
    # 占位键统一挂「快照挂票互斥」，按提案分槽，便于交班单复核
    return f"{SNAPSHOT_PUBLISH_LOCK}:proposal:{proposal_id}"


def _reject_publish(conn, holder: str, prop_code: str, proposal_id: int, reason: str,
                    action: str = "proposal.publish.rejected") -> HTTPException:
    """甲路径：挂票意图整笔拒写。仅落审计痕，正式提案零增零改。"""
    detail = f"{reason}；锁键={SNAPSHOT_PUBLISH_LOCK}"
    audit(conn, holder, action, prop_code, f"proposal_id={proposal_id} {detail}")
    # 审计痕单独提交：拒绝不允许顺带写正式提案
    conn.commit()
    return HTTPException(409, detail)


@router.post("/{proposal_id}/publish")
def publish_proposal(proposal_id: int, body: PublishIn, user=Depends(require_roles("admin", "delegate"))):
    # 每次挂票意图独立持锁身份，避免同账户并发请求重入互斥键
    holder = f"{user['username']}:pub:{secrets.token_hex(6)}"
    key = _publish_lock_key(proposal_id)
    with connect() as conn:
        if not try_acquire(conn, key, holder, "snapshot-publish"):
            # 落败会话：只留争用痕，不得记正式成功、不得伪装投票中
            row = conn.execute(
                "SELECT * FROM resource_locks WHERE resource_key=?", (key,)
            ).fetchone()
            held_by = row["holder"] if row else "unknown"
            prop = conn.execute(
                "SELECT code FROM proposals WHERE id=?", (proposal_id,)
            ).fetchone()
            prop_code = prop["code"] if prop else f"proposal:{proposal_id}"
            exc = _reject_publish(
                conn,
                user["username"],
                prop_code,
                proposal_id,
                f"快照挂票互斥争用落败，当前占位持有者={held_by}",
                action="proposal.publish.contended",
            )
            raise exc
        try:
            prop = conn.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
            if prop is None:
                raise _reject_publish(
                    conn, user["username"], f"proposal:{proposal_id}", proposal_id,
                    "提案不存在，挂票拒写",
                )
            if prop["status"] != "draft":
                raise _reject_publish(
                    conn, user["username"], prop["code"], proposal_id,
                    f"提案当前状态={prop['status']}，仅 draft 可挂票，拒写",
                )
            council = conn.execute(
                "SELECT * FROM councils WHERE id=?", (prop["council_id"],)
            ).fetchone()
            assert_council_active(council)
            snap = conn.execute(
                "SELECT * FROM power_snapshots WHERE id=?", (body.snapshot_id,)
            ).fetchone()
            if snap is None:
                raise _reject_publish(
                    conn, user["username"], prop["code"], proposal_id,
                    "快照不存在，挂票拒写（投票权快照须先冻结后方可挂投票）",
                )
            # 主链路闸：仅 frozen 快照可挂投票；草稿/作废快照整笔拒写
            if snap["status"] != "frozen":
                raise _reject_publish(
                    conn, user["username"], prop["code"], proposal_id,
                    f"投票权快照未冻结（当前={snap['status']}），须冻结后方可挂投票，整笔拒写",
                )
            if snap["frozen_at"] is None:
                raise _reject_publish(
                    conn, user["username"], prop["code"], proposal_id,
                    "快照缺少冻结时刻，不满足可复核冻结口径，整笔拒写",
                )
            if snap["council_id"] != prop["council_id"]:
                raise _reject_publish(
                    conn, user["username"], prop["code"], proposal_id,
                    "快照与议事会不匹配，挂票拒写",
                )
            # 唯一正式写路径：冻结核验通过后，同事务把提案原子升正为 voting
            now = time.time()
            conn.execute(
                "UPDATE proposals SET status='voting', snapshot_id=?, published_at=?, voting_ends_at=? WHERE id=?",
                (body.snapshot_id, now, now + body.voting_secs, proposal_id),
            )
            audit(
                conn, user["username"], "proposal.publish", prop["code"],
                f"snap={body.snapshot_id} 冻结时刻={snap['frozen_at']} 锁键={SNAPSHOT_PUBLISH_LOCK}",
            )
            conn.commit()
        finally:
            release(conn, key, holder)
            conn.commit()
        return get_proposal(proposal_id, user)


@router.post("/{proposal_id}/tally")
def tally_proposal(proposal_id: int, user=Depends(require_roles("admin", "delegate"))):
    with connect() as conn:
        prop = conn.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        assert_proposal_status(prop, "voting")
        if prop["voting_ends_at"] and time.time() < prop["voting_ends_at"]:
            raise HTTPException(409, "投票未结束")
        council = conn.execute("SELECT * FROM councils WHERE id=?", (prop["council_id"],)).fetchone()
        snap = conn.execute(
            "SELECT * FROM power_snapshots WHERE id=?", (prop["snapshot_id"],)
        ).fetchone()
        reached, passed = quorum_ok(
            prop["yes_power"],
            prop["no_power"],
            prop["abstain_power"],
            snap["total_power"],
            council["quorum_bps"],
            council["pass_bps"],
        )
        status = "passed" if passed else "failed"
        if not reached:
            status = "failed"
        conn.execute("UPDATE proposals SET status=? WHERE id=?", (status, proposal_id))
        audit(conn, user["username"], "proposal.tally", prop["code"], status)
        conn.commit()
        return get_proposal(proposal_id, user)


@router.post("/{proposal_id}/cancel")
def cancel_proposal(proposal_id: int, user=Depends(require_roles("admin", "guardian"))):
    with connect() as conn:
        prop = conn.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone()
        assert_proposal_status(prop, "draft", "published", "voting")
        conn.execute("UPDATE proposals SET status='cancelled' WHERE id=?", (proposal_id,))
        audit(conn, user["username"], "proposal.cancel", prop["code"], "取消")
        conn.commit()
        return get_proposal(proposal_id, user)
