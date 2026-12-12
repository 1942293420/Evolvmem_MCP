# Context Core 技术参考

安装和入门请先读 [README](../README.md)。本页保留存储、生命周期、续接与参数的详细说明。

## PostgreSQL 统一服务的任务断点和经验复用

这一节描述统一服务版本。旧版 SQLite 兼容模式另见下文。部署状态、用户权限和迁移进度应从目标环境核对。仅凭磁盘上的代码或控制台示意图，不能认定功能已启用。

### 从一台设备接到另一台设备

| 模块 | 保存的事实 | 读取和更新规则 |
|---|---|---|
| 原文归档 | 对话快照、原生会话标识、摘要校验值 | 版本前进才更新自动快照。重复上传不产生第二次观察 |
| 任务续接 | 任务编号、项目、正式摘要、下一步、检查点版本 | 按账号及授权库查找，排除回收站项目。保存时比较原版本，版本冲突时重新读取 |
| 个人经验 | 适用范围、做法、有效期、状态、证据 | 查询只在获准范围内运行。主动推荐另查当前步骤、冷却和本次会话上限 |
| 交付与效果 | 候选、回执、自报、可核验结果 | 检索、写出、采用和成功分开计数，缺证据保留未知 |
| 流程草稿 | 实时计算的有序步骤和来源版本 | 只持久化共享指针。读取时重新核验来源、读者和有向授权版本 |

```mermaid
flowchart TD
  Ask[继续任务] --> Auth[核对身份和项目范围]
  Auth --> ID{指定任务编号}
  ID -->|有| Exact[只读这个任务]
  ID -->|无| Session[优先匹配同一原生会话 再查项目和工作区]
  Session --> Unique{能唯一确定任务}
  Unique -->|不能| Choose[列出候选 请用户选择 不改变焦点]
  Unique -->|能| Read[读取正式断点]
  Exact --> Read
  Read --> Source{当前指针是自动快照}
  Source -->|是| Find[同一项目和任务内找仍有效的正式摘要]
  Find --> Check[标明来源 核对工作树和验证记录]
  Source -->|否| Check
  Check --> CAS{保存时版本相同}
  CAS -->|否| Reread[重新读取并处理差异]
  CAS -->|是| Next[保留未修改字段 写入新版本]
```

服务端在 `history_pg/continuity_selection.py` 选择来源。只有自动快照且找不到有效正式摘要时，会标记快照来源。明确的任务编号不会转向另一个任务。只读查找不抢占其他设备的焦点，也不批量改写历史指针。任务进度和聊天原文需要分别核对。

### 从提示到可核验的结果

```mermaid
flowchart LR
  Q[用户提问或工具失败] --> Filter[权限 项目 有效期 当前动作]
  Filter --> Candidate[候选线索]
  Candidate --> Ack{完整输出并收到回执}
  Ack -->|否| Unknown[未确认交付]
  Ack -->|是| Early{Codex 回执早于问答开始}
  Early -->|否| Evidence{存在可定位的使用及结果证据}
  Early -->|是| Marker{本轮有唯一匹配的原生提示}
  Marker -->|无法确认| Pending[保留原记录 不跨轮推断]
  Marker -->|精确匹配| Closed{这轮问答已经结束}
  Closed -->|是| Evidence
  Closed -->|否| Pending
  Evidence -->|不足| Report[自报或待核验 不改变成败分]
  Evidence -->|充分| Vote[每个会话最多一票]
  Vote --> Score[更新置信度和稳定度]
  Score --> Active{仍适合推荐}
  Active -->|是| Next[下次相关任务可推荐]
  Active -->|否| Pause[暂停主动推荐 保留人工检索与唤醒]
```

- `decision_context.py` 仅参与自动提示。先执行账号、项目、分类和平台约束，再用同一权限条件补充动作同义词。明确要求只读或暂不发送时，排除要求执行相应动作的步骤。文字匹配无法证明授权，所有实际写入和外发都仍要遵守原有权限。
- Go 客户端在 Hook 输出完整写出后，仅确认实际写出的条目。断管和短写不能提前确认。主动 MCP 查找与展开沿用响应写出后的服务端回执。回执只能证明输出环节完成。
- `outcome_rules.py` 处理 Codex 提问时的先后差异。有时客户端写出提示的时间早于原生的问答开始记录。仅限有写出回执的 `prompt-submit`，在随后 5 秒内依次找到问答开始、同一条用户提问和开发者消息中的标准线索，且经验编号和投递编号同时精确匹配、回执唯一，才能把提示关联到这轮问答。中间已有其他问答或操作、回执冲突或记录顺序不清时，保留原判断。仅核对提示之后的行为，初始提问不作为反馈。
- `outcome_worker.py` 沿用原生归档的校验值和行号。补充关联时只在本地核对，不额外发送对话给模型。已结束但没有操作或用户反馈依据的记录仍为效果未知。复查旧记录时只允许点名本人库中仍在等待、归档版本相同的自动记录，保留助手自报、人工结论和原定时刻。
- `native_commands.py` 只解析有明确边界的命令和结果，不执行原文。Antigravity 兼容带时间的标准回执和首行带退出码的旧短回执。短回执要求前后两条原生记录都标为 MODEL、DONE，输出不能为空，也不能嵌套另一份回执。多个并行调用、非相邻的 Antigravity 结果、未结束的命令和引用的输出均不能直接改变成败评分。报错与解决方法有冲突时保留人工核对入口。
- `confidence.py` 以可定位的用户反馈、命令结果或本人校准为计分依据。助手自报和语义复核单列。效果面板分开新会话与回填，列出观察数、可判定数、分子和分母。分母为零时显示样本不足。
- `personal_habits.py` 仅从原生用户发言抽取长期要求。一次纠正保留观察，至少两个独立会话同范围、同方向才形成候选。前后事件只保留定位信息。重复上传、助手转述和单次临时要求不能当作重复习惯。

### 口语召回、习惯与返工观察

```mermaid
flowchart LR
    Q[用户原话] --> I[识别业务对象、动作和限制]
    I --> T[区分询问规则、暂缓操作和费用归属]
    T --> R[在可读项目中合并原词、语义和同义表达]
    R --> M{对象与动作有依据}
    M -->|仅凭较弱相似度且没有共同线索| X
    M -->|是| F{标题和实际做法都符合本次限制}
    F -->|是| L[优先保留不同业务步骤的短提示]
    F -->|否| X[跳过不相干的提示]
    L --> D[按回执和原生证据分别统计投递、动作和用户确认]
    Q --> O{本人长期纠正且归属明确}
    O -->|是| C[按项目、规则和独立会话去重]
    C -->|两份以上有效依据| P[个人待确认候选]
    P -->|本人确认| H[生效习惯]
    H --> A{本人、项目和已确认正文一致}
    A -->|完整条件放得下| L
    A -->|条件不完整| X
    C -->|撤回后依据不足| W[停止接受过期候选]
```

- 自动提示经过 `decision_context.py` 的动作识别与限制检查。按用户实际说出的对象和动作检索适用规则，同一询问可覆盖多步。优先选能直接回答不同步骤的经验，避免一份说明里顺带提到另一项要求就算作已经答完。区分内部工作簿和对外附件。只靠相对领先补入的低分向量结果，需要共同的有效词或匹配到业务动作。“仅核对、只起草、别发群”等明确限制优先。主动搜索仍能查全有权访问的结果。提示不授予写入、共享或外发权限。
- 询问原价沿用后是否还要登记时，需要同时识别取价对象、日价表、采用或复用价格的语境和记录动作。即使当前项目留空，也沿用原有的本人手工经验、项目适用范围和完整条件检查。用户说“先别登记”时，检查候选实际做法中的登记动作，向量相似度高也不能绕过限制。“要不要登记”和“别忘了登记”保留原来表达的询问或提醒。若另有暂停要求，仍以暂停为准。
- 讨论模型提炼成本时，区分处理旧对话和新对话需要的费用与聊天里提到的业务费用。仅从聊天中提取采购、物流等支出时，排除有关新旧对话提炼开销的提示。明确问及模型调用成本时仍能查阅对应做法。这些限制只影响自动提示，不改写提问或经验正文。
- 客户端用固定上传快照确定本轮内容和末块。文件继续追加时，下一轮传新版本。短提示保留经验标识，长内容可按编号展开。服务器命中、客户端实际提示和结果采用分别验证。
- `pipeline/habit_scope.py` 仅为个人习惯扫描核对未标项目的实时归档。设备、会话、最新已完成上传、内容摘要、原生记录和唯一有效项目必须一致。被排除、删除、冲突、旧快照和不明确来源跳过。读取时复核归属，不回写项目、不改变普通提炼范围。
- `028_habit_withdrawals.sql` 保存撤回定位。从仍然有效的独立会话重新计算候选，待确认项证据不足时不能再接受。已确认或已驳回的决定继续保留。项目内的习惯短提示要匹配本人的审核记录和仍然有效的原文。优先使用本人维护的完整规则，保留条件和例外。没有空间完整显示时不产生这条投递。助手的说法、一次性要求、相反条件和重复上传不能增加独立支持数。
- 进化工坊的返工观察只统计实时轨道，按同一项目、同一纠正规则或错误签名和会话去重。先查全部可见数据的首见时间，再将最近 30 天按中点分成前后各 15 天，窗口左闭右开。首次观察早于本次会话即计为重复。历史回填单列，缺样本不填零。分母是有记录的会话与规则或错误签名组合数，不能据此推断全部任务的返工率或节省工时。
- 个人习惯只自动提示给本人。启动、提示词、上下文触发和置顶入口都检查项目与仓库，未绑定时只自动采用全局习惯。用户在当前提问中点明项目、平台或匹配明确的业务动作时，可查阅本人的手工业务习惯。跨项目参考必须同时显示“仅供核对”、限用项目、条件和完整做法，空间不足就跳过。跨平台费用分工只有在未绑定项目、本人手工维护的标题与规则开头都列出同一对平台、问题和经验都命中分工动作时，才会把另一平台的规则作为参考。仅凭向量相似、正文偶然提及或明确例外均排除。只查签收进度时跳过费用提示。共享阅读权限不改变个人默认行为。识别“做完任务以后”的顺序与“每次取值都要”的长期要求，保留目的地和例外。只让起草消息时，在短提示中注明不发送。
- 多个指令共用一条 Antigravity 返回记录时，不把结果归给最后一个指令。解析规则修订后，使用原始归档的同一内容摘要在本地重新核对旧的动作匹配结果，逐条检查回执版本，保留本人和助手的反馈。原文有变化、已排除或无法一一对应时，不能据此新增成功记录。
- 动作特征和返回码只能说明对应操作有执行记录。实际解决问题需要原话或其他独立验收。比较上线效果时单独核对投递时间、原生归档版本、动作与结果的一一对应关系，保留无法判断的记录。

### 店铺归属和客户端状态的口语核对

自动提示要同时识别对象、操作和限制。问店名的语言、长度、命名方式时，过滤只有费用或利润处理的经验。若同时问店名变更是否影响核算，保留核算依据。问客户端新版本是否生效时，优先核对版本、进程或心跳。只改配色、字体或图标时，跳过单纯的运行验收步骤。

这两类动作补充匹配只在提问与当前项目合计能确定一个已知平台或产品时使用。标题本身必须同时说明该对象和处理条件。正文里偶尔提到的平台、另一项目或同时提到多个平台时，不据此引入专属做法。已有项目、个人习惯、授权、排除清单和匹配门槛继续生效。手动查找和分页不走这些自动提示过滤。

### 从重复成功到本人确认共享

进化工坊的“流程草稿”按请求编译。最近 90 天同一项目中，至少两次独立会话以相同顺序验证 2 至 8 条仍生效的操作经验，才展示步骤与 `SKILL.md` 草稿。顺序取自归档中的证据行，不能由检索排序代替。只有自报、相同负载重复上传、步骤顺序有冲突、失败记录或来源编辑后缺少新验证时，均不能用来拼出该流程。证据量超过安全扫描上限时停止生成，防止截断后漏掉反例。

作者应先核对草稿和敏感信息，再按成员明确确认共享。系统不自动安装、执行、发消息或授权。接收人必须同时拥有有效的经验阅读权和对应版本的共享记录。共享接口仅返回项目名、草稿标识、步骤、文件正文，原文、来源指针和其他接收人均不返回。撤回后刷新或再次下载会重查，已保存的副本无法收回。

### 验证和升级注意事项

通过经验库原有迁移器顺序应用 `026_habit_observation_links.sql` 和 `027_workflow_shares.sql`。前者保存纠正前后的事件索引，后者保存共享指针和版本，两者均不复制原始对话。升级前核验备份、迁移顺序与运行角色，先在隔离库验证。更新服务端和前端后，仍需单独验证签名客户端的实际输出回执。回退时恢复匹配的应用与客户端版本，保留新增表和核对记录。历史重放、正式迁移和发布各自需要对应的执行范围。

网页工作原理入口为 `/#principles`。新版和兼容版共用 `web_static/principles.js`。浏览器测试使用隔离账号、临时库和本地回环地址。原文样本、测试库、模型、密钥和截图不进入源码导出。

## SQLite 兼容模式

Context Core is the canonical EvolvMem store once the run mode leaves `legacy`: every memory is one typed `ContextItem` and SQLite remains the content source of truth. In `compat`/`shadow`/`primary` modes the legacy `memories` table becomes a transactional legacy projection — one outer `BEGIN IMMEDIATE` writes the `ContextItem`, its three layers, the legacy projection row, and their ID mapping — so adapters that have not switched keep reading their old shapes while every canonical write lands in Context Core. Both vector indexes stay derived, independently dirty-able caches updated only after the SQLite commit; the Context Core cache is `context_vectors.usearch`, separate from the legacy `vectors.usearch` throughout the transition.

Context Core's L0/L1/L2 names describe three bounded representations of one `ContextItem`, not the legacy stack's active/history/vector labels: L0 is the compact retrieval representation served by search, L1 is the bounded detailed representation rendered into session-start injection, and L2 retains the complete source/evidence representation, disclosed only by exact context ID. Default FTS/trigram indexes contain only L0 and L1; an explicit vector rebuild uses active, unexpired L0 only.

### Run modes

`context_mode` (persisted in `config.json`, overridable per process via `EVOLVMEM_CONTEXT_MODE`) selects one of four modes; an unknown value fails closed to a diagnostic tool set:

| Mode | Behavior |
|---|---|
| `legacy` | Code default. Context reads are disabled (`context_not_enabled`); all reads/writes use the service-owned legacy backend. |
| `compat` | Persisted only by a successful formal cutover. Context Core is the canonical write store and the legacy projection is kept in sync transactionally; Context reads stay disabled for the process. |
| `shadow` | Codex/Kimi/DSH. Explicit `context_*` reads are served while legacy reads still come from the legacy retriever, with a shadow comparison for gate measurement; no automatic injection instructions are issued. |
| `primary` | Codex/Kimi/DSH. Core reads/writes with automatic L1 session-start recall plus explicit search/read. A degraded primary fails closed: structured reads/writes are disabled, `context_status` remains diagnostic, and legacy/continuity tool names can remain listed with call-time readiness checks. Instructions state that memory is unavailable. |

### Adapter matrix

| Adapter | Writes | Reads / injection |
|---|---|---|
| Codex / Kimi / DSH | Context Core when enabled | Ready shadow/primary exposes structured Context and experience tools; primary provides active recall instructions |
| Claude | Mode-selected compatibility boundary | Legacy MCP memory tools; its SessionStart helper can try Core in primary and fall back to legacy |
| Web | Mode-selected compatibility boundary | Operator data views and organization; reading the page does not record successful experience |

The Web console accepts browser connections independently. An idle preconnection or incomplete request header cannot hold the listener and prevent a second browser request from loading. Idle socket reads expire after 10 seconds. Once a request has been parsed, its business handler runs under one shared lock: the Context service, SQLite connections, transaction state, and existing revision checks retain sequential access. This is connection handling for the existing single-process console, not parallel database writes.

```mermaid
flowchart LR
    Browser[Browser connections] --> Parse[Independent request parsing]
    Parse -->|complete request| Business[Sequential business handling]
    Parse -->|idle for 10 seconds| Close[Close idle connection]
    Business --> Store[Shared Context service and SQLite]
    Business --> Response[Page or API response]
```


The structured MCP adapter allowlist is `codex`, `kimi`, `dsh`. Expanding it to other adapters remains future work; enabling a client requires its own acceptance, not merely renaming an environment variable.

### Context tools and recall contract

In ready `shadow`/`primary` mode Codex, Kimi, and DSH expose structured Context and experience tools next to the legacy tools. The four read-only `context_*` tools are `context_session_start`, `context_search`, `context_read`, and `context_status`; `experience_recall` is also read-only. Exact availability comes from `evolvmem/mcp_contract.py`. Automatic recall has one hard limitation: it depends on Codex following the MCP server `instructions`. Every automatic call is fail-open — if a context tool is unavailable, errors, or times out, Codex continues the current task without memory — and the server never claims an injection happened when it did not.

The operator procedure for the formal Codex cutover (preflight, backup, apply, verification, rollback) lives in [docs/codex-context-core-runbook.md](codex-context-core-runbook.md). To create the Context Core schema and safely migrate local legacy rows ahead of time, run this from the repository with its environment active:

```bash
python - <<'PY'
from evolvmem import Config, ContextCore

config = Config.from_file()
core = ContextCore(config)
try:
    report = core.initialize()
    print(report.migration)
finally:
    core.close()
PY
```

This command is local, transactional, non-destructive, and safe to repeat. It does not load or download an embedding model and does not create or rebuild either vector index.

### Phase 3: encrypted session archives, candidates, and lifecycle

Phase 3 adds an evidence-backed experience lifecycle on top of Context Core. At session end the Kimi adapter can retain the raw conversation in an encrypted local session archive alongside extracted records: payloads use encrypted manifests in `session_archives/` over shared, compressed AES-GCM blocks in `session_chunks/` (never SQLite BLOBs, never sent to any provider), the symmetric key lives in `archive.key` with owner-only permissions, and `context_archive_ttl_days` (default 30) applies only to an explicit TTL sweep, with referenced evidence protected. Archiving is best-effort local evidence, not a precondition for extraction: without an encryption backend or on any write failure the hook logs a content-free warning and extraction continues without source links — it never falls back to plaintext on disk.

SessionStart preserves originals while maintaining covered summaries. An explicit `context_sweep` may delete expired unreferenced originals and mark their rows `purged`; knowledge, review, current-session and pending-work references are protected; `context_archive_project` purges one project's available archives immediately. Purge is irreversible — a failed purge keeps the archive `available` and the next sweep retries; active ContextItems are never deleted, only their `source_state` is recomputed.

Extraction items the model marks `experience` or `playbook` are quarantined as Core candidates: no legacy projection row, no vector cache entry, and they never enter retrieval or the session-start block — they are visible only through the explicit candidate review API (`ContextService.list_candidates`, read-only L0 metadata). A candidate becomes active in two ways: a user confirms it through `context_confirm` (which also records a `confirmed` evidence), or automatic promotion fires once it carries at least `context_promotion_min_successes` (default 2) `success` evidence rows from distinct session archives and zero `failure` evidence. `context_record_outcome` appends `success`/`failure`/`confirmed`/`contradicted` evidence; a `failure` or `contradicted` outcome lowers confidence, and an active experience whose failures reach its successes is archived, which demotes any dependent playbook back to candidate review.

When one project (or the global scope) holds at least `context_playbook_min_experiences` (default 3) active experiences — each with at least two `success` evidence and no unresolved contradiction — whose pairwise L0 normalized similarity `(1+cos)/2` reaches `context_promotion_similarity_threshold` (default 0.95), one playbook is generated automatically, referencing its source experiences without overwriting them. If the LLM or embedding engine is unavailable, or the generated output fails the quality gates, nothing changes and the run reports its explicit degraded reason instead of failing.

The four lifecycle tools — `context_confirm`, `context_record_outcome`, `context_archive_project`, `context_sweep` — are exposed to Codex, Kimi, and DSH in `shadow`/`primary` mode with a ready service. They carry no `readOnlyHint`, so MCP clients treat them as write operations that require approval; the two purge tools are irreversible for the payloads they delete.

## Project Continuity

**Project attribution.** Every typed write resolves its project through a small registry: `context_project_registry` holds registered projects, `context_project_aliases` maps globally unique alias names to them, and `context_project_workspace_bindings` binds HMAC workspace fingerprints to projects — the raw path is fingerprinted with the owner-only `workspace.key` and never stored. Each write also records a `context_project_resolutions` row; a conflicted or unresolvable write goes `pending` with an empty project instead of guessing, and operator accept/reject decisions are final. Administration is JSON-only (identifiers, revisions, and stable codes — never memory content or absolute paths), and every state change is guarded by `--expected-revision` CAS:

```bash
python -m evolvmem.project_cli bootstrap-key
python -m evolvmem.project_cli projects register myproj
python -m evolvmem.project_cli fingerprint /path/to/workspace
python -m evolvmem.project_cli bindings bind <fingerprint> myproj --default
python -m evolvmem.project_cli resolutions list-pending
python -m evolvmem.project_cli resolutions accept 12 myproj --expected-revision 3
```

**Rolling project summaries.** After a session-end extraction batch lands its summary on a resolved project, a best-effort rollup refreshes that project's single active `project:{project}:knowledge:current` summary — one transaction supersedes the old PROJECT_SUMMARY, and the L0 vector handoff follows the commit. The source set is the project's active session summaries plus the atomic items created after the rollup's `covered_through` watermark; when its hash is unchanged the project is `skipped`/`unchanged` and the LLM is never called, and when no LLM is wired the run degrades to `skipped`/`llm_unavailable` and writes nothing. A failed attempt leaves the old active summary untouched. Manual runs use the same configured extraction provider; missing credentials report `llm_unavailable` and leave the current summary unchanged:

```bash
python -m evolvmem.project_cli rollup run --project myproj
```

**Session-log TTL and coverage-gated archiving.** Each project keeps its newest `context_session_summary_keep` (default 10) active session summaries; older ones are archived only once they belong to the rollup's covered source set, and archiving them releases the `rollup_pending` holds that kept their raw encrypted archives unpurgeable. An expired summary without rollup coverage is held, never archived, and its project is reported pending until a rollup covers it. Every freshly written summary records its archive hold in the same write transaction, and the retention sweep follows the archive TTL purge at SessionStart and behind `context_sweep`, fail-open.

**Continuity tools.** The same `python -m evolvmem.mcp_server` process configured above exposes three continuity tools to Codex, Kimi, and DSH in `compat`/`shadow`/`primary` mode: `continuity_resume` (exact focused-workstream read — never semantic search), `continuity_checkpoint` (a closed action whitelist under per-row revision CAS; a stale token reliably returns `revision_conflict`), and `continuity_list` (unfinished workstreams, metadata plus L0 summaries only). The transient workspace path is fingerprinted and discarded; readiness is checked per call (`continuity_not_ready`), so the tools stay listed even in `compat` or a degraded `primary`. A "继续原任务"-style session-start query is detected as control intent and routed to an exact resume instead of FTS/HNSW; no-focus, multi-candidate, and dangling-focus states each return a stable code, and any continuity failure silently degrades to the normal retrieval path.

**One-shot historical backfill.** `plan` prints a read-only, deterministic preview whose digest fingerprints the database. `apply` recomputes the plan under the exclusive cutover lock (a digest mismatch is a usage error, not an apply failure), makes a verified cutover backup, then migrates legacy rows and backfills project resolutions in one transaction before rolling summaries, sweeping retention, and rebuilding the disposable Context vector cache; already-converged rows are skipped, so re-applying is a no-op. `verify` checks the post-apply invariants and exits 0 only when every one passes. Output carries counts, identifiers, and stable codes only:

```bash
python -m evolvmem.maintenance_cli plan
python -m evolvmem.maintenance_cli apply --plan-digest <hex> --yes
python -m evolvmem.maintenance_cli verify
```

## Configuration

Edit `${EVOLVMEM_DATA_DIR:-$HOME/.claude/evolvmem}/config.json` to adjust the following parameters:

- `fts_top_k` / `vector_top_k`: FTS5 and vector search recall counts, default 20 each
- `fts_weight` / `vector_weight`: Hybrid search weight allocation, default 0.6 / 0.4
- `forget_days_threshold`: Days since last access before a memory can be archived, default 90
- `forget_access_count_threshold`: Max access count below which memories may be downgraded, default 2
- `embedding_model_filename`: GGUF filename to load; the canonical default is `nomic-embed-text-v1.5.f16.gguf`
- `embedding_dim`: Vector dimension, must match model, default 768 for the canonical Nomic model
- `embedding_query_prefix` / `embedding_doc_prefix`: Task prefixes applied when embedding queries/documents (nomic defaults `search_query: ` / `search_document: `, set to `""` to disable)
- `context_mode`: Context Core run mode — `legacy` (default), `compat`, `shadow`, or `primary`; an unknown value fails Context features closed. `EVOLVMEM_CONTEXT_MODE` overrides the persisted value per process
- `adapter`: Current adapter identity (`codex`, `claude`, `kimi`, `dsh`, `web`), default empty (unspecified); `EVOLVMEM_ADAPTER` overrides it per process
- `context_l0_max_chars` / `context_l1_max_chars` / `context_l2_max_chars`: Character caps for one `ContextItem`'s L0/L1/L2 representations, defaults 240 / 1200 / 6000; must satisfy L0 ≤ L1 ≤ L2
- `context_inject_max_chars`: Total character budget of one Context session-start injection, default 6000
- `context_inject_max_items`: Max items in one Context injection, default 12
- `context_inject_pinned_max_chars` / `context_inject_project_max_chars` / `context_inject_related_max_chars`: Character budgets of the pinned, current-project, and related injection pools, defaults 1500 / 3000 / 1500
- `context_min_confidence`: Minimum confidence for Context retrieval and injection, default 0.55
- `context_vector_min_similarity`: Minimum normalized similarity for pure-vector Context candidates, default 0.80
- `context_fts_weight` / `context_vector_weight`: Fusion weights of the lexical and vector Context retrieval channels, defaults 0.60 / 0.40; must sum to 1.0
- `context_score_relevance_weight` / `context_score_project_weight` / `context_score_type_weight` / `context_score_confidence_weight` / `context_score_importance_weight` / `context_score_evidence_weight` / `context_score_recency_weight` / `context_score_frequency_weight`: Context ranking weights, defaults 0.35 / 0.15 / 0.10 / 0.10 / 0.10 / 0.05 / 0.10 / 0.05; must sum to 1.0
- `context_recency_tau_days`: Recency decay time constant in days for Context scoring, default 30.0
- `context_frequency_cap`: Access-count normalization cap for Context frequency scoring, default 20
- `context_project_aliases`: Map of workspace directory name → project name for Context project matching, default `{}`
- `context_archive_ttl_days`: Age threshold for an explicit TTL sweep of unreferenced archives, default 30
- `context_promotion_min_successes`: Distinct-archive `success` evidence rows (with zero failures) required to auto-promote a candidate experience to active, default 2
- `context_playbook_min_experiences`: Minimum active experiences in one project (or global scope) forming a playbook qualification cluster, default 3
- `context_promotion_similarity_threshold`: Minimum pairwise normalized L0 similarity `(1+cos)/2` for a playbook qualification cluster, default 0.95
- `inject_max_count`: Max memories injected on SessionStart, default 50
- `inject_max_chars`: Total character budget for SessionStart injection, default 8000
- `inject_pinned_max_count` / `inject_pinned_max_chars`: Max count and character budget for the pinned layer, default 10 / 2000
- `inject_index_max_chars`: Character budget for the index layer, default 1000 (0 disables the index layer)
- `inject_key_prefix_quota`: Max injected memories sharing the same key prefix (first two segments), default 3
- `inject_w_importance` / `inject_w_recency` / `inject_w_frequency`: Scoring weights for importance/10, recency decay, and log1p(access_count), default 0.5 / 0.3 / 0.2
- `inject_recency_tau_days`: Recency decay time constant in days, default 14.0
- `inject_freq_norm_cap`: Access-count normalization cap for frequency scoring, default 20
- `inject_w_relevance`: Weight of the project-relevance bonus in SessionStart scoring (memories whose key contains the current directory name — or its alias — as a substring), default 0.3
- `inject_project_aliases`: Map of directory name → memory key segment for project matching (e.g. `{"my-project": "myproj"}`), default `{}`
- `consolidate_similarity_threshold`: Similarity threshold above which two memories are near-duplicate merge candidates for `memory_consolidate`, default 0.92. Note the metric is `similarity = (1+cos)/2` (not raw cosine): 0.92 corresponds to a true cosine of ≈ 0.84; for real merges a threshold ≥ 0.97 (≈ cosine 0.94) is recommended
- `consolidate_auto_run_hours`: Minimum interval between auto-consolidation runs at SessionStart (merges near-identical pairs at a conservative 0.97 threshold; failures never block session start), default 168 (weekly); 0 disables
- `add_merge_threshold`: Write-time semantic merge threshold — when a new value's similarity to an existing memory meets or exceeds it, the existing memory is superseded instead of adding a near-duplicate, default 0.95
- `expires_at` (per-memory field, not config): Optional expiry date set via `memory_add` (e.g. `2026-12-31`); expired memories are excluded from injection and search, and are auto-archived
- `forget_auto_run_hours`: Minimum interval between auto-forgetting runs at SessionStart, default 24
- `forget_rate_limit_days`: Minimum interval between two downgrades of the same memory, default 7
- `stop_hook_safe`: Prevent Stop Hook infinite loops, default true
- `value_max_chars`: Hard length cap on `memory_add`/`memory_replace` values, default 500
- `value_min_chars`: Minimum length for `memory_add`/`memory_replace` values — shorter values are rejected as having no information content, default 10

## Dependencies

Install the base Python dependencies from the repository root (also handled by `bash install.sh`):

```bash
python -m pip install .
```

Local semantic retrieval is optional. `bash install.sh --with-embedding` installs the `llama-cpp-python` extra and downloads Nomic Embed Text v1.5 F16 GGUF (768 dimensions); the base installation does neither. For manual installation, run `python -m pip install '.[embedding]'` and place `nomic-embed-text-v1.5.f16.gguf` in the data directory's `models/` folder (default `~/.claude/evolvmem/models/`). Existing configuration and model files are preserved.

### Migration from the prior BGE installer

The old installer wrote only a 512-dimensional setting while downloading its BGE model. To keep using that model, explicitly add its filename and matching prefixes to `config.json` before using its existing vector index. Otherwise migrate to the Nomic 768-dimensional contract and rebuild `vectors.usearch`; do not mix vectors from the two model spaces.

## Architecture

The active compatibility stack has three layers: active-memory injection (L0, SessionStart system prompt), exact retrieval (L1, SQLite + FTS5/trigram), and semantic retrieval (L2, USearch HNSW). Context Core routing is mode-driven as described above: in `compat`/`shadow`/`primary` modes Context Core is the source of truth and the legacy stack becomes its transactional projection, while `legacy` mode keeps serving the pre-cutover path unchanged. Memories self-iterate through auto-extraction, conflict detection, and access-decay forgetting. Durable data is stored locally. Manual storage and lexical retrieval need no external model service; enabled extraction, rollups and generated playbooks can call the configured provider.


### 知识适用范围与业务依据归类

资料可由用户明确设为个人通用，或由多个项目共用同一条知识。正文、问答、来源与修订保持一份；项目清单存储关联范围，兼容既有单项目记录。未归类与个人通用不再混用。提炼、列表、历史与召回使用相同范围；修改共用问答后所有关联项目读取同一版本。

批量归类由用户填写业务依据和不适用情况，后台工作线程阅读完整片段，生成建议归入、不建议归入与待判断结果，并提供理由和逐字原文。前台轮询进度，网络线程不等待模型。每批最多 100 条；单条过长或依据不可核对时保留待审。保存校验来源、规则、单元和预览版本；客户端不能伪造 AI 判断。旧关键词指导保留可编辑，但不再自动执行。

AI 判断以本批资料的版本快照保存，每完成一小批即落库；重复预览、失败重试和页面刷新复用已有结果。新增无关资料不改变本批清单，后台提炼进度不使原文判断失效；原文、整理结果或业务依据变化时，仅撤下受影响建议。未变资料保持可核对、可保存，重判只处理缺少有效结果的部分。保存仍核对当前来源与单元版本。缓存同时绑定业务判断方法版本及关联前文；旧方法生成的结果保留可见，但需按当前方法重新核对。原文或前文变化后，不复用受影响的判断。

预览缓存只冻结本批 AI 判断的输入，旧规则与尚未判断等准备状态按最新来源回读。重整完成自动更新预览，已完成来源不再提供重整按钮。界面分别展示建议归入、AI 不符合、待人工判断和尚未判断，零推荐不等同于重整失败。人工核对在条目内阅读全文，以当前来源和单元版本生成单条预览后确认；已处理条目退出待判断。下一批按相同业务依据跳过之前已有效判断的条目，上一批结果仍可返回核对。

归档入口只提供“归入项目”和“暂不归档”。用户选择项目（或个人通用）后直接保存，无须保留步骤或 AI 预览。`POST organization/archive` 在同一事务中核对来源、整理规则和单元版本，再保存人工归属及历史；用户明确保存的范围同时撤回旧的该范围排除。失败整体回退。暂不归档不删除正文、不创建项目排除，可从运行记录返回待归档。原有 `keep/review` 内部值不再用作前端操作状态。

自动判断及以后沿用的业务指导都只生成 AI 建议，保存在 `ownership_analysis`，不赋值单元项目、不创建归属继承关系，也不触发项目历史或知识提炼。新资料等待用户保存，已确认且范围未变化的人工决定可继续沿用；不批量改写历史已归档资料。AI 建议不自动勾选直接归档表单中的项目。

AI 批量建议是可选折叠区；清单可批量选择“归入项目”或“暂不归档”，点击“保存本批选择”后生效。零条 AI 推荐不妨碍用户决定未判断的资料。未选择的条目不改动，选择按预览版本在浏览器页签保存。保存仍核对原文、规则与预览版本，整批失败则一起回退。已经归档或暂不归档的成员退出待处理；旧版按项目排除的记录继续有效，其兼容接口不改变语义。

保存成功即退出旧详情，显示归档项目和暂不归档数量。批量结果可继续核对剩余条目，无须重新调用模型。原选中任务保存退出后，可按同一业务依据、项目与来源续接下一批。保存失败保留选择；保存成功后的刷新失败提示无需再次保存。其他入口处理后刷新会清除失效详情。处理完末页后自动回到有效页，保留筛选条件。

待审列表就绪后立即可操作；恢复上次批量判断在后台进行，只读取一次当前分组，跳过已无待审成员的旧批次。用户已选择资料时，旧结果返回不得自动切换当前资料；快速切换时只展示最后一次选择的详情。恢复不启动模型、不扩大原批次，保存仍重新核对版本。

打开详情先按分组定位，再核对所选任务的来源，不读取无关会话正文；来源排除条件在单次读取内共用，每次请求仍重新读取，原文变化会使旧详情失效。自动整理页只加载本页数据，首页的星图、记忆和统计在进入首页时读取。预览点击后立即显示处理动画并防止重复提交；等待当前整理任务、排队、AI 判断、失败与完成分别呈现，进度采用后台实际完成数及已用时间。失败可重试，完成后恢复可核对、可保存状态，不用动画或推算百分比冒充处理进度。

审核表单、批量依据和项目选择器的网格列允许缩到容器宽度；项目名称换行，复选框与名称并排。布局验收同时检查页面、表单控件和列表内部边界，覆盖多项目、最长名称与放大显示，不能只检查页面总宽度。

```mermaid
flowchart LR
  A[用户选择个人通用或多个项目] --> B[填写业务依据与不适用情况]
  B --> K{已有判断仍适用？}
  K -->|是| D[恢复判断、理由和原文证据]
  K -->|缺失或变化| Q[显示等待状态与处理动画]
  Q --> C[后台 AI 只判断需补充的资料]
  C --> L[每批保存结果及资料版本]
  L -.-> P[显示实际完成条数与已用时间]
  L --> D
  D --> E{用户核对预览}
  E -->|保存符合项| F[一条正文关联多个项目]
  E -->|拿不准| G[条目内阅读全文，人工确认]
  G -->|确认归入| F
  G -->|不归入当前范围| N[保存针对该范围的排除决定]
  N -->|撤销| E
  E -->|尚未判断| K
  F --> H[提炼问答并核对来源]
  H --> I[各项目召回同一版本]
  F --> J[保存业务依据用于后续新资料]
  J --> C
```

本轮验证（2026-10-13）：435 项 Python 回归、6 组浏览器操作测试通过。
现有模型使用当前归类说明与模拟资料的 10 个对照场景通过，覆盖执行器与查询任务的归属区别、仅有需求、缺少上下文、多项目不同修改、共同适用和个人通用。
升级副本核验旧预览不直接复用；正式服务升级后人工归属、逐条排除及已保存规则保持不变。历史积压未批量重跑。


### 业务对象与任务过程归属

自动分段后，由统一业务判断核对需求目标、问题分析、修改或设计对象、验收或当前结果。
名称与别名只发现建议候选，不能自动决定归属；入库检查也不得用正文中的另一个名称改写已确认范围。
分段合并、AI 归属建议、后续业务指导和批量审核采用相同判断标准，保留逐字原话与判断版本。

- 实际负责需求或变更的项目是归属；调用方、依赖、复现场景、验收样例及间接受益方仅关联。
- 两个项目各有不同改动时分开整理；同一知识明确共同适用时保留一条、多项目共享。
- 需求或设计阶段可依据明确目标归属；缺少结果留空，不虚构完成或成功。
- 判读接收本条全文与整份来源原文，并沿有效的同任务关联追溯起始需求、后续过程和结果；不再只提供固定长度的邻近文字与前文尾部。
- 同会话前文限已有增量会话身份验证所支持的范围；不借用其他会话或无效前文。
- 前文被纠正、来源变更或规则改变时，缓存和写入再次核对，受影响内容退回确认。
- 人工归入和逐条排除仍优先；失效的适用条件不会因改归项目并重新提炼而重新启用。
- 页面可展开“查看归类依据”，核对项目角色以及需求、分析、修改对象、结果的原话。
- 自动整理、批量审核和经验问答的“核查记忆”直接展开原始任务上下文，显示来源名称、日期与客户端，标记当前记忆，支持回到原文开头及定位当前记忆。
- `task_context` 从实际单元派生关系或档案引用读回来源；已验证的增量任务链按时间展示，各份来源正文完整保留。较早批次即使尚未整理或确认项目，仍可作为“同会话原文，任务关系尚待核对”直接阅读，不能冒充自动归类证据。其他会话不混入；缺少起点、版本过期或未关联原始会话时明确提示，不补造需求和结果。
- 自动归类与人工预览共用经过验证的任务关联；人工阅读另可查看尚未确认任务关系的同会话背景，自动判断和缓存校验不重复加载这些背景。超过当前单条自动阅读预算（48,000 字符，包含当前片段）时保留完整原文并转人工核查，不截取尾部代替全文判断；上下文和读法版本参与预览缓存校验。
- 核查原文复用一次来源可见性查询与整理规则，避免每份会话档案重复扫描整个资料库。页面每页最多显示 12 段、每段最多 8,000 字符；长原文分段续读，全部文字保留。回到开头、定位当前记忆及前后翻页会切换到对应原文，阅读区内滚动不撑长整个审核表单。

本次核查功能验收：520 项 Python 回归、7 组浏览器场景通过；现有模型使用当前归类规则和模拟资料的 5 个对照场景通过，包括跨三批需求、早期记忆的后续结果、旧窗口之外的需求及执行器与查询任务的不同归属。浏览器覆盖原文读取失败后重试、定位、归入与排除、缓存保留、多项目范围和产品图。原文关联与异常路径测试见 `tests/test_task_context.py` 和 `tests/browser/task_context.e2e.cjs`。

后续卡顿修复验证：522 项 Python 回归、8 组浏览器场景通过；新增 400 份来源的分页阅读检查。生产资料副本中，383 份来源共 71,800 字符的单次上下文读取从约 7.03 秒降至 0.44 秒，全库可见性扫描从 766 次降至 3 次，原文数量及总字符数不变。这是上下文读取测量，不等同于整页操作耗时。

```mermaid
flowchart TD
  A[当前资料与相关原文] --> B[按任务变化分段]
  B --> K[读取来源全文与有效任务关联]
  K --> C[核对需求、分析、修改对象和结果]
  C --> D{归属与原文依据明确？}
  D -->|明确| E[区分直接归属、共同适用与关联场景]
  D -->|缺少或冲突| F[分页阅读完整原文，定位当前记忆]
  F --> R[核对后归入或不归入]
  E --> G[核对来源版本与人工决定]
  R --> G
  G --> H[保存范围与依据，再提炼入库]
  I[前文纠正或来源变化] --> J[撤下受影响建议并重新核对]
  J --> C
```

### 完整任务整理（2026-10-13）

新增会话与页面的完整任务重整入口按以下顺序执行。旧的逐片段接口保留用于既有记录兼容。

```mermaid
flowchart TD
    A[保留原始会话与来源] --> B[按原生身份连接增量批次]
    B --> C[按用户需求到当前结果识别完整任务]
    C --> D[独立模型整理需求、原因、各次处理、结果]
    D --> E[逐字核对原文引用]
    E --> F[按实际影响对象判断项目]
    F --> G{依据明确且无人工决定冲突?}
    G -->|是| H[保存项目历史]
    G -->|否| I[页面核对完整任务和同窗口原文]
    I --> H
    H --> J[提炼需求、方法、结果、依据及适用条件]
    J --> K[候选经验按真实来源另行验证]
```

- `conversation_tasks` 保存逻辑会话来源清单；严格验证过的 Codex 原生增量批次可以相连，其他完整来源保持独立，不按项目名猜测会话关系。原始档案保持不变。
- `task_segmentation` 的输入窗口只限制单次读取量，任务编号跨窗口延续；一条消息内也可先结束旧任务再提出新任务。穿插后续接的任务保存多段原文范围，不混入中间的其他任务。
- `task_narrative` 是独立整理步骤，复用现有模型配置。逐字证据绑定原消息角色；摘要不成为验证成功的依据。结果缺失、失败或未完成如实保留。
- 每项整理结果持久化；重试复用已完成结果。会话仅追加时沿用原任务编号与未变化的整理稿，原文或规则变化时重做相应版本。
- 分类接收完整任务整理稿和真实引用；提炼接收当前任务原文范围，沿用 `case.problem/steps/rationale/result/conditions/applicability/exclusions` 经验结构和既有来源验证门槛。
- 新任务合并了已人工确认的片段时，完整覆盖且一致的旧决定直接沿用；若原用户需求均已确认，新增部分仅为同任务的助手排查、修复和验收进展，也沿用原归属，不再次送入归属模型或待确认列表。按真实消息角色和可核对的原文坐标判断，不能用摘要或正文中的角色字样代替；新增用户要求、未知来源或旧归属冲突仍需补充核对。旧排除仍约束原目标。个人通用和多项目共用一条知识继续支持。
- 审核页面按完整任务展示需求、分析、各次修复和最后结果；原文同窗口分页查看并标记任务各段。旧待审资料自动按完整任务接续整理，已结案历史不主动重跑。
- 多档案任务的历史和提炼成果分别关联每份实际使用的原始档案；模型响应漏掉必需摘要时在既有最大重试次数内重试，失败状态仍可见。


### 完整任务为默认整理单位

自动到达、批量提交、重试和规则重整统一创建会话任务。后台将旧待审资料逐步还原为“需求—分析—各次处理—结果”，保留原人工归入和排除。已确认的范围不能因合并原文而自动扩大。

任务识别按输入窗口保存进度；整理模型引用程序生成的原文编号，程序取回对应原话和角色，再将经过整理的完整任务交给项目判断和经验提炼。摘要不充当成功证据。任务历史通过来源关系关联所有实际贡献的归档，避免只支持旧 archive 单源任务造成历史缺失。

审核页默认展示完整任务。旧资料显示后台进度，完成后更新当前阅读内容；任务可单独审核，也可对同一会话的待确认任务批量判断。原文按页读取，批量预览与草稿仍可恢复。


### 任务原话与重复来源核对

完整任务的需求、分析、处理和结果先于项目归类保存逐字证据；核查页面直接读取这些证据，人工归类或尚未归类也能核对。缺失的阶段不补造，不重复渲染空卡片。同一需求在多个阅读窗口中重复时合并展示并保留各处证据，修改后的要求与失败返修保持时间顺序。引用可选取证据编号中的连续短句，程序仍逐字校验。

内部审批副本按原生子会话元数据识别，正文中的关键词不作为过滤条件。本机旧档案与远端上传使用同一来源排除记录，绑定档案内容版本；显式本地修复保留加密原件及人工判断，停止副本整理，并使仅由这些来源自动生成的资料退出当前采用。


### 页面操作反馈与保存闭环

项目、资料、经验问答、清洗、归类和规则编辑在请求发出时立即显示处理状态，阻止重复提交。保存成功先退出已完成的内容编辑或移除已处理队列项，再刷新列表；刷新失败保留成功结果并提供刷新入口，不能要求重复保存。真正写入失败保留草稿、勾选和失败原因。规则设置保留编辑位置并显示已保存；问答保留项目、搜索、原因筛选和有效页码。自动处理设置失败时恢复原值。

列表有效性仍按当前来源、归属、验证证据和摘要来源判断。同一次列表读取合并映射、派生来源与学习元数据查询，只读取判断需要的字段；不在请求之间缓存可用性。问答列表复用同一次读取的来源校验，并避免读取列表未使用的兼容编号。新增交互验收使用隔离库，在请求延迟、写入失败、写入成功但后续读取失败及快速切换时检查可见状态。

首页只请求当前实际展示的项目、任务与整理状态，隐藏的旧统计、星图和问答组件不发请求。异步页面模块各自持有挂载节点，切页后旧结果只能更新已移除的节点，不能覆盖新页面。独立来源页也统一显示读取与保存反馈；归属确认后先移除已处理条目，生效时间保存明确回执，项目切换采用最后一次读取结果。


### 待确认资料的相似检索与摘要阅读

批量归属先过滤已归属和目标范围内已人工排除的条目。任务摘要向量按内容与模型配置缓存于 SQLite，先按相似度召回最多 100 条，再以现有重排序模型筛选和排序，每次只将前 20 条交给归属模型。下一批使用同一候选顺序；停止后保留已完成的判断。检索不可用时显示错误，不退回全量模型判断。页面分别显示检索范围、召回和本批判断数量，按相关度排序。

完整任务合并时保留一致的人工归属：原文范围已全部确认，或每条用户需求本身已确认，或该需求在同一轮对话中的完整助手回复已确认，都可沿用原归属。回复必须属于当前任务的原文范围；另一条用户消息或未知角色会打断对应关系，即使该消息属于穿插的其他任务。旧来源必须保持不变，不以模型摘要或正文中的角色字样判断；新要求没有对应确认、已有归属冲突或该范围已被排除时保留待审核。人工判断仍优先，个人通用与多项目范围保持不变。页面逐项显示旧片段名称和对应判断，避免将部分确认显示成整项已确认。

批量决定全部保存后不再自动恢复该批审核。记忆以需求、原因、处理重点、结果合并为一张摘要卡，只保留一个完整上下文入口；原始叙述和逐字证据仍存储于任务来源。


### 整理模型故障切换（2026-10-15）

`llm_credentials.json` 保留主模型配置，可在 `fallback` 对象中配置独立的 `provider`、`api_key`、`base_url`、`model`。支持 DeepSeek、Kimi 和 MiMo；MiMo 默认使用 Token Plan 的 OpenAI 兼容接口与 `mimo-v2.6-flash`，关闭深度思考并要求 JSON 输出。凭据仅保存在服务本机，不通过页面、状态接口或公开源码返回。

配置备用后，主模型只试一次，等待预算不超过 25 秒且不超过本次剩余预算的三分之一；服务错误、认证/额度错误、超时和无效服务响应触发备用。上下文过长仍交由既有分段处理。备用重试共享原始截止时间，不重新计算整轮预算；主模型故障后 60 秒内直接走备用，之后重新尝试主模型。未配置备用时保持原重试策略。

批量审核按实际调用更新当前模型，切换时页面显示“已切换备用模型 MiMo”。每批已完成的判断继续保存；两边均失败则保留结果和选择，重试复用未变化的判断。自动切换只生成预览，不替用户保存归类决定。停止按钮在窄屏保留完整文字。

### 待保留资料的归档闭环（2026-10-17）

尚未决定是否保留的资料不交由 AI 自动归类，但必须计入当前待处理数量，并在预览中显示“待你决定是否录入”。用户可直接选择“保留并录入”或“不录入”，再统一保存，无需先返回上方保留、再重新预览。没有明确选择时不自动保留。

保留与归属写入同一事务；仍须核对当前来源、整理规则和预览版本，任一步失败全部回滚。不录入仅保存针对所选范围的排除，不改变资料保留状态，也不删除原文；之后可明确改为录入。保存其他条目后，只要还有待保留资料，本批审核仍可恢复。刷新保留未保存的选择，人工保存不重复调用归类模型。

已通过上方按钮保留、但旧预览尚未判断的资料同样计入待处理，并可直接人工选择录入；其他尚未进入 AI 批次的资料也可明确选择处理或继续下一批。模型未判断不等于没有资料，也不等于用户不能归档；人工选择仍受上述来源和版本校验约束。

### Shared archive storage and automatic maintenance (2026-10-17)

`archive_storage.py` preserves exact input bytes: JSON field boundaries keep append-only transcript blocks aligned despite metadata changes, and HMAC-addressed 64 KiB blocks are compressed before encryption. Each encrypted manifest names its own blocks directly; there is no delta chain. Legacy ciphertext remains readable. Migration prepares and verifies exact reconstruction outside the SQLite writer lock on an independent connection, then rechecks the source pointer and block presence in a short writer transaction. The old file is removed only after the outer transaction commits; a concurrently updated source is left alone. Archive IDs and evidence revisions (`payload_sha256`) stay unchanged; physical integrity and logical hashes live in `session_archive_storage`.

The existing LAN capture worker runs bounded `archive_maintenance.py` batches. Collection marks all available manifests inside the same writer transaction used by archive creation; unreadable manifests or missing blocks stop collection. Only unreferenced files older than one hour are swept. Old LAN history caches can be dropped only with a readable original and no knowledge, review, hold, current-head or pending-job references. Raw history remains reconstructable. Unique originals are never age-deleted by this automatic job. One small status file is overwritten; maintenance creates no full snapshots and calls no model.

Uploads use compressed encrypted staging with legacy reads. `context_archive_min_free_mb` (1024 by default), plus temporary-write headroom, is checked before both staging and archive writes. Low space refuses new work for retry without erasing useful data. Check `archive_storage_cli status`, run a bounded `maintain`, or verify all available versions with `verify`. Backups require the database, archive key, manifests and shared blocks together.

## Development capability memories and project archives (2026-10-28)

The restructured knowledge model has two independent write and read lanes. Development records produce capability memories answering “how to do this kind of development later”, and project events answering “what happened in this project”. They do not form a project-owned knowledge hierarchy.

`capability_memories` stores one primary category per memory: `frontend`, `backend`, `business_logic`, `database`, `architecture`, `quality`, or `delivery`. `source_project` is provenance only and is not a default retrieval boundary. The system may suggest a new category, but only user acceptance creates it. Unclassified candidates remain in `capability_intake` and never enter active recall. No cross-project or universal-experience decision is made during ingestion; the AI judges applicability when using a memory.

`project_archives` stores one current summary per project. `project_events` stores the source-backed `major_change`, `feature`, `problem`, and `milestone` records from which that summary is rebuilt. The development period is calculated at query time rather than persisted as a stale day count. A failed rebuild keeps the previous summary and does not advance `source_watermark`.

**项目摘要不得进入开发能力检索。** Capability recall returns candidates for the current development need; project archive queries return only the current summary, development period, and project events. Existing continuity and encrypted session archives remain independent.

### Three-mode migration and rollback

`knowledge_structure_mode` defaults to `legacy`, so installing the new schema does not change existing reads or writes. `dual` runs both old and new write lanes. `primary` uses the new capability and project-archive lanes and is allowed only after migration verification passes. Old Context tables, old vector caches, and legacy rows remain available for rollback; **不得删除原始会话** as part of this restructure.

Run the migration first on a consistent database copy:

```bash
python -m evolvmem.knowledge_restructure_cli backup --data-dir ~/.claude/evolvmem
python -m evolvmem.knowledge_restructure_cli dry-run --copy /absolute/path/to/backup.db --report restructure-dry-run.json
python -m evolvmem.knowledge_restructure_cli migrate --copy /absolute/path/to/backup.db --batch 100 --resume
python -m evolvmem.knowledge_restructure_cli verify --copy /absolute/path/to/backup.db
```

The dry run is read-only. Migration is resumable and idempotent: old Context items remain unchanged, active capability candidates move into capability storage or pending intake, and historical summaries become project events. `verify` checks SQLite integrity, foreign keys, category references, project registry coverage, and whether the scan completed. Pending intake is allowed and must not be forced into a category.

After reviewing the copy report, enable dual writes, run and verify the production backfill, then enable primary reads:

```bash
python -m evolvmem.knowledge_restructure_cli set-mode --data-dir ~/.claude/evolvmem dual
python -m evolvmem.knowledge_restructure_cli migrate --data-dir ~/.claude/evolvmem --batch 100 --resume
python -m evolvmem.knowledge_restructure_cli verify --data-dir ~/.claude/evolvmem
python -m evolvmem.knowledge_restructure_cli set-mode --data-dir ~/.claude/evolvmem primary
```

Restart Web, MCP, hooks, and organization workers after each mode change. Verify capability recall, project archive queries, duplicate suppression, summary failure preservation, and continuity before proceeding. On any failure, run:

```bash
python -m evolvmem.knowledge_restructure_cli set-mode --data-dir ~/.claude/evolvmem legacy
```

Rollback changes only the routing mode. It does not delete new tables, migration state, old Context items, or encrypted archives, so a corrected migration can resume later. Restoring the database backup is required only for actual data damage, not for an ordinary routing rollback.

## Reading-first frontend (2026-10-29)

The workspace uses a **阅读优先** layout with an ice-white and light-cyan background, cyan/teal accents, deep navy text, and white cards. The top navigation contains 总览、开发能力、项目存档、任务断点、自动整理 and 更多. 整理规则、工作原理、旧项目知识和旧经验知识 live under 更多 instead of competing with the two primary knowledge lanes.

`refresh.css` owns the shared visual tokens, and `refresh.js` owns navigation and keyboard behavior. The centered content column is approximately 1120px wide, with a single title per page. Mobile navigation scrolls horizontally, cards remain single-column, and reduced-motion preferences are respected.

Capability memories support text search, the seven category filters, source-project filters, and server-side pagination **每页 20 条**. Cards expose original source references only after user expansion. Pending intake and category suggestions remain separate tabs; accepting a suggestion creates the category, rejecting it leaves the taxonomy unchanged.

Project archives use readable summary cards and an expandable event timeline rather than displaying raw Markdown or JSON. Queries preserve user input on failure. Loading, empty, error, and saving states retain current content and drafts, and stale responses cannot overwrite newer searches.

Frontend acceptance covers 390、768、1024、1440px widths, keyboard interaction, source expansion, pending-intake assignment, category-suggestion review, project-event expansion, stale-response protection, and zero page-script errors. Production rollout backs up the existing frontend first and restarts only `evolvmem-web.service`; rollback restores the backed-up static files and restarts that service. Authentication behavior does not change.
