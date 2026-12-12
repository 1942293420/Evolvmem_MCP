/* Current product architecture; history capture and manual experience stay separate. */
(() => {
  'use strict';
  globalThis.EvolvMemPrinciples = {
    render(policy) {
      return `<header class="page-head"><div><p class="eyebrow">EVOLVMEM / 工作原理</p><h1>从会话记录到可复用的经验</h1><p class="muted">历史保留原文，断点记录进度，四类经验帮助判断下一步。</p></div></header>
<div class="diagram-flow" role="img" aria-label="飞书登录确定当前账号，从用户知识库选择查看对象，检查有向权限后读取该用户的历史或经验">
  <div class="diagram-node"><strong>1 · 确定登录账号</strong><small>固定 8 小时登录，服务重启保留</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
  <div class="diagram-node"><strong>2 · 用户知识库</strong><small>统一选择查看对象；登录账号不变</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
  <div class="diagram-node"><strong>3 · 检查访问权限</strong><small>普通浏览逐方向授权；管理员查看为只读</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
  <div class="diagram-node"><strong>4 · 历史 / 经验</strong><small>按权限展示列表、详情和图片，成员库只读</small></div>
</div>
<p>切换到成员库后，顶部会显示成员名、可读范围和「返回我的主库」。在历史会话里，先选项目，再看会话原文或演进记忆。窄屏可以点项目名切换项目。主库和成员库共用浏览布局，编辑和审阅仍按登录账号与当前库的权限判断。</p>
<section class="panel" aria-labelledby="celestial-workflow">
  <h2 id="celestial-workflow">记忆星云如何连接经验和会话</h2>
  <p>顶部的天体帮助识别九个页面。首页星图中的亮星可以点开，背景星尘只提供视觉参照。位置和亮度不代表相关性或经验质量。</p>
  <div class="diagram-flow" role="img" aria-label="选择知识库，核对权限，读取生效经验，查看详情或追溯来源">
    <div class="diagram-node"><strong>选择知识库</strong><small>主库和成员库使用同一星图，分别核对经验和历史权限</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
    <div class="diagram-node"><strong>读取经验</strong><small>统计全部生效记录，按更新时间为最近的 1600 条绘制亮星</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
    <div class="diagram-node"><strong>聚焦分类或点开亮星</strong><small>重新核对访问权和生效状态，再读取解决办法和复用原则</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
    <div class="diagram-node"><strong>核实来源</strong><small>按原权限查看证据，切库或退出时清空星图和搜索结果</small></div>
  </div>
  <p>浏览器分开绘制背景和亮星。背景只用画面尺寸、布局和配色生成。切换分类时，亮星在原位高亮，暂停动画仍可点开详情。</p>
  <p>查看成员库时，先核对星图上方的成员名与只读范围。只有历史权限时，首页提供会话和项目入口。返回主库后重新读取自己的数据。</p>
  <p>在归属编排中，先选待整理内容，再指定目标项目。展开归属明细可查看目录、别名、子项目和已认领会话。技能库优先显示已有中文说明，原名仍可搜索。</p>
  <p>管理员在权限页分别查看成员接入、跨库授权和客户端管理。授权方向由查看人指向资料所属人，经验和历史可分别设置。</p>
  <p>收起星云可以查看当前库的召回趋势、项目和变更记录。项目入口按历史权限开放。搜索支持当前库的生效经验和跨项目会话。审阅、编辑和设备接入仍由各自的正式流程处理。</p>
</section>
<div class="principle-grid">
  <section class="panel" style="grid-column:1/-1">
    <h2>怎样接回同一个任务</h2>
    <p class="muted">模块职责</p>
    <div class="diagram-flow" role="group" aria-label="采集、续接与经验库各自保存什么">
      <div class="diagram-node"><strong>原文归档</strong><small>保存对话和工具结果，给出可回查的来源。</small></div>
      <div class="diagram-node"><strong>任务断点</strong><small>按任务编号保存已完成事项、下一步和版本。</small></div>
      <div class="diagram-node"><strong>经验库</strong><small>保存可复用的方法、适用范围和使用证据。</small></div>
    </div>
    <p class="muted">换设备或换助手时</p>
    <div class="diagram-flow" role="group" aria-label="优先找指定任务，然后核对版本与现场，再保存下一步">
      <div class="diagram-node"><strong>找到任务</strong><small>先按账号和任务编号找正式断点。没有编号时按会话和项目查找，多个候选请用户选择。</small></div>
      <span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>核对当前进度</strong><small>对照工作树和测试记录。新上传的聊天快照不会覆盖正式断点。</small></div>
      <span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>保存下一步</strong><small>保存时检查版本。另一端已更新就先读回最新内容，避免覆盖。</small></div>
    </div>
    <h3>一句话怎样找到整套要求</h3>
    <p>例如“把利润异常整理成表，缺的物流费找谁补”。系统会分别找整理报表和责任分工的经验。只要求核对时过滤写入步骤。只要求起草时可以参考消息格式，不能据此发送。</p>
    <p>问“新店取名能用中文吗”会跳过利润规则。问“TEMU 店名对不上，成本归属清楚，还能核算吗”则核对费用归属。只想改心跳图标的颜色时，不提示客户端升级验收步骤。</p>
    <div class="diagram-flow" role="group" aria-label="识别本次要求，检索适用经验，核对权限后提供不同步骤">
      <div class="diagram-node"><strong>理解这次要做什么</strong><small>识别业务对象、操作和限制，保留“先别发”等明确要求。</small></div>
      <span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>查找适用经验</strong><small>按项目和阅读权限筛选。店铺归属核算、客户端升级验收等专属做法，还要核对标题中的平台或产品。</small></div>
      <span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>提示不同步骤</strong><small>优先为每项操作找直接的做法。内部底稿和发群附件分别核对。执行前仍要确认授权和当前数据。</small></div>
    </div>
    <h3>纠正怎样变成个人习惯</h3>
    <div class="diagram-flow" role="group" aria-label="核对用户原话，跨会话比对，等待本人确认">
      <div class="diagram-node"><strong>保留一次观察</strong><small>只看本人原话。区分“做完以后”的先后顺序和“每次都要”的长期要求。</small></div>
      <span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>检查独立来源</strong><small>同一项目至少两个独立会话提出一致要求，才生成待确认候选。</small></div>
      <span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>本人确认后生效</strong><small>在进化工坊核对前后文。确认后再次提示时保留适用项目和例外。撤回后证据不足的候选不能继续确认。</small></div>
    </div>
    <p>项目不清楚时，只有当前完整归档与有效项目唯一对应才会纳入观察。原会话的项目保持不变。个人习惯只自动提醒本人，未绑定项目时只自动提醒全局习惯。点名业务时，可查阅本人手工保存的项目规则，提示会标明适用项目，执行前仍需核对。跨平台查费用分工时，标题和规则都要明确列出这两个平台。只问签收进度时跳过费用提示。</p>
    <h3>什么结果能改变推荐</h3>
    <p>助手说自己用了某条经验，可以记录为自报采用。只有能核对的成功或失败才改变评分。一次纠正先留作观察，重复出现再按范围提炼习惯。</p>
    <svg viewBox="0 0 392 318" role="img" aria-label="结果核验活动图。有回执且能验证采用和成败时按会话计分，否则保留记录等待证据" style="display:block;width:100%;max-width:490px;margin:12px auto;color:var(--brand,var(--accent));font-size:14px;text-anchor:middle">
      <defs><marker id="em-result-tip" markerWidth="7" markerHeight="7" refX="6" refY="3" orient="auto"><path d="M0 0L6 3L0 6Z" fill="currentColor"/></marker></defs>
      <circle cx="196" cy="10" r="6" fill="currentColor"/>
      <g fill="var(--brand-soft,var(--soft))" stroke="currentColor" stroke-width="1.3">
        <rect x="90" y="33" width="212" height="34" rx="9"/>
        <path d="M196 91L219 108L196 125L173 108Z"/>
        <rect x="8" y="157" width="166" height="59" rx="9"/>
        <rect x="218" y="157" width="166" height="59" rx="9"/>
        <path d="M196 239L212 251L196 263L180 251Z"/>
      </g>
      <g fill="none" stroke="currentColor" stroke-width="1.5" marker-end="url(#em-result-tip)">
        <path d="M196 16V32"/><path d="M196 67V90"/>
        <path d="M173 108H91V156"/><path d="M219 108H301V156"/>
        <path d="M91 216V251H179"/><path d="M301 216V251H213"/><path d="M196 263V287"/>
      </g>
      <g fill="currentColor">
        <text x="196" y="55">核对交付、采用和结果</text>
        <text x="132" y="99">[可核验]</text><text x="260" y="99">[有缺项]</text>
        <text x="91" y="182" font-weight="bold">按会话计分</text><text x="91" y="202">更新后续推荐</text>
        <text x="301" y="182" font-weight="bold">保留已有记录</text><text x="301" y="202">等待补充证据</text>
        <circle cx="196" cy="298" r="6"/>
      </g>
      <circle cx="196" cy="298" r="10" fill="none" stroke="currentColor" stroke-width="2"/>
    </svg>
    <h3>操作流程怎样形成与共享</h3>
    <div class="diagram-flow" role="group" aria-label="从有序成功记录生成私人流程，经本人确认后按人共享">
      <div class="diagram-node"><strong>重复验证</strong><small>最近 90 天，同一项目至少两次独立会话，按相同顺序成功使用多条操作经验。</small></div>
      <span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>生成私人草稿</strong><small>在进化工坊查看步骤和 Skill 文件。来源冲突或证据不足就不生成。默认不共享，也不执行。</small></div>
      <span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>本人逐人确认</strong><small>只能选已有经验阅读权的成员。撤回、权限失效或来源版本变化后，原共享无法再读取。</small></div>
    </div>
    <p class="muted">共享前请检查步骤中的业务信息。撤回会阻止后续访问，无法收回对方已保存的副本。</p>
  </section>
  <section class="panel" style="grid-column:1/-1"><h2>历史</h2><ol><li><b>项目摘要：</b>项目用途、环境与必要信息。</li><li><b>简短历史：</b>按时间查看做过的事项。</li><li><b>事项详情：</b>用户的问题、AI 的回答、解决方法和结果。</li></ol><p class="muted">未归属会话先按块保存。缺失原文会明确显示；图片只有能读取时才展示。删除进入回收站，原始资料保留。</p>
    <h3>原文阅读与跨项目语义检索</h3><p>选择用户库后默认支持跨所有业务项目/文件夹快速搜索（也可切回仅搜当前项目）：后端结合常驻 768 维 BGE 语义向量 HNSW 召回与索引关键词混搜（RRF 融合，忘记项目名也能直接按意思找回历史对话，并标注所属业务项目与命中方式），向量服务不可用时自动降级关键词检索。日期筛选按北京时间的会话最近记录日，包含起止日；打开匹配项后仍可读取完整会话。消息按真实角色显示，保留段落与代码；系统注入默认折叠，可展开核对原文。有经验阅读权限时，会话列表显示本会话的经验召回与采纳标记（支持一键只看有召回会话）；打开会话时直接定位到最新消息。往上翻到顶部可以加载更早的消息，点「回到最新」可返回最后一条。标题下保留一行导航条（支持「上一处 / 下一处」跳转、「只看召回对照」以及右侧「召回目录」抽屉）。每次调用 EvolvMem 都会按时间穿插到用户提问与助手回答之间，同轮命中的经验合并展示其实际召回内容（解决办法、可复用经验、顺位与匹配度）、采纳结果与原地校准按钮。长对话分批加载并显示已读数量，读取失败保留已显示内容。宽屏上列表与正文分别滚动。</p>
    <div class="diagram-flow" role="img" aria-label="选择有权访问的用户库和跨项目语义搜索范围，先显示最新消息，向上翻页查看更早的原文，通过紧凑导航条、只看召回对照与时间线穿插卡核对实际召回内容与采纳结果；文件夹回收前确认名称和影响数量">
      <div class="diagram-node"><strong>跨项目语义检索</strong><small>默认全项目 768 维 HNSW 向量 + 关键词混搜，支持日期与有召回筛选</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>对照召回原文</strong><small>先看最新消息，向上查阅历史。提问与回答之间显示相关召回记录</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>导航与原地校准</strong><small>上一处/下一处、只看召回对照、召回目录抽屉与原地校准</small></div>
    </div><p class="muted">标题清理、正文排版与经验召回标记只改变展示，不改写归档内容；仅对具备经验阅读权限的访问者展示授权范围内的召回记录。来源信息展示真实归档指针与时间，不把未提供的评分包装成已核验结果。</p>
    <h3>Codex 分支和图片怎样显示</h3><div class="diagram-flow" role="img" aria-label="核对会话来源，读取用户提问，打开有权查看的图片">
      <div class="diagram-node"><strong>识别分支</strong><small>按 Codex 的父会话记录关联手动分支，普通列表隐藏后台子代理</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>阅读提问</strong><small>用实际问题作标题，在分支中查看新增消息</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>查看图片</strong><small>核对知识库权限，从这条消息的归档读取原图</small></div>
    </div>
    <h3>经验怎样计入曝光</h3><div class="diagram-flow" role="img" aria-label="L0 常驻置顶铁律，L1 根据任务筛选简短线索，L2 按需展开并核对交付回执">
      <div class="diagram-node"><strong>L0 导航与常驻铁律</strong><small>会话启动注入连接坐标、断点指针、分类计数，以及受条数与字符上限保护的置顶核心铁律（不产生无效曝光）</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>L1 极简线索与门控</strong><small>根据当前提问、上下文和报错检索。按项目、任务和冷却时间过滤，限制单次和会话内的提示数量。</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>L2 按需展开与回执</strong><small>AI 调 experience_get 或主动检索获取完整口径，按交付回执确认并纳入漏斗</small></div></div>
    <h3>怎样从 Codex 查看采纳的规则</h3>
    <div class="diagram-flow" role="img" aria-label="从聊天中的规则链接进入已授权的经验库，按编号阅读经验原文">
      <div class="diagram-node"><strong>查看本轮提示</strong><small>启用提示后，同一条经验只算一次。点击已采纳的规则名称。</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>核对阅读权限</strong><small>登录后按规则所属的知识库检查权限。分享链接不会授予访问权。</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>阅读经验原文</strong><small>按编号直接打开当前版本的问题、解决办法和可复用经验。关闭后可继续浏览经验库。</small></div>
    </div>
    <h3>经验送出后，怎样判断有没有用</h3>
    <div class="diagram-flow" role="img" aria-label="确认经验交付、通过四层依据核对实际使用、保存结果并在历史会话、经验库与进化工坊汇总展示">
      <div class="diagram-node"><strong>找到这次交付</strong><small>按收件人、会话和交付 ID 定位，一键跳入历史对话并聚焦到当时召回位置</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>核对实际使用</strong><small>分开看助手自报、操作结果和用户确认。多次操作共用一个返回结果时，无法核实的记录保留为未知。</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>多处汇总与原地校准</strong><small>进化工坊先看全部投递的证据覆盖率，再对比新会话与历史回填的已核实样本。可从排行或历史会话核对每次交付并校准。</small></div></div>
    <h3>在 Windows 连接中心检查 Agent</h3>
    <p class="muted">连接中心和星图顶栏使用浅金色星云。浅色工作区使用墨蓝金色星云。Windows 托盘图标跟随任务栏配色，右下角的圆点表示运行状态。</p>
    <div class="diagram-flow" role="img" aria-label="检查服务端、区分同步状态、筛选待处理项、确认配置后复查">
      <div class="diagram-node"><strong>检查服务端</strong><small>刷新连接，查看响应耗时和服务端返回的记忆、会话数量</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>核对同步</strong><small>查看最近同步与心跳。同步暂停时，服务端仍可能在线</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>筛选待处理项</strong><small>点开应用，查看直连或代理、进程和 Hooks。服务端未通过验证时，已接入的应用仍需复查</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>确认后再配置</strong><small>核对目标应用并确认。提示待重启时，重启对应应用后刷新连接</small></div>
    </div>
    <p class="muted">“已连接”综合服务端探测和本机接入状态。要确认某个 Agent 能否实际召回记忆，请在该应用里发起一次查询。</p>
    <h3>Windows 上的 Codex 如何调用记忆</h3>
    <div class="diagram-flow" role="img" aria-label="客户端维护命令，Codex 核对信任，PowerShell 启动程序，按事件返回结果">
      <div class="diagram-node"><strong>维护命令</strong><small>客户端每分钟检查一次，配置相同时跳过写入</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>核对信任</strong><small>命令变更后，逐项核对程序路径和动作，再更新信任记录</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>启动程序</strong><small>PowerShell 用 <code>&amp;</code> 调用带引号的路径，保留空格和特殊字符</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>检查结果</strong><small>分别查看会话启动、提问、工具调用和回复结束时的 Hook 执行结果</small></div>
    </div>
    <p class="muted">聊天能正常回复时，自动召回仍可能失败。后台同步和对话中的 Hook 各自运行，需要分开核验。</p>
    <h3>从客户端召回到实际效果</h3>
    <p>启动会话时先给目录、任务入口和限量置顶规则。提问或工具报错时，再按权限、项目和当前动作筛选经验。只读核查、暂缓写入或暂不发送的要求会影响自动提示。命中后先给线索，正文按需展开。手动检索仍能查找有权阅读的其他经验。</p>
    <div class="diagram-flow" role="img" aria-label="召回实效的五个阶段">
      <div class="diagram-node"><strong>检索命中</strong><small>按问题、实际做法和本次限制筛选</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>核对交付</strong><small>客户端完整写出后回执，缺回执单列</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>归因核验</strong><small>按回执找到当轮答复，核对后续操作或反馈</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>实际采纳</strong><small>有依据确认 AI 使用了经验</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>真正帮到</strong><small>已采纳并取得成功结果</small></div>
    </div>
    <p>问“进价没变，日价表还要再记一笔吗”时，系统会查找适用的取价规则。加上“今天先别登记”后，会过滤需要写入的做法。问“从聊天里提取采购成本”时，也会避开计算模型开销的建议。提示只提供参考，实际操作仍以本次授权为准。</p>
    <p>Codex 有时会先记下提示，再记下提问。遇到这种情况，系统会在紧接着的问答里核对经验编号和投递编号。只有唯一匹配的原生提示才能用于关联。用户引用的文字、重复的回执都不能代替这项核对。答复已结束，但找不到操作结果或用户反馈时，效果仍然未知。</p>
    <p>在控制台的<a href="/#recall-analytics">召回实效</a>页，可切换查看自己的 AI 收到的经验和本库经验的使用情况，并通过「三层披露与召回系数动态调参」面板实时调整 L0 置顶上限以及各 L1/MCP 通道的向量/词匹配阈值、冷却与单会话上限（保存即生效，客户端随心跳同步）；全站所有项目下拉选择器（召回实效、经验库筛选、手工经验与个人习惯归属、项目管理上下级、归属设置抽屉、常驻手册与回填范围）均统一采用支持中文输入法与键盘导航的可搜索组合框，避免项目众多时难以定位或手打别名导致项目分裂。点击任一漏斗阶段、脚注、KPI 卡片或核验来源，即可进入全宽页内阶段明细表，明细表顶栏直接嵌入五阶段可视化漏斗卡片、脚注芯片与核验来源芯片，单击即可切换，无需返回总览；还可按客户端、通道筛选及搜索明细，返回时恢复总览。阶段明细或总览可打开居中宽屏双栏的单次召回五步全链路弹窗，对照经验、回执和有权读取的对话摘录，校准后关闭弹窗即返回原列表；全程不使用侧边抽屉。历史未回执单列，各项比率均可核对分子和分母。</p>
    <h3>可信反馈怎样影响主动推荐</h3>
    <div class="diagram-flow" role="img" aria-label="可核验的采用结果按会话计分，更新置信度与稳定度，达到条件暂停推荐，本人可检索并唤醒">
      <div class="diagram-node"><strong>核对结果</strong><small>结果有归档证据或本人校准才计分，每个会话最多一票。助手自报采用和语义复核单独保留</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>更新分数</strong><small>置信度为（成功数＋1）÷（成功数＋失败数＋2）。稳定度自最近一次可信交付起每 90 天减半。</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>休眠与唤醒</strong><small>至少三个会话有可信结果且稳定度低于 45% 才自动休眠，置顶条目豁免。本人可在经验库搜索休眠经验，唤醒后重新计分。</small></div>
    </div>
    <h3>候选入库的自动准入与人工介入</h3><p>增量提取和历史回填分别使用已启用的范围和处理限额，各账号的扫描水位线、回填游标、审阅箱与经验库严格按 <code>owner_id</code> 隔离（超限大归档单独落入 <code>deferred_size</code> 检查点，不阻塞常规会话水位推进）；历史浏览块、项目与消息同时经后台增量补写 768 维向量并自动清理超期未完成分片与过期幂等日志。上游提取先剥离客户端样板噪音、保留报错头尾 Traceback 并跳过纯工具手滑，输出字段留足含路径/命令的完整句余量（L0 上限 180/400/220 字，避免硬截断成残句误杀）；候选经验再依次通过 L0 硬规则（完整闭环句、真实证据、拦截残句/空壳占位词/客户端噪音）、L1 语义去重、L2 正向污染审核＋去路径化盲测（禁因默认目录/常规运维套路误当私有口径，且对理由与结论自相矛盾的 L2 判决自动升级复核/纠偏，提炼与 L3 终审模型分离）与 L3 冲突归并四道闸门（退役条目同步清理查询变体，保持检索精准高速）。在开启自动准入的分类下，仅<strong>L3 置信度 ≥ 0.90</strong> 且非细化分裂（<code>refines</code>）、非置顶/高重要度的常规条目自动入库或合并；其余条目及切回人工闸门的分类统一进入对应本人审阅箱待确认。</p>
    <p>启用日报后，系统按计划向已绑定的飞书 <code>open_id</code> 分别私聊发送待审经验日报，附带直达审阅箱的链接；审阅箱卡片直接展示 AI 置信度，并支持「全选本页」后一键批量通过或驳回。已入库条目继续依靠实际召回后的不适用/失败反馈与自动休眠闭环持续淘汰低效经验。</p>
    <p>在进化工坊的「经验召回与实际效果排行」和经验库列表中，可按经验汇总查看交付、采用、成功/失败、不适用与未知次数；打开「曝光与采用记录」后，可按单条经验或状态筛选、查看反馈说明、一键跳转到当时历史会话、人工校准或触发 AI 语义复核。</p>
    <h3>常驻手册怎样发布</h3>
    <div class="diagram-flow" role="img" aria-label="按本人项目筛选来源、预览变更、由本人确认发布">
      <div class="diagram-node"><strong>选取来源</strong><small>本项目已生效的个人习惯，以及在不同会话反复验证成功的经验</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>核对草稿和差异</strong><small>预览受管段的增删及来源，最多 1,500 tokens</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>本人确认发布</strong><small>写入所选 Linux 项目的 AGENTS.md 或 CLAUDE.md，保留手写内容，记录发布版本</small></div></div>
    <h3>工具报错时怎样提醒</h3>
    <div class="diagram-flow" role="img" aria-label="核对工具失败、按报错和适用条件匹配、最多发送一条">
      <div class="diagram-node"><strong>核实失败</strong><small>从一次工具调用取得失败证据，提取可识别的错误特征</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>筛选与自动绑定</strong><small>核对阅读权限、项目、环境与报错特征，并按规则自动绑定同类报错记录</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>最多提醒一条</strong><small>匹配充分才发出，实际交付后按回执记录曝光</small></div></div>
    <h3>效果面板的数字从哪里来</h3>
    <p>“返工观察”比较前后两个 15 天的新会话。每条规则或同类报错在一个会话内只计一次。重复次数除以本期观察总数得到重复比例。分母为零时显示样本不足。比较时还要看任务是否相似、采集是否完整，以及用户是否确认结果。</p>
    <p>进化工坊按新会话、历史回填分别统计最近 30 天的数据。证据覆盖率按全部投递计算，采用率只看能核实采用情况的投递。近 7 天实时观测与归档记录分开显示。展开面板下方的明细可核对客户端、模型、数据来源和计算方法。展示内容包括重复纠正率、重复踩坑率、注入使用率、单条入库的 token 成本和模型通过率。</p>
    <p>本人可以把全部类别切到人工审核。恢复按规则评估后，从人工档重新累计晋升所需的新增样本。</p>
    <h3>桌面会话如何保存</h3><p>Codex、DSH、Kimi Code 与 Antigravity 在本机保存原文，后台定时上传；其中各 Agent 可通过本机安全代理（<code>evolvmem-bootstrap mcp-proxy --agent &lt;name&gt;</code>）免明文 Token 接入 MCP 工具与经验召回，Antigravity 与 Codex 并配有生命周期钩子自动注入会话上下文。新同事只需从控制台下载 <code>EvolvMem-Setup.exe</code> 并双击运行，发起设备码请求后在浏览器已登录的控制台点击「允许」，安装程序即自动换取设备专属 Token、拉取签名客户端并完成写配置、Credential Manager 凭据、开机自启、桌面与开始菜单快捷方式以及 Antigravity MCP/钩子/规则写入和自检，重启即可使用（亦支持 <code>evolvmem-agent.exe install --token-stdin</code>、<code>setup-agent &lt;antigravity|codex|claude|dsh|kimi|all&gt;</code> 与 <code>uninstall</code>）。启用增量归档的会话从服务器已确认的位置续传。Windows 客户端通过 GUI 托盘启动器（<code>evolvmem-tray.exe --ensure-daemon</code>）静默拉起并守护后台进程，点击托盘图标或桌面快捷方式可打开连接与各 Agent MCP 状态监控窗口（支持服务端实时探测、逐行一键接入/修复 Antigravity/Codex/Claude Code/DSH/Kimi Code、一键接入全部、立即同步与暂停/恢复），避免计划任务弹出控制台或终端窗口，并在升级后自动同步根目录启动器、自动重启托盘图标、自动清理过期旧版本目录及修复旧版守护任务。服务器按内容复用数据块，压缩并加密保存，核对完整长度和摘要后登记版本。断网后从已确认位置恢复；旧队列重试若遇项目归属或序号变化导致的元数据冲突，先经服务器按目标内容摘要只读核验是否已完整归档并支持项目/序号对账，确认落盘后才清理本地待传文件，避免误报积压。历史页按需加载消息和图片，本人可按版本导出原始记录，其中保留工具调用和返回。</p>
    <div class="diagram-flow" role="img" aria-label="桌面聊天先落盘，本机加密保存待传内容，后台上传并核对完整归档回执，再按需整理项目历史；自动整理暂停不影响原文上传">
      <div class="diagram-node"><strong>聊天落盘</strong><small>Codex / DSH / Antigravity 原生会话</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>本机待传</strong><small>加密保存，失败后继续补传</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>确认已归档</strong><small>核对服务器回执与完整内容</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>读取最新聊天</strong><small>按项目查最近会话，核对归档版本，读取末尾原文</small></div>
    </div><p class="muted">能读取记忆不代表聊天已同步。后台任务被禁用、上传失败或来源格式不支持时，应分别显示原因。AI 自动整理暂停不影响原文上传；明确要求“记住”的经验单独保存。</p>
    <h3>任务续接核验</h3><p>切换会话前，保存 DSH 完整原生会话，并核对项目摘要是否包含该来源。需要整理时，由本人明确授权仅处理这份原文和指定项目；核验只读取现有证据，缺项时显示原因。全局后台暂停与历史积压不受影响。</p>
    <div class="diagram-flow" role="img" aria-label="确认当前原文完整归档，核对已完成的项目历史来源，再确认当前摘要包含该来源；缺项或暂停时停止续接">
      <div class="diagram-node"><strong>当前原文</strong><small>完整原生归档与所属项目</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>项目历史</strong><small>仅本份原文获授权，整理已完成</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>摘要核验</strong><small>包含该来源后才可续接</small></div>
    </div>
  </section>
  <section class="panel"><h2>经验</h2><ol><li><b>前端经验：</b>界面、交互与页面开发中的做法。</li><li><b>业务经验：</b>业务规则、流程与计算中的做法。</li><li><b>系统环境经验：</b>部署、运行环境与服务配置中的做法。</li><li><b>数据经验：</b>字段口径、清洗去重和跨表核对中的做法。</li></ol><p>每条填写<b>问题、解决办法、可复用经验</b>，并可通过可搜索项目组合框指定所属项目或留空为全局通用。你可以在网页新增和编辑，也可以在会话中明确要求助手记住一条，再到网页按项目或分类查看和维护。</p><p class="muted">会话中的明确指令由助手判断后逐条写入。旧提取稿保留，自动提取范围以当前策略为准。</p>
    <div class="diagram-flow" role="img" aria-label="通过网页或当前会话的明确记忆指令，选择分类与适用项目（支持搜索或全局通用），保存问题、解决办法和可复用经验。本人可管理，其他用户按授权阅读">
      <div class="diagram-node"><strong>选择分类与项目</strong><small>四类经验＋可搜索项目归属（留空全局通用）</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>整理一条经验</strong><small>网页新增或编辑，或在会话中明确要求记住</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>保存和维护</strong><small>正文、项目归属和向量一同保存；失败保留输入，他人按授权只读</small></div>
    </div>
    <h3>候选经验怎样审阅</h3><div class="diagram-flow" role="img" aria-label="关键片段去噪与四道严格闸门校验、独立强裁判防污染、审阅箱确认与反馈闭环">
      <div class="diagram-node"><strong>1 · 片段去噪与 L0 硬拦截</strong><small>先剥离客户端噪音、保留报错尾部 Traceback 并过滤纯工具手滑；L0 上限放宽至 180/400/220 字避免含路径好经验被截断误杀，同时精准拦截真残句、空壳占位词、客户端噪音与无根因自述。</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>2 · L1/L2/L3 独立强裁判终审</strong><small>L1 语义去重；L2 执行正向污染审核＋去路径化盲测（剥离路径与常规运维套路防常识绕过，并自动识别/升级复核理由与 verdict 冲突的自相矛盾判决）；L3 由独立推理裁判把同机制归并，细化（refines）不自动裂变新条。</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>3 · 审阅箱确认 / 条件放行</strong><small>人工闸门分类、refines 细化、置信度 &lt; 0.90 或置顶/高重要度条目进入各自审阅箱（每日 09:00 飞书私聊日报并支持批量处理）；校准达标分类才按规则自动入库。</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>4 · 反馈闭环校准</strong><small>写入后保留每条来源，并依靠实际召回后的采纳/不适用/成败反馈自动调节置信度与休眠状态。</small></div>
    </div>
    <h3>查找经验</h3><p>经验入库时会同步预生成多种口语/故障场景问法并建立双索引；网页经验库支持按可搜索项目下拉（含「全部项目」「全局通用（未限项目）」与各项目条数）、分类、来源与状态联合筛选，检索在获授权的完整经验库中融合原文、预生成问法的关键词与 1024 维语义相似度，采用主语义门槛、第一名明显领先放行与同项目经验加权排序。先核对适用范围和得分，再合并结果；向量服务暂不可用时仍可查关键词。</p>
    <div class="diagram-flow" role="img" aria-label="选择获授权的经验库和可搜索项目范围，输入关键词或问题，合并原文和语义结果，再按分类展示">
      <div class="diagram-node"><strong>确定经验库与项目</strong><small>按用户授权与可搜索项目下拉框限定范围</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>关键词＋语义</strong><small>匹配原文并查找相似问题</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>浏览搜索结果</strong><small>按分类与项目查看，切换条目时列表保留原位</small></div>
    </div>
  </section>
  <section class="panel"><h2>用户与交叉访问</h2><p>通过总控台飞书准入但尚未分配内部账号的同事，可在拦截页填写期望账号 ID 与说明提交注册申请（并自动通知管理员）；管理员在「权限与底座 → 成员与跨库授权」一键审批通过后，系统自动创建内部账号、隔离的 PG 个人历史库并写入默认权限，申请页自动轮询恢复后即可直接进入。</p><div class="diagram-flow" role="img" aria-label="总控台放行后未建号成员提交注册申请，管理员审批通过后自动建号建库并直接进入"><div class="diagram-node"><strong>1 · 总控台放行</strong><small>飞书准入已通过，但无内部账号</small></div><span class="diagram-arrow" aria-hidden="true">→</span><div class="diagram-node"><strong>2 · 提交注册申请</strong><small>填写期望账号 ID 与申请说明</small></div><span class="diagram-arrow" aria-hidden="true">→</span><div class="diagram-node"><strong>3 · 管理员一键通过</strong><small>自动建号、建个人 PG 历史库并记录审计</small></div><span class="diagram-arrow" aria-hidden="true">→</span><div class="diagram-node"><strong>4 · 自动进入工作台</strong><small>前端 5 秒状态核对自动放行</small></div></div><p>A → B 和 B → A 是两个设置；历史与经验也分别授权。默认只可读取自己的知识。</p><p class="muted">普通浏览包括管理员也遵循授权。“用户知识库”是选择查看对象的统一入口。自己的资料可正常管理；查看其他用户时为只读，不能替他人新增、编辑或删除经验。停用用户后，后续读取会被拒绝。</p></section>
  <section class="panel"><h2>Skill 库</h2><p>管理员可以联合用途分类、关键词与来源筛选 Skill，以宫格卡片浏览中文说明，并展开查看原始文件。分类数量随搜索和来源更新，一项 Skill 可归入多个用途。分类和中文说明独立保存；原文更新后需重新核对，尚未分类的条目仍保留在“待分类”中。</p>
    <div class="diagram-flow" role="img" aria-label="官方来源定时更新 EvolvMem，Windows Skill 单向同步到 EvolvMem 和集成平台">
      <div class="diagram-node"><strong>官方 / Windows</strong><small>分别定时读取来源</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>EvolvMem Skill 库</strong><small>保留原文＋独立中文说明</small></div><span class="diagram-arrow" aria-hidden="true">→</span>
      <div class="diagram-node"><strong>集成平台</strong><small>只接收 Windows 版本及展示说明</small></div>
    </div>
  </section>
  <section class="panel"><h2>当前运行范围</h2><p>旧项目库与旧资料整理入口${policy.legacy_web_enabled === false ? '已关闭' : '状态以当前策略为准'}；AI 自动整理${policy.ai_processing_enabled === false ? '已暂停' : '状态以当前策略为准'}。</p><p class="muted">自动提取状态以策略为准：增量处理与历史回填分别按授权范围和预算运行，新会话按增量水印与限额滚动扫描并追踪未结案会话，历史回填对连续失败归档隔离死信并推进游标。并行任务续接校验工作流版本号防覆盖。原文上传、项目归档与经验提取各自独立，原数据库和历史提取稿完整保留。</p></section>
</div>`;
    }
  };
})();
