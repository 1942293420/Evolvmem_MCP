# Gate L2 自动拒绝样本人工复核报告（30 条分层抽样）

- **抽样范围**：`evolvmem_experience.experience_proposals` 中 `source_track = 'live'` 且 `state = 'rejected'`，按最终 L2 判定分层抽取 30 条：
  - Stratum 1（`L2a / common_knowledge`）：15 条
  - Stratum 2（`L2a / weak_evidence`）：10 条
  - Stratum 3（`L2b / weak_evidence`）：5 条

## 核心发现（3 个系统性误拒根因）

1. **`problem` 字段提前剧透答案，导致 L2a 误判 `common_knowledge`**
   - 例：`prop-01m83s9geydvzh03xmk83mr58w`（`业务经验 / preference`）的 `problem` 直接写了“按 MSKU 优先、SKU+平台兜底、都查不到报异常”，盲测只需复述题干就被 L2a 当成“规则复述、无未猜出事实”拒掉；TK 利润分摊（`prop-01m7mt0ar9qtnjwxcp02ey7cn4` 等）同理在题干写入“用户要求改为按占比分摊”。
2. **用“修代码 Bug（最终根因 + 已验证修复）”的尺子审业务规则与偏好，导致 `weak_evidence` 批量误杀**
   - `prop-01m8378m10xw4g47qgn73azzty`（各平台库存数据源路线与优先顺序）、`prop-01m834p8p7yxb14rp9mamjttgc`（亚马逊/D1/ERP 验收口径）、`prop-01m7ms4s35jqhy276vj90qp6kw`（飞书只读+跨会话找 NAS 路径）、`prop-01m7gdtsrjc1tkj80jhb6b3d00`（技能触发边界路由）均给出明确可执行口径，却因“未给出最终根因与已验证修复”被拒。
3. **评审把“盲测答案空泛”误当成“参考解法不完备”**
   - `L2b` 审 `prop-01m7g8q1arb3vnac1z7qax8s2b`（EVA 回复统计剔除已删除店铺、仅21家使用中店铺、store_catalog=23家、缺口不计为0）和 `prop-01m7g6yvge779cr0678akknj9b`（订单发现多页目录+整小时半开窗口+新代保留证据）时，强模型根本没猜中私有边界，但裁判写“盲测仅泛泛提……属未验证半成品”直接拒绝！

## 30 条样本逐条分类

### 一、建议救回的代表性误拒（共 10 条，覆盖上述业务口径，不含同主题重复副本）

| 分层 | Proposal UID | 分类/类型 | 问题摘要 | 误拒原因归类 |
|---|---|---|---|---|
| L2a / common_knowledge | `prop-01m888meh4gs07zm8pdj0mxdk1` | 业务经验 / decision | 测评费用表非独立源，须按脚本内飞书多维表格连接 CLI 取数 | **误拒(problem剧透)**：题干写出“未从脚本已写明的飞书多维表格取数” |
| L2a / common_knowledge | `prop-01m83s9geydvzh03xmk83mr58w` | 业务经验 / preference | 查询匹配 skill 规则：MSKU(含平台) > SKU+平台 > 异常“请添加MSKU 映射” | **误拒(problem剧透)**：题干剧透完整优先级规则 |
| L2a / common_knowledge | `prop-01m7sz4qbjhjgeeh9z39zfstqg` | 系统环境经验 / preference | 紫鸟 CLI 跑 Ozon 时验证码邮箱店铺同样用完即关、仅逐店按 ID 关闭 | **疑似误拒**：被视作“通用生命周期管理”，忽略紫鸟验证码店铺专项边界 |
| L2a / common_knowledge | `prop-01m7mt0ar9qtnjwxcp02ey7cn4` | 业务经验 / preference | 11 月 TK 利润核算禁按 SKU 归人，改按占比分摊并全店重算 | **误拒(problem剧透)**：题干直接写出“改为按占比分摊”；另有 9 条同主题重复卡 |
| L2a / weak_evidence | `prop-01m8378m10xw4g47qgn73azzty` | 业务经验 / preference | 美客多FULL/蓝鲸BI/亚马逊/世晟/尚通/Jimy 默认数据源优先级路线与删表校验 | **明显误拒**：按修Bug根因口径误杀多平台路由规范 |
| L2a / weak_evidence | `prop-01m834p8p7yxb14rp9mamjttgc` | 业务经验 / preference | 亚马逊/ERP/D1 capture_started_at 验收、API独立验证器、Jimy 共用窗口清理规范 | **明显误拒**：按修Bug根因口径误杀验收规范 |
| L2a / weak_evidence | `prop-01m7ms4s35jqhy276vj90qp6kw` | 业务经验 / preference | 飞书+NAS 核对：飞书严格只读、NAS 地址跨会话检索 | **明显误拒**：用户明确纠偏口径被拒为“未验证修复” |
| L2b / weak_evidence | `prop-01m7gdtsrjc1tkj80jhb6b3d00` | 业务经验 / preference | `amazon-daily-dispatch-sync` 与 `platform-inventory-orchestrator` 技能边界路由 | **明显误拒**：强模型未猜中技能边界，裁判却误标 `weak_evidence` |
| L2b / weak_evidence | `prop-01m7g8q1arb3vnac1z7qax8s2b` | 业务经验 / decision | EVA 回复统计只算21家使用中店铺、store_catalog 23家、缺口单列不计0 | **明显误拒**：强模型未命中具体数据边界，被误判为半成品 |
| L2b / weak_evidence | `prop-01m7g6yvge779cr0678akknj9b` | 业务经验 / decision | eva-reply-stats 多页目录读完 + 整小时半开窗口 + 建新代保留旧证据 | **明显误拒**：强模型泛化未命中，裁判混淆“盲测空泛”与“参考不完备” |

*(注：上表含 10 条代表性建议救回提案；另有同一会话高相似度副本如下：)*

### 二、同主题高重复副本（不建议重复救回，共 16 条）

- 紫鸟 CLI 关店规则同主题副本（2 条）：`prop-01m7sahjpmebvbn4j83nmnec71`、`prop-01m7s73y8vwmetyxss8ehat7v5`
- TK 11 月按占比分摊同主题副本（9 条副本：7 条 L2a + 2 条 L2b）：`prop-01m7mt1az3npe42q0qyvfh43ab`、`prop-01m7ms4ak55bjarh11zyydtq7r`、`prop-01m7ms61nsrchj2sg4wnhn31ej`、`prop-01m7mr93t70kd5bgc86q60eg34`、`prop-01m7mqdd2xxrnawm3hx4ztrppv`、`prop-01m7mphefck3sqs6n8hm9bfapc`、`prop-01m7mk20ffsh0kkqssvfrc5294`、`prop-01m7mdwedczkz347v7mswcrv9c`、`prop-01m7m63ga0t6a8d0gq86adc88r`（与上方主代表共 10 条）
- 亚马逊/D1 验收同主题副本（1 条）：`prop-01m7vxt5jjqh0v12f1tg4s047f`
- 飞书只读+NAS 跨会话同主题副本（4 条）：`prop-01m7mr8cxdm7v99j8mc8bktfgk`、`prop-01m7mr9n8tp0kmfyc38nv0ansf`、`prop-01m7mqcnxjjnr9f0263qp2qbvc`、`prop-01m7mpgxcfvr29tf3bb8w48nqw`

### 三、合理拒绝（共 4 条）

- `prop-01m7y4633revr9frmq66pcydrs`（系统环境经验 / preference）：Chrome 用浏览器控制工具而非 GUI 坐标点击，属通用操作选型常识。
- `prop-01m7ms4w5zyga5xzf4ba7y142y`（系统环境经验 / pitfall）：`AppData/Local/Temp/codex-clipboard-*.png` 为易失临时路径，属通用常识。
- `prop-01m7sz4ws7t590c96yes5tf5a4`（系统环境经验 / procedure）：磁盘只读审计后再清理的通用清单，缺少具体路径/机制边界。
- `prop-01m7s13fwcvbcqtt0zf3h69n6a`（业务经验 / preference）：仅写“沿用今日异常处理流程与异常 Excel 格式”，未展开具体格式规则本身，确实证据不足。

## 后续措施
1. 已升级 `evolvmem/experience_v2/gate/value.py`（传入分类/类型上下文、明确区分参考完备性与盲测泛化、允许业务/决策/偏好规则以确定口径通过、增加防剧透复述保护）与 `evolvmem/experience_v2/pipeline/extract.py`（禁止 `problem` 泄露答案关键字）。
2. 已提供人工救回脚本 [`scripts/rescue_rejected_proposals.py`](../../scripts/rescue_rejected_proposals.py)，可使用 `--uids <uid...>` 与 `--dry-run` 核对后将上述 10 条代表性误拒提案退回审阅箱人工审批：
   ```bash
   python scripts/rescue_rejected_proposals.py --dry-run --uids prop-01m888meh4gs07zm8pdj0mxdk1 prop-01m83s9geydvzh03xmk83mr58w prop-01m7sz4qbjhjgeeh9z39zfstqg prop-01m7mt0ar9qtnjwxcp02ey7cn4 prop-01m8378m10xw4g47qgn73azzty prop-01m834p8p7yxb14rp9mamjttgc prop-01m7ms4s35jqhy276vj90qp6kw prop-01m7gdtsrjc1tkj80jhb6b3d00 prop-01m7g8q1arb3vnac1z7qax8s2b prop-01m7g6yvge779cr0678akknj9b
   ```
