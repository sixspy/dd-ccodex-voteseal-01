"""挂票齐套核验台（voteseal-01 独立旁路服务）。

只做只读核验，不参与任何写口：
- 进入投票态的提案必须绑定 status='frozen' 且 frozen_at 非空的投票权快照；
- 草稿/作废快照上的投票提案一律判不齐套（假绿），禁止亮绿；
- 提供「冻结时刻 × 公示提案号」对照表，供秘书处交班复核。
总览端点不得复制本判定逻辑（禁止单点补丁救齐三红）。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from auth import current_user
from db import connect, rows_to_list

router = APIRouter(prefix="/api/governance-readiness", tags=["governance-readiness"])

# 需要快照齐套才可计票的公示态
OPEN_VOTING_STATES = ("published", "voting")


def _evaluate(row, is_open: bool) -> tuple[bool, list[str]]:
    """齐套口径只约束开放投票态；已结案提案保留票源信息但不参与齐套亮绿。"""
    reasons: list[str] = []
    if row["snapshot_id"] is None:
        if is_open:
            reasons.append("提案未绑定投票权快照，须冻结快照后方可挂投票")
        return (False if is_open else True), reasons
    if row["snapshot_status"] is None:
        if is_open:
            reasons.append("绑定的快照不存在，账实不符")
        return (False if is_open else True), reasons
    if row["snapshot_status"] != "frozen":
        reasons.append(
            f"投票权快照未冻结（当前={row['snapshot_status']}），不得作为可计票齐套票源"
        )
    if row["frozen_at"] is None:
        reasons.append("快照缺少冻结时刻，冻结口径不可复核")
    if is_open and row["snapshot_status"] == "frozen" and row["published_at"] is not None:
        if row["frozen_at"] is not None and row["published_at"] < row["frozen_at"]:
            reasons.append("公示时刻早于快照冻结时刻，挂票顺序违规")
    if not is_open:
        # 已离开投票态：只做票源账实展示，不输出开放态齐套告警
        return True, []
    return (len(reasons) == 0), reasons


@router.get("/proposals")
def proposal_readiness(user=Depends(current_user)):
    with connect() as conn:
        rows = conn.execute(
            "SELECT p.id AS proposal_id, p.code AS proposal_code, p.status AS proposal_status, "
            "p.snapshot_id AS snapshot_id, p.published_at AS published_at, "
            "s.code AS snapshot_code, s.status AS snapshot_status, s.frozen_at AS frozen_at, "
            "s.block_label AS block_label "
            "FROM proposals p LEFT JOIN power_snapshots s ON s.id = p.snapshot_id "
            "ORDER BY p.id"
        ).fetchall()
        items = []
        open_ready = True
        open_count = 0
        for row in rows:
            is_open = row["proposal_status"] in OPEN_VOTING_STATES
            ready, reasons = _evaluate(row, is_open)
            if is_open:
                open_count += 1
                open_ready = open_ready and ready
            items.append(
                {
                    "proposal_id": row["proposal_id"],
                    "proposal_code": row["proposal_code"],
                    "proposal_status": row["proposal_status"],
                    "snapshot_id": row["snapshot_id"],
                    "snapshot_code": row["snapshot_code"],
                    "snapshot_status": row["snapshot_status"],
                    "frozen_at": row["frozen_at"],
                    "published_at": row["published_at"],
                    "block_label": row["block_label"],
                    "open_voting": is_open,
                    "ready": ready,
                    "reasons": reasons,
                }
            )
        return {
            "items": items,
            # 仅对已进入投票态的提案做整体齐套判定；无开放提案时不造假绿
            "open_voting_count": open_count,
            "all_ready": open_ready,
        }


@router.get("/freeze-publish-table")
def freeze_publish_table(user=Depends(current_user)):
    """秘书处交班对照表：冻结时刻 ↔ 公示提案号，双栏跨表账实。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT p.id AS proposal_id, p.code AS proposal_code, p.status AS proposal_status, "
            "p.published_at AS published_at, s.id AS snapshot_id, s.code AS snapshot_code, "
            "s.status AS snapshot_status, s.frozen_at AS frozen_at "
            "FROM proposals p LEFT JOIN power_snapshots s ON s.id = p.snapshot_id "
            "WHERE p.status IN ('published','voting','passed','failed','queued','executed','vetoed') "
            "OR p.snapshot_id IS NOT NULL ORDER BY p.id"
        ).fetchall()
        table = []
        for row in rows:
            is_open = row["proposal_status"] in OPEN_VOTING_STATES
            ready, reasons = _evaluate(row, is_open)
            table.append(
                {
                    "proposal_id": row["proposal_id"],
                    "proposal_code": row["proposal_code"],
                    "proposal_status": row["proposal_status"],
                    "snapshot_id": row["snapshot_id"],
                    "snapshot_code": row["snapshot_code"],
                    "snapshot_status": row["snapshot_status"],
                    "frozen_at": row["frozen_at"],
                    "published_at": row["published_at"],
                    "ready": ready,
                    "reasons": reasons,
                }
            )
        return {"rows": table}
