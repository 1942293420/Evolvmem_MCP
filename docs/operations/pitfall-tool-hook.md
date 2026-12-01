# 工具报错时的即时避坑建议

Codex 的 Bash、支持结构化结果的工具，以及 Claude Code 的失败回调可以触发这条链路。一次真实工具调用最多展示一条已生效的避坑经验。

## 从工具结果到建议

1. Codex 注册同步的 `PostToolUse`。Claude Code 注册 `PostToolUse` 和 `PostToolUseFailure`。成功、取消、缺少原生会话或调用 ID、超大输入、超时以及只有“失败／超时”的输出都会静默放行。
2. 一些 Codex 版本给 Bash 钩子的 `tool_response` 只有 stdout。客户端先在输出里找可辨认的报错，再从当前 Codex 会话目录内的原生 JSONL 查同一会话、同一调用的终态退出码。支持 `exec_command_end` 和 `item_completed.CommandExecution`。校验首条会话元数据，最多读取 512 KiB 的尾部。日志尚未持久化或宿主没有记录可验证退出状态时，该次调用跳过。Claude 使用宿主失败事件或结构化错误标志。
3. 部分客户端会在调用钩子之前拦下工具。Windows Codex Desktop 0.169.0-alpha.11.1 的隔离实测中，一个返回 `isError=true` 的 MCP 工具已被记为失败，宿主没有为这次失败派发 `PostToolUse`，也没有提供单独的 `PostToolUseFailure` 事件。这类失败无法即时推送。Linux Codex 0.166.0 已验证非零退出 Bash 命令、同次回调已落盘的退出码、后续模型收到建议和回执确认。
4. 去除时间戳、路径和位置，区分缺哪个模块、具体工具诊断代码、已知错误机制或有辨识度的异常消息。发送标准化结果的 SHA-256 指纹、原生调用的摘要、会话、项目和已观察的运行条件。工具命令、stdout、绝对路径都留在客户端。
5. MCP `experience_recall` 的 `mode=hook`、`surface=instant-trigger` 分支在已认证读取范围内筛选 `kind=pitfall`、`status=active`、有效期内、未删除的经验。候选的 `scope.error_signature` 可以是原错误文本或版本化指纹。缺省从 `problem` 提取。逐一匹配项目和适用条件，未知条件、负证据多于正证据及不同机制都会排除。精确命中后按已核实条件数量、置信度、置顶和重要度排序。客户端只显示完整的一条建议。整个过程无需模型或向量编码。
6. 固定项目映射取最长完整路径前缀。Windows 当前会话已核验身份、设备及工作目录的 SessionStart 回执也可提供项目。没有映射时统一 MCP 用既有设备与目录的摘要，查询该用户历史库里唯一的生效绑定或当前任务项目。没有唯一依据时仅考虑通用经验。
7. `experience_pitfall_events` 保留原生事件摘要。已匹配的 `delivery_id` 在同一事务关联 `retrieval_impressions.delivery_id`。重放同一原生调用不会再出一条建议。实际把完整 JSON 写入并刷新钩子 stdout 后，才将回执设为可确认。`experience_delivery_confirm` 核验接收人、会话、渠道和交付 ID 后把 `offered` 改为 `delivered`。尚无回执的建议不会计入实际曝光。

## 接入现有客户端

- Windows 从仓库运行现有 `scripts/windows/install-evolvmem.ps1`。复用该用户已核实的 MCP URL、`ExpectedUser`、凭据环境变量和已安装的 `decoder_python`，也可显式给出 `-DecoderPython`。安装器复制 `evolvmem/pitfall_hook.py`，更新 Codex 的钩子配置并保留其他处理器。部署独立安装包时把此 Python 文件放在安装器旁。即时钩子直接启动 Python 3.10+。当前用户的既有 EvolvMem Codex Sync 任务处理回执。
- Linux 新建本人可读的小型 JSON 配置，由原 MCP 客户端提供 `url`、`expected_user`、`token_file` 或 `token_env_var`。`token_file` 指向本人拥有、其他用户无权限的凭据文件。可以加入 `device_id`、`projects`（绝对目录映射到已核实项目名）和 `codex_root`。同一份配置可用于 Codex 和 Claude。仅复制凭据文件的路径。
- 在源码目录执行以下命令。`--receipt-timer` 注册用户级 systemd 计时器，每分钟重试已经写出的回执。共用一份配置时启用一个计时器即可。Codex 使用自己的钩子信任审阅流程。Claude 配置使用对应用户已有的设置文件。

    python3 scripts/linux/install_pitfall_hooks.py --client codex --config /absolute/path/client.json --receipt-timer
    python3 scripts/linux/install_pitfall_hooks.py --client claude --config /absolute/path/client.json

Linux 可显式传 `--settings` 选择非默认设置文件。客户端 Python 代码安装到 `~/.local/share/evolvmem/pitfall_hook.py`。Linux 与 Windows 的 Codex 处理器均设置 2 秒外层超时和 8,000 字符上下文上限。服务器按 `015_pitfall_events.sql` 迁移经验库，普通召回继续走原入口。

## 候选如何获得报错签名

实时提炼与历史回填使用同一条入库路径。属于本人的个人原生归档必须有明确项目。候选须引用实际失败工具结果这一行，系统按同一原生会话和调用标识核对失败状态，再用客户端的规则计算强签名。失败到恢复的候选同时保留恢复结果所在行，其他原有证据也继续接受审核。证据行号从 1 开始。

可绑定的原生状态包括 Codex 命令的非零退出、Codex 记录为失败且 MCP 结果明确标记错误的调用，以及 Claude 明确标记失败的工具结果。Claude 同行包含多个工具结果、候选中出现不一致的签名、会话归属不清或适用条件无法核实时，候选可按普通流程审核。触发范围使用已核实的项目、客户端和可验证条件。

自动提炼写入的签名附有原生证据、适用条件和四个正文字段的 SHA-256。再次报错时会核对这三项。审核改写正文、合并他条证据、模型提出新的适用范围时，原证据只能用于其实际证明的条目和范围。普通 MCP 提案仍可提交审核，由本人在控制台确认其与真实报错的关联。

## 隔离核验

`tests/experience_v2/test_pitfall_hook.py` 覆盖失败判定、跨系统签名、相近错误排除、项目绑定、精确输出和回执。`test_pitfall_trigger.py` 使用 Stage 5 独立测试库核对可见范围、首次观测、重复调用、休眠、已送达和未命中。

`python3 tests/experience_v2/probe_native_pitfall.py /absolute/path/codex` 在临时 Codex 配置内运行一条真实失败命令，并用本机脚本模拟模型和 MCP。核对 `native_exit_at_hook`、第二个模型请求的 `model_saw_note` 和仅一次 `experience_delivery_confirm`。探针不连接生产模型或经验库。实际业务结果以生产交付回执为准。
