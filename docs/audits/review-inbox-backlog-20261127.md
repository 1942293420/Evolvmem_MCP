# 审阅箱历史积压分诊报告（2026-11-15 回填待审 39 条 · 只读核查）

- **范围**：`evolvmem_experience.experience_proposals` 中 `source_track = 'backfill'` 且 `state = 'review'` 的全部 39 条记录（`created_at` 均为 `2026-11-15`，截至 `2026-11-27` 已积压 12 天）。
- **只读原则**：本报告仅依据现网 `experience_notes`（394 条 `active`）的向量余弦相似度与规则比对生成，**未自动采纳、未自动合并、未自动驳回**任何一条待审卡片，全部由你最终拍板。

## 汇总统计

| 分类建议 | 条数 | 说明 |
|---|---:|---|
| 一、建议合并 / 已被现有正式经验覆盖 | 12 | 与正式库余弦相似度 `>= 0.77` 或同一天重复主题，不建议单独再入新条 |
| 二、建议采纳（独立内部口径/边界） | 13 | 含具体目录、App ID、表/配额边界、执行器排障路径等稳定私有规程 |
| 三、建议驳回（过时/临时施工过程记录） | 14 | 11-15 当天一次性的阶段部署、磁盘危机或测试验收施工日志，无长期复用价值 |
| **合计** | **39** | 涵盖 `业务经验`(15)、`前端经验`(2)、`系统环境经验`(22) |

---

## 一、建议合并 / 已被覆盖（12 条）

| UID | 原分类/类型 | 问题摘要 | 最近正式经验 | 相似度 | 分诊依据 |
|---|---|---|---|---:|---|
| `prop-01m7dg1x1exchkwc1xm6crhr0c` | 业务经验 / decision | 美客多回复统计仅计在用店铺、区分已取齐与接口受阻 | `exp-01m7z6djr5m69radwapkqr38xg` | 0.862 | 已有美客多回复统计口径正式经验，可合并证据 |
| `prop-01m7dg2d9271pcmet096mfb12d` | 业务经验 / decision | 美客多客诉 404 不计零、按店铺站点与 OAuth 卖家 ID 区分 reader | `exp-01m7z6chy8yzzn4g1wy1524nnj` | 0.921 | 与正式经验几乎完全同义 |
| `prop-01m7dgycgmq9tcyehpwd72atw6` | 业务经验 / preference | 平台库存编排技能触发与数据源路由 | `exp-01m7x1deme42q8akg7a4sjbv58` | 0.905 | 双技能边界路由已正式入库 |
| `prop-01m7dqrxtd3cske7f402f832f1` | 业务经验 / procedure | 海外仓仓储费按 T-1 重算与标费/仓储费增量拆分 | `exp-425a7f3e133179b17e10fb281b` | 0.852 | 与正式海外仓仓储费经验高度重合，可并入 |
| `prop-01m7e0bf9jycc00dbtsadjrt65` | 业务经验 / procedure | 海外仓仓储费 T-1 + 抛光机及配件临时免仓储费并回读飞书 | `exp-425a7f3e133179b17e10fb281b` | 0.832 | 同一海外仓主题，可并入补充例外项（抛光机） |
| `prop-01m7dmbxvrp2zdxhqgg49afh39` | 业务经验 / procedure | skill 封装旧仓储费脚本需同一快照 diff 对账 | `exp-425a7f3e133179b17e10fb281b` | 0.814 | 同组仓储费规则，复用 `exp-756e64...` 等既有规范 |
| `prop-01m7dhscyr7b2wv05jgxa32mw6` | 业务经验 / procedure | 飞书映射表先比对 table revision 与上次快照 diff 再判缺项 | `exp-6b815fb7b94e79703ac797f256` | 0.795 | 可合并进飞书取价对账正式经验 |
| `prop-01m7dynd6akk0gxhfe9h9vf6gv` | 系统环境经验 / procedure | 历史登记修正须在锁内核对原字节/SHA/head，不放宽大档案上限 | `exp-3cbefa922d4e8875b31436cc42` | 0.775 | 与多端采集口径重叠（亦可留作历史只读修补参考） |
| `prop-01m7dynt91fs7srx8s7dwysvpk` | 系统环境经验 / procedure | 六条失败任务一次性恢复前证明与回填 `overlap=0` | `exp-456c3c28b84d2358a534696d46` | 0.747 | 11-15 一次性恢复流程，核心原则已覆盖 |
| `prop-01m7drmwq3zpbv069wapkqj3p1` | 系统环境经验 / preference | SSO 对接选 Linux hermes 机器人 | `exp-21abb4bf2780304984a489c726` | 0.557 | 与同批 `prop-01m7dsfwwfpnm1768mjffzpcp2` 完全重复，后者含精确 App ID |
| `prop-01m7dwxt4g1v4a78k0x8jknv9m` | 业务经验 / procedure | 迁移类任务集中修审查风险再批量接入剩余表 | `exp-751920dc07901a2186bcbf391c` | 0.718 | 与 11-15 五步部署同批次卡片高度重复 |
| `prop-01m7dxs36bzwqqjwdjrb9781qz` | 业务经验 / procedure | 多表回读不一致时冻结试点定位根因 | `exp-da3a05dc5aa18b61a2a0e538bd` | 0.721 | 与 `prop-01m7dxrx...` 同主题重复 |

---

## 二、建议采纳（13 条）

| UID | 原分类/类型 | 核心规则与内部事实 | 最近正式经验 (相似度) |
|---|---|---|---|
| `prop-01m7dg23jdk7wmgc8xb1b5v5gz` | 业务经验 / decision | 回复统计分母只计 active 店铺、排除 deleted，取数失败单列缺口严禁计为 0 | `exp-16ad29d5aa490f76df52b244c5` (0.765) |
| `prop-01m7dkfs28m96mzm2jhzpp5447` | 业务经验 / decision | 维护工具限额区分“维护记录”与“真正备份”，只放开前者保留回退保护 | `exp-e179816eaf4aee4a22f38f52c5` (0.701) |
| `prop-01m7dkgc0d3dfsxq4f6hcg04hz` | 业务经验 / procedure | 多平台飞书看板核查时点与业务更新时间分离，缺项绑定字段非整行 | `exp-16787f95aa39746a70484901ec` (0.759) |
| `prop-01m7dg2v7e0gv9jew5pqtr1f7k` | 系统环境经验 / pitfall | Windows 执行器核查真跑看 `jobs/run_*/task/run/collector-run/run.json` 与 capture 时间戳 | `exp-d8ae58339de32826312dc73f67` (0.742) |
| `prop-01m7djn221ar3n1y2rm06vef86` | 系统环境经验 / procedure | 内部平台发布 Skill 版 5 项只读验收边界与原 Python 任务不变性 | `exp-756e64c07f86d30bad2b12a91e` (0.759) |
| `prop-01m7dmaxsdrzs82n4jjxvpnajx` | 系统环境经验 / pitfall | 飞书执行器受输出截断上限约束时改在 CLI 侧做字段投影裁剪 | `exp-23246b17bb03f3bc6b2e77a3b7` (0.712) |
| `prop-01m7dqs54np5w4k3r9sp82nfsg` | 系统环境经验 / env_fact | Codex 归档 `archived` 不等于 `ended`，需分列开始依据/观察覆盖/轮次完成 | `exp-01d1a27fd7b0f7eaa20060d23f` (0.676) |
| `prop-01m7dqskxccrq63cm1dv1a0nk4` | 系统环境经验 / env_fact | 内部发布系统配额（records=20、镜像=3，deploy+backup 占 2 槽，留>=2 槽） | `manual-7bd3f00a6bec4bbab0653d20bc2833bb` (0.737) |
| `prop-01m7drn3s1mfamyn0dbh81k7cj` | 系统环境经验 / procedure | `evolvmem-governance-backups` 多份相近备份中以 `-qualified-candidate/-probe` 为权威 | `exp-ccc8bccf198bc7b6c1fc5c629a` (0.678) |
| `prop-01m7dsfn5qnezt48f4m0qe4b4v` | 系统环境经验 / procedure | 多 worktree 交付先锁定单备份根+MANIFEST sha256 再 diff 验证零侵入 | `exp-b72d192ea34f74a11c3423f922` (0.716) |
| `prop-01m7dsfwwfpnm1768mjffzpcp2` | 系统环境经验 / preference | 邮箱平台飞书 SSO 固定使用「Linux hermes 机器人」(App ID `cli_aaa39bd67b7c9ceb`) | `exp-657ed06f679171d1ae0baf7c84` (0.704) |
| `prop-01m7dv6g63ts5sha6t846hfma3` | 系统环境经验 / pitfall | 飞书多维表工作流报 `duplicate stateId`：每条分支建独立动作节点 | `exp-9de9f8bb33fb86581c8e49877f` (0.738) |
| `prop-01m7dymved8nwmjb8b1safvwbm` | 系统环境经验 / pitfall | 服务清理钩子绑定 SIGINT 时默认 SIGTERM 会跳过清理，预检须核对租约退出 | `exp-84eb645a8abfdf490abbc71e16` (0.733) |

---

## 三、建议驳回 / 过时临时施工记录（14 条）

| UID | 原分类/类型 | 摘要 | 建议驳回原因 |
|---|---|---|---|
| `prop-01m7dn6vywqzg1k7j5ptqj1xjm` | 业务经验 / procedure | EvolvMem 分类系统验收：修复 `esxi_wiki` 等后逐轮对比改善 | 阶段验收过程汇报，缺乏可复用的具体技术规则 |
| `prop-01m7dn7k27790bwek0mbv0scba` | 业务经验 / procedure | 作为 reviewer 协作执行飞书迁移，只做分派任务 | 通用 AgentTeams 协作常规，无私有规则价值 |
| `prop-01m7drmk9wxry2nqaagqnjr4pv` | 业务经验 / decision | 评估内容库写入延迟优化与批次上限 4->8/16 | V28 阶段性压测决策日志，已过时 |
| `prop-01m7dmcqz5hznxgdteggqhesfx` | 前端经验 / procedure | 整理外部前端 Skill 进库前先读 SKILL.md 并限字数 | 通用整理工作习惯，无具体技术口径 |
| `prop-01m7dzgsv5ekx36tt5r33kd6xr` | 前端经验 / preference | 收到截图反馈后量化高度/冻结项后再部署顶栏改版 | 通用 UI 修改常识 |
| `prop-01m7dn7896cx7jd3vqs0fvj7vd` | 系统环境经验 / pitfall | GitHub API `web_fetch` 报 `fetch failed` 时单条重试 | 通用 HTTP 网络重试常识 |
| `prop-01m7drnfgyp6cztw639gbmkde6` | 系统环境经验 / procedure | `codex-linux` 治理返修用 `rg` + `PYTHONDONTWRITEBYTECODE` | 当日临时排查指令记录 |
| `prop-01m7dtcvfchyc8x0r64pb74353` | 系统环境经验 / procedure | Windows `LibraryHost` 候选测试设 `HOST_TEST_DEPENDENCIES` | 已迁移至 PG，旧 SQLite 候选测试口径过时 |
| `prop-01m7dv6zg6rtaeytmer74fzakt` | 系统环境经验 / env_fact | 迁移验收前盘点遗留服务与磁盘余量 | 11-15 当天磁盘危机期间施工步骤 |
| `prop-01m7dw239nd6dvf9m2w3e2wy5w` | 系统环境经验 / procedure | Windows SQLite 物理扫描候选冻结审查清单 | 历史 SQLite 冻结阶段记录 |
| `prop-01m7dwx7g3vkeq6rkw7cthjv7a` | 系统环境经验 / procedure | 磁盘不足保留 30 GiB 时避免逐批起测试容器 | 11-15 磁盘危机期间临时决策 |
| `prop-01m7dxrxzkct8n037qykvanyk4` | 系统环境经验 / procedure | 五步部署验收三表回读不一致时先锁源头 | 11-15 当天临时施工进度记录 |
| `prop-01m7dxsy9ye5q0fbj8xc2v9wr3` | 系统环境经验 / env_fact | 磁盘低于 35 GiB 时禁止启试点测试 | 11-15 磁盘危机阈值记录 |
| `prop-01m7dxt3hqp4a1wzy2wanb44fr` | 系统环境经验 / procedure | 复用既有隔离试点做局部迁移定向验证 | 11-15 阶段性迁移策略记录 |
