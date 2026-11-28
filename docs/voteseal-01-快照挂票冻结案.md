# voteseal-01 快照挂票冻结案 · 拍板说明册（议决甲槽专文）

- 案签：快照挂票冻结案
- 编号：voteseal-01
- 所属：其它垂类行业 · web3 区块链 链上治理
- 主链路：**投票权快照须冻结后方可挂投票**
- 本卷范围：只谈快照冻结与挂票公示两件事；不涉其它议决工序，不借邻座业务话术。

## 一、现场复现链起笔

1. 起草投票权快照 `SNAP-D1`，状态停留 `draft`，无冻结时刻。
2. 该草稿快照被直接挂到提案公示席（publish）。
3. 因票权未钉死，委托人临时改动委托关系即可让票权漂移，计票不可复核。

对应三红（均须先见红，才准改服务）：

| 红测 | 独占文件 | 复现的事故 |
| --- | --- | --- |
| 甲红测 | `tests/feat_snap_pub_write.py` | 草稿快照 publish 把正式提案改成 voting |
| 乙红测 | `tests/feat_snap_board_mirage.py` | 总览把未冻结快照提案当成可计票齐套的假绿 |
| 争用红测 | `tests/feat_snap_race.py` | 两路抢「快照挂票互斥」无锁双成 |

三文件统一打测试器标记 `议决甲槽`，见红文案见本专文。

## 二、正确性口径拍板（甲路径，当班封死）

**只落甲路径一条写路径，禁止第三路折中，禁止只改页角标动画，偏离即拒写。**

甲路径口径：**草稿快照挂投票整笔拒写，正式提案零增并回滚。**

- 挂票意图命中非冻结快照时，不新增、不改写任何正式提案行；正式提案保持 `draft`，不绑快照、不写公示时刻与投票截止时刻。
- 拒写只在审计表留痕（可回看），审计痕与正式提案写口分离；不存在影子正式提案，也不伪装成投票中。
- 待快照冻结（`status='frozen'` 且 `frozen_at` 非空）后，同一写口把提案原子升正为 `voting`，一次成案。
- 乙路径（挂票意图先落影子提案草案、冻结后原子升正）**不采用、不落库、不混用**。

## 三、冻结态与挂票写口联票核销（同说明册双栏）

挂票写口 `POST /api/proposals/{id}/publish` 固定顺序：

1. 抢占位键（见第四节），落败直接走争用痕，不进正式写。
2. 同事务联查提案与 `power_snapshots`：
   - 提案必须为 `draft`；议事会须 active；
   - 快照必须存在、与提案同议事会；
   - **`status` 必须为 `frozen`，且 `frozen_at` 非空**；`draft`/`void` 一律整笔拒写。
3. 核验通过才在同一事务内把提案升正 `voting`、回写 `snapshot_id/published_at/voting_ends_at`，并写正式成功审计。
4. 快照状态与提案公示跨表账实：核验台用一条 `proposals LEFT JOIN power_snapshots` 联查给出结论，不允许各表各说各话。

拒写回执与审计均带**拒写原因**与**锁键名**，交班可复核。

## 四、并发争用口径

- 占位键：`快照挂票互斥`，按提案分槽，实际键为 `快照挂票互斥:proposal:{proposal_id}`。
- 落锁靠 `resource_locks.resource_key` 的 UNIQUE 约束兜底，占位立即提交，对并发连接即时可见。
- 并发双请求走 `race_snap_publish`：仅一路正式成功（200），其余落败（409）。
- **落败会话只留争用痕**（审计动作 `proposal.publish.contended`），不记正式成功、不改正式提案、不伪装投票中；争用叙述与取舍叙述分开存放。
- 挂票结束释放占位，锁表不残留悬挂键；争用事实保留在审计表。

## 五、旁路假绿另挂服务（禁止单点补丁救三红）

- 新增独立只读服务 `readiness_svc`（挂票齐套核验台）：
  - `GET /api/governance-readiness/proposals`：逐条联查提案与快照，`frozen` 且冻结时刻齐全才判齐套；草稿/作废快照上的投票提案判假绿，`all_ready=false`。
  - `GET /api/governance-readiness/freeze-publish-table`：秘书处交班用「冻结时刻 × 公示提案号」双栏对照表。
- 总览端点不复制该判定、不新增齐套色点；前端总览页维持原统计，齐套结论只在核验台与提案页展示。
- 一笔改通要求：快照服务、提案服务、议事会服务、审计服务、锁服务与核验服务协同，单点补丁不得救齐三红。

## 六、改动落点清单

| 单元 | 改动 |
| --- | --- |
| `backend/locks.py` | 占位键常量；`try_acquire` 立即提交并以 IntegrityError 兜底并发 |
| `backend/proposals_svc.py` | publish 单条甲写路径：互斥键 + 冻结联查 + 整笔拒写 + 拒写/争用审计 |
| `backend/readiness_svc.py` | 新增挂票齐套核验台与交班对照表（只读） |
| `backend/app.py` | 注册核验台路由（鉴权沿用 `current_user`，登录与本地库路径不动） |
| `frontend/js/views/snapshots_view.js` | 快照页增冻结时刻列，标注草稿不可挂票 |
| `frontend/js/views/proposals_view.js` | 提案页接核验台，展示票源冻结态、齐套原因与对照表 |
| `tests/feat_snap_pub_write.py` | 甲红测（拒写、零增、审计、冻结后可升正、跨表账实） |
| `tests/feat_snap_board_mirage.py` | 乙红测（核验服务、假绿识别、真绿、总览不打补丁） |
| `tests/feat_snap_race.py` | 争用红测（`race_snap_publish` 一成一败、争用痕、三连并发） |

## 七、收工验收口径

1. `python -m pytest` 全绿；`-m 议决甲槽` 可单独选出三红文件。
2. 仅 `frozen` 快照可挂投票；草稿挂票正式零增；争用败方零正式改。
3. 五页逐页点开核验：投票快照页、提案页、总览页、时间线页、议事会页。
4. 鉴权登录与本地库路径保持原样。
