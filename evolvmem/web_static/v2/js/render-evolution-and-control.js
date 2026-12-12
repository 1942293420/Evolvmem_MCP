/* EvolvMem Web Console v2 — Views: Evolution Workshop (Offline), Skill Grid -> Detail, Control & DR */
(function (root) {
  const E = (root.EvolvMemV2 = root.EvolvMemV2 || {});
  E.views = E.views || {};
  const esc = E.esc;

  E.matchPostToolUse = function (rawText) {
    const t = String(rawText || "").toLowerCase();
    if (t.indexOf("os error 206") >= 0 || t.indexOf("too long") >= 0) {
      return { sig: "win_cmd_len_overflow_206", note: E.state.experiences.find(function (x) { return x.id === "exp-01j9win206pitfall"; }) };
    }
    if (t.indexOf("role") >= 0 && (t.indexOf("does not exist") >= 0 || t.indexOf("rls") >= 0 || t.indexOf("55435") >= 0)) {
      return { sig: "pg_restore_missing_rls_role", note: E.state.experiences[0] };
    }
    if (t.indexOf("cors") >= 0 || t.indexOf("type=module") >= 0) {
      return { sig: "file_proto_esm_cors", note: E.state.experiences.find(function (x) { return x.id === "exp-01j9frontendvite09"; }) };
    }
    return { sig: t.trim() ? "unmatched_generic_error" : "empty_input", note: null };
  };

  E.views.evolution = function () {
    const s = E.state;
    const w = E.canWrite();
    const head = `
      <div class="page-head">
        <div class="page-head-left">
          <h1>进化工坊</h1>
          <div class="subtabs" role="tablist">
            <button type="button" class="subtab ${s.evoSubtab === "metrics" ? "active" : ""}" data-act="evo-subtab" data-sub="metrics">效果与自动晋升</button>
            <button type="button" class="subtab ${s.evoSubtab === "handbook" ? "active" : ""}" data-act="evo-subtab" data-sub="handbook">常驻手册与习惯</button>
            <button type="button" class="subtab ${s.evoSubtab === "errors" ? "active" : ""}" data-act="evo-subtab" data-sub="errors">报错避坑演练</button>
          </div>
        </div>
      </div>
      ${!w ? `<div class="banner banner-warn">当前为他人授权只读视角，已禁用晋升、休眠与手册发布操作。</div>` : ""}`;

    if (s.evoSubtab === "handbook") {
      const selBlocks = s.handbookBlocks.filter(function (b) { return b.selected; });
      const totalTokens = selBlocks.reduce(function (acc, b) { return acc + b.tokens; }, 0);
      const overLimit = totalTokens > 1500;
      const pct = Math.min(100, Math.round((totalTokens / 1500) * 100));
      return `${head}<div class="stage-scroll">
        <div class="grid-asymmetric">
          <section class="panel">
            <div class="panel-head">
              <h2>常驻手册发布器</h2>
              <select id="hb-target" ${w ? "" : "disabled"}>
                <option value="AGENTS.md" ${s.handbookTarget === "AGENTS.md" ? "selected" : ""}>AGENTS.md 受控区段</option>
                <option value="CLAUDE.md" ${s.handbookTarget === "CLAUDE.md" ? "selected" : ""}>CLAUDE.md 受控区段</option>
              </select>
            </div>
            <div>
              <div style="display:flex;justify-content:space-between;font-size:13px;margin-bottom:6px">
                <span>预算上限 1,500 tokens</span>
                <b style="color:${overLimit ? "var(--danger)" : "var(--ok)"}">${totalTokens} / 1,500 tok ${overLimit ? "（超限）" : "（合规）"}</b>
              </div>
              <div class="funnel-track"><div class="funnel-fill" style="width:${pct}%;background:${overLimit ? "var(--danger)" : "var(--ok)"}"></div></div>
            </div>
            <div style="display:flex;flex-direction:column;gap:8px">
              ${s.handbookBlocks.map(function (b) {
                return `<label style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 13px;border-radius:10px;background:var(--bg-subtle);border:1px solid var(--line);cursor:pointer">
                  <span style="display:flex;align-items:center;gap:10px"><input type="checkbox" class="hb-chk" data-id="${esc(b.id)}" ${b.selected ? "checked" : ""} ${w ? "" : "disabled"} /> <b>${esc(b.title)}</b></span>
                  <span class="badge mono">${b.tokens} tok</span>
                </label>`;
              }).join("")}
            </div>
            <div class="l3-bar">
              <span class="muted" style="font-size:12.6px">已发布 ${s.handbookPublishedCount} 次</span>
              <div style="display:flex;gap:8px;flex-wrap:wrap">
                <button type="button" class="btn btn-sm" data-act="open-handbook-l3">预览源码 (L3)</button>
                <button type="button" class="btn btn-primary" data-act="publish-handbook" ${!w || overLimit || !selBlocks.length ? "disabled" : ""}>确认发布至 ${esc(s.handbookTarget)}</button>
              </div>
            </div>
          </section>

          <section class="panel">
            <div class="panel-head"><h2>个人习惯候选池</h2></div>
            ${s.habits.map(function (h) {
              const stCls = h.status === "active" ? "badge-ok" : h.status === "dismissed" ? "badge-danger" : "badge-warn";
              const stTxt = h.status === "active" ? "已生效" : h.status === "dismissed" ? "已忽略" : "待确认";
              return `<div class="callout-box" style="display:flex;flex-direction:column;gap:8px">
                <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
                  <span class="badge">${esc(h.category)} · ${h.occurrences} 次</span>
                  <span class="badge ${stCls}">${stTxt}</span>
                </div>
                <div style="font-size:14px">${esc(h.text)}</div>
                ${h.status === "candidate" ? `<div style="display:flex;gap:8px">
                  <button type="button" class="btn btn-ok btn-sm" data-act="habit-confirm" data-id="${esc(h.id)}" ${w ? "" : "disabled"}>采纳为习惯</button>
                  <button type="button" class="btn btn-sm" data-act="habit-dismiss" data-id="${esc(h.id)}" ${w ? "" : "disabled"}>忽略</button>
                </div>` : ""}
              </div>`;
            }).join("")}
          </section>
        </div></div>`;
    }

    if (s.evoSubtab === "errors") {
      const matchRes = E.matchPostToolUse(s.errorInput);
      return `${head}<div class="stage-scroll">
        <section class="panel" style="max-width:920px">
          <div class="panel-head">
            <h2>工具报错即时避坑演练</h2>
            <span class="badge badge-evolve">单次限推 1 条</span>
          </div>
          <div class="tag-row">
            <button type="button" class="btn btn-sm" data-act="err-preset" data-text="error: failed to run custom command: os error 206 filename or extension too long">示例：Windows 206</button>
            <button type="button" class="btn btn-sm" data-act="err-preset" data-text='ERROR: role "evolvmem_control_owner" does not exist in RLS policy on 55435'>示例：灾备缺失角色</button>
            <button type="button" class="btn btn-sm" data-act="err-preset" data-text="Blocked by CORS policy: script type=module on file://">示例：离线 CORS</button>
          </div>
          <textarea id="err-tester-input" rows="3" style="width:100%" placeholder="粘贴终端或工具报错信息…">${esc(s.errorInput)}</textarea>
          ${matchRes.note ? `
            <div class="callout-box" style="border-color:var(--ok-border);border-left-color:var(--ok);background:var(--ok-soft)">
              <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">
                <span class="badge badge-ok">命中 1 条专属避坑经验</span>
                <b>${esc(matchRes.note.category)}</b>
              </div>
              <div style="font-size:15px">${esc(matchRes.note.solution)}</div>
            </div>` : `<div class="banner banner-info">未匹配到高置信专属避坑经验，自动静默跳过。</div>`}
          <div class="l3-bar">
            <button type="button" class="btn btn-sm" data-act="open-errsig-l3">查看报错签名详情 (L3)</button>
          </div>
        </section></div>`;
    }

    const belowThresh = s.experiences.filter(function (x) { return x.status !== "retired" && x.stability < s.dormantSlider; });
    const modeLabel = { review: "人工审核", partial: "部分自动", auto: "自动处理" };
    return `${head}<div class="stage-scroll">
      <section class="panel">
        <div class="panel-head">
          <h2>双轨进化效果对照</h2>
          <button type="button" class="btn btn-sm" data-act="open-impressions-l3">查看曝光归因 (L3)</button>
        </div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>核心效果指标</th><th>新会话实时轨道</th><th>旧聊天回填轨道</th><th>健康达标线</th></tr></thead>
            <tbody>
              <tr><td><b>重复纠正率</b></td><td>6.2% <span class="badge badge-ok">持续下降</span></td><td>9.4%</td><td>&lt; 12%</td></tr>
              <tr><td><b>重复踩坑率</b></td><td>4.8%</td><td>7.9%</td><td>&lt; 10%</td></tr>
              <tr><td><b>注入有效使用率</b></td><td><b>68.5%</b></td><td>54.2%</td><td>&ge; 50%</td></tr>
              <tr><td><b>单条入库平均开销</b></td><td>10,059 tokens</td><td>12,958 tokens</td><td>&le; 30,000 tokens</td></tr>
              <tr><td><b>人类审阅一致率</b></td><td><b>87.5%</b></td><td>81.0%</td><td>&ge; 30%</td></tr>
            </tbody>
          </table>
        </div>
      </section>

      <div class="grid-2">
        <section class="panel">
          <div class="panel-head"><h2>按类别自动晋升</h2></div>
          ${s.categoriesEvo.map(function (c) {
            const mCls = c.mode === "auto" ? "badge-ok" : c.mode === "partial" ? "badge-brand" : "badge-warn";
            return `<div style="padding:13px;border-radius:10px;background:var(--bg-subtle);border:1px solid var(--line);display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
              <div>
                <div style="display:flex;align-items:center;gap:8px;margin-bottom:4px">
                  <strong style="font-size:14.5px">${esc(c.category)}</strong>
                  <span class="badge ${mCls}">${esc(modeLabel[c.mode] || c.mode)}</span>
                </div>
                <div class="muted" style="font-size:12.6px">新会话 ${(c.liveConcordance * 100).toFixed(0)}% · 旧聊天 ${(c.backfillConcordance * 100).toFixed(0)}% · ${c.samples} 次评判</div>
              </div>
              <div style="display:flex;gap:8px">
                <button type="button" class="btn btn-primary btn-sm" data-act="promote-cat" data-cat="${esc(c.category)}" ${w ? "" : "disabled"}>晋升 ↑</button>
                <button type="button" class="btn btn-danger btn-sm" data-act="demote-cat" data-cat="${esc(c.category)}" ${w ? "" : "disabled"}>退回人工 ↓</button>
              </div>
            </div>`;
          }).join("")}
        </section>

        <section class="panel">
          <div class="panel-head">
            <h2>休眠保护</h2>
            <span class="badge">阈值 ${s.dormantSlider.toFixed(2)}</span>
          </div>
          <div style="display:flex;align-items:center;gap:12px">
            <span class="muted" style="font-size:13px">稳定度门槛：</span>
            <input type="range" id="dormant-slider" min="0.20" max="0.90" step="0.05" value="${s.dormantSlider}" style="flex:1" />
            <span class="badge badge-warn">${belowThresh.length} 条建议休眠</span>
          </div>
          ${s.experiences.filter(function (x) { return w || x.status === "active"; }).slice(0, 4).map(function (x) {
            const sleepSug = x.stability < s.dormantSlider;
            return `<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;padding:10px 12px;border-radius:10px;background:var(--bg-subtle);border:1px solid var(--line)">
              <div style="min-width:0;flex:1">
                <div class="truncate" style="font-weight:600;font-size:13.8px">${esc(x.problem)}</div>
                <div class="muted" style="font-size:12px">稳定度 ${x.stability} · ${sleepSug ? "建议休眠" : "表现稳定"}</div>
              </div>
              <button type="button" class="btn btn-sm" data-act="toggle-dormant" data-id="${esc(x.id)}" ${w ? "" : "disabled"}>${x.status === "retired" ? "唤醒" : "休眠"}</button>
            </div>`;
          }).join("")}
        </section>
      </div></div>`;
  };

  E.views.skills = function () {
    const s = E.state;
    const w = E.canWrite();
    const lcLabels = { all: "全部", draft: "草稿", trial: "试用中", active: "正式生效", deprecated: "已废弃" };
    const lcBadges = { draft: "badge-evolve", trial: "badge-brand", active: "badge-ok", deprecated: "badge-danger" };
    const activeCnt = s.skills.filter(function (k) { return k.lifecycle === "active"; }).length;

    if (s.selectedSkillId) {
      const k = s.skills.find(function (item) { return item.id === s.selectedSkillId; }) || s.skills[0];
      return `
        <div class="page-head"><div class="page-head-left"><button type="button" class="btn btn-sm" data-act="close-skill-detail">← 返回 Skill 库</button><h1>${esc(k.title)}</h1></div></div>
        <div class="stage-scroll">
        <section class="panel">
          <div class="panel-head">
            <div class="tag-row">
              <span class="badge">${esc(k.category)}</span>
              <span class="badge ${lcBadges[k.lifecycle] || ""}">${esc(lcLabels[k.lifecycle] || k.lifecycle)}</span>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <button type="button" class="btn btn-evolve btn-sm" data-act="eval-skill" data-id="${esc(k.id)}">运行反事实评测</button>
              ${k.lifecycle === "draft" ? `<button type="button" class="btn btn-primary btn-sm" data-act="skill-stage" data-id="${esc(k.id)}" data-next="trial" ${w ? "" : "disabled"}>推进至试用</button>` : ""}
              ${k.lifecycle === "trial" ? `<button type="button" class="btn btn-ok btn-sm" data-act="skill-stage" data-id="${esc(k.id)}" data-next="active" ${w ? "" : "disabled"}>正式发布</button>` : ""}
              ${k.lifecycle === "active" ? `<button type="button" class="btn btn-danger btn-sm" data-act="skill-stage" data-id="${esc(k.id)}" data-next="deprecated" ${w ? "" : "disabled"}>标记废弃</button>` : ""}
            </div>
          </div>
          <p class="prose-body">${esc(k.summary)}</p>
        </section>

        <div class="grid-2">
          <section class="panel">
            <div class="panel-head"><h2>挂载避坑清单与分发</h2></div>
            <div style="display:flex;flex-direction:column;gap:8px">
              ${k.attachedPitfalls.map(function (pt) {
                return `<div class="callout-box" style="border-color:var(--warn-border);border-left-color:var(--warn);background:var(--warn-soft)">⚠ ${esc(pt)}</div>`;
              }).join("")}
            </div>
            <div class="kv-grid">
              <div class="kv-cell"><span>Linux 服务端同步</span><b>${k.linuxSynced ? "已写入本地 Skills 目录" : "未写入"}</b></div>
              <div class="kv-cell"><span>Windows 端交付</span><b>${esc(k.winMode)}</b></div>
            </div>
          </section>

          <section class="panel">
            <div class="panel-head"><h2>反事实回放评测</h2></div>
            ${k.evalReport ? `
              <div class="kv-grid">
                <div class="kv-cell"><span>回放样本数</span><b>${k.evalReport.sessions} 场对话</b></div>
                <div class="kv-cell"><span>同类报错变化</span><b style="color:var(--ok)">${k.evalReport.errorDropPct}%</b></div>
                <div class="kv-cell"><span>Token 节省</span><b style="color:var(--brand)">+${k.evalReport.tokenSavePct}%</b></div>
              </div>` : `<div class="banner banner-info">尚未运行历史回放评测。</div>`}
            <div class="l3-bar">
              <button type="button" class="btn btn-sm" data-act="open-skill" data-id="${esc(k.id)}">查看 SKILL.md 源码 (L3)</button>
            </div>
          </section>
        </div></div>`;
    }

    const list = s.skills.filter(function (k) { return s.skillFilter === "all" || k.lifecycle === s.skillFilter; });
    return `
      <div class="page-head">
        <div class="page-head-left">
          <h1>Skill 库</h1>
          <div class="cat-pills">
            ${["all", "draft", "trial", "active", "deprecated"].map(function (st) {
              return `<button type="button" class="cat-pill ${s.skillFilter === st ? "active" : ""}" data-act="skill-filter" data-val="${st}"><span>${esc(lcLabels[st])}</span></button>`;
            }).join("")}
          </div>
        </div>
        <span class="badge ${activeCnt >= 3 ? "badge-ok" : "badge-evolve"}">正式生效 ${activeCnt} / 3 个达标</span>
      </div>
      <div class="stage-scroll">
      <div class="skill-grid">
        ${list.map(function (k) {
          return `<button type="button" class="skill-card" data-act="open-skill-detail" data-id="${esc(k.id)}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;width:100%">
              <span class="badge">${esc(k.category)}</span>
              <span class="badge ${lcBadges[k.lifecycle] || ""}">${esc(lcLabels[k.lifecycle] || k.lifecycle)}</span>
            </div>
            <h3>${esc(k.title)}</h3>
            <p>${esc(k.summary)}</p>
            <div class="muted" style="font-size:12px;margin-top:auto;padding-top:8px;border-top:1px solid var(--line);width:100%;display:flex;justify-content:space-between">
              <span>${k.attachedPitfalls.length} 条避坑</span>
              <span>${k.evalReport ? `报错 ${k.evalReport.errorDropPct}%` : "待评测"} →</span>
            </div>
          </button>`;
        }).join("")}
      </div></div>`;
  };

  E.views.control = function () {
    const s = E.state;
    const w = E.canWrite();
    const foreign = typeof E.isForeignLibrary === "function" && E.isForeignLibrary();
    const pageTitle = foreign ? ("权限与底座 · " + esc(E.currentLibraryLabel())) : "权限与底座";
    const head = `
      <div class="page-head">
        <div class="page-head-left">
          <h1>${pageTitle}</h1>
          <div class="subtabs" role="tablist">
            <button type="button" class="subtab ${s.ctrlSubtab === "users" ? "active" : ""}" data-act="ctrl-subtab" data-sub="users">${foreign ? "成员档案与授权" : "成员与跨库授权"}</button>
            <button type="button" class="subtab ${s.ctrlSubtab === "reputation" ? "active" : ""}" data-act="ctrl-subtab" data-sub="reputation">Agent 信誉与配额</button>
            <button type="button" class="subtab ${s.ctrlSubtab === "infra" ? "active" : ""}" data-act="ctrl-subtab" data-sub="infra">${foreign ? "存储与隔离状态" : "数据底座与配置"}</button>
          </div>
        </div>
      </div>
      ${!w ? `<div class="banner banner-warn">当前正在只读查看 ${esc(E.currentLibraryLabel())} 的权限与凭据概况，如需管理全体成员与跨库授权请返回本人主库。</div>` : ""}`;

    if (s.ctrlSubtab === "reputation") {
      return `${head}<div class="stage-scroll">
        <section class="panel">
          <div class="panel-head"><h2>多端 Agent 与模型信誉表</h2><button type="button" class="btn btn-sm" data-act="open-rep-l3">防冒充与降级规则 (L3)</button></div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>协同客户端</th><th>运行环境</th><th>绑定模型</th><th>信誉分级</th><th>单次提议上限</th><th>状态说明</th></tr></thead>
              <tbody>
                ${s.agents.length ? s.agents.map(function (a) {
                  return `<tr><td><b>${esc(a.title)}</b></td><td>${esc(a.os)}</td><td>${esc(a.model)}</td><td><span class="badge">${esc(a.tier)}</span></td><td>${a.quota} 条/会话</td><td>${esc(a.syncNote)}</td></tr>`;
                }).join("") : `<tr><td colspan="6" class="muted">当前成员库尚无模型提炼或信誉样本记录。</td></tr>`}
              </tbody>
            </table>
          </div>
        </section></div>`;
    }

    if (s.ctrlSubtab === "infra") {
      return `${head}<div class="stage-scroll">
        <div class="grid-2">
          <section class="panel">
            <div class="panel-head"><h2>PostgreSQL 17 主数据集群</h2><span class="badge badge-ok">全量在线</span></div>
            <p class="secondary" style="margin:0">全部 9 个逻辑库统一托管于主数据库集群，强约束行级隔离（FORCE RLS）。</p>
          </section>
          <section class="panel">
            <div class="panel-head"><h2>每日自动化全备与恢复演练</h2><span class="badge badge-ok">演练全绿</span></div>
            <p class="secondary" style="margin:0">每日导出 9 库二进制备份与无密码角色脚本，隔离演练端口整库零差异恢复。</p>
          </section>
          <section class="panel">
            <div class="panel-head"><h2>旧版 7 个 SQLite 只读封存</h2><span class="badge badge-ok">零删除</span></div>
            <p class="secondary" style="margin:0">历史与旧记忆文件只读留存，作为可审计底层对照。</p>
          </section>
          <section class="panel">
            <div class="panel-head"><h2>生产级策略防误触红线锁</h2><span class="badge badge-danger">已锁定</span></div>
            <p class="secondary" style="margin:0">锁死无计量旧版全量总结开关，强制全路径受双轨预算与 R9 熔断保护。</p>
          </section>
        </div>
        <section class="panel" style="padding:14px 18px">
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button type="button" class="btn btn-sm" data-act="open-dr-l3">查看 9 个物理库与灾备回执 (L3)</button>
            <button type="button" class="btn btn-sm" data-act="open-policy-l3">查看退役路径与策略键值 (L3)</button>
          </div>
        </section></div>`;
    }

    const isAdmin = !!(
      (s.currentUser && s.currentUser.is_admin) ||
      (s.liveControl && s.liveControl.current_user && s.liveControl.current_user.is_admin) ||
      s.apiMode !== "live"
    );
    const canAdminWrite = w && isAdmin;
    const ta = s.teamAccess || {
      mcp_url: "http://192.168.1.135:9378/mcp",
      web_url: "http://192.168.1.135:9377",
      sso_origin: "http://192.168.1.135",
      sso_enabled: true,
      windows_bundle_available: true,
      mcp_config_ready: false,
      history_dbs: {},
      credentials: []
    };
    const webEntry = ta.sso_enabled ? (ta.sso_origin || ta.web_url) : (ta.web_url || ta.sso_origin);
    const historyDbs = ta.history_dbs || {};
    const allCreds = Array.isArray(ta.credentials) ? ta.credentials : [];
    const credsByUser = {};
    allCreds.forEach(function (c) {
      const uid = String(c.user_id || "").toLowerCase();
      if (!credsByUser[uid]) credsByUser[uid] = [];
      credsByUser[uid].push(c);
    });
    const feishuDir = (ta && ta.feishu_directory && typeof ta.feishu_directory === "object")
      ? ta.feishu_directory
      : { available: false, members: [], departments: [], member_count: 0, synced_at: "" };
    const fsByOid = {};
    (feishuDir.members || []).forEach(function (m) {
      if (m && m.open_id) fsByOid[m.open_id] = m;
    });

    if (!isAdmin) {
      return `${head}<div class="stage-scroll">
        <section class="panel">
          <div class="panel-head"><h2>成员与跨库授权</h2></div>
          <p class="secondary" style="margin:0">仅系统管理员可开通同事账号、管理独立历史库与局域网 MCP 凭据。</p>
        </section>
      </div>`;
    }

    const ownerUser = s.controlUsers.find(function (u) { return u.id === s.ownerId; }) ||
      s.controlUsers.find(function (u) { return u.isAdmin; }) || null;
    const ownerId = (ownerUser && ownerUser.id) || s.ownerId || "jiangli";
    const userLabelById = {};
    s.controlUsers.forEach(function (u) { userLabelById[u.id] = u.displayName || u.id; });

    const grantMap = {};
    s.grants.forEach(function (g) { grantMap[g.viewer + "->" + g.owner] = g; });
    const grantRows = [];
    const seenGrantKeys = {};
    s.controlUsers.forEach(function (u) {
      if (u.id === ownerId) return;
      const keyOut = ownerId + "->" + u.id;
      if (!seenGrantKeys[keyOut]) {
        seenGrantKeys[keyOut] = true;
        const gOut = grantMap[keyOut];
        grantRows.push({
          viewer: ownerId,
          viewerName: userLabelById[ownerId] || ownerId,
          owner: u.id,
          ownerName: userLabelById[u.id] || u.id,
          historyRead: gOut ? !!gOut.historyRead : false,
          experienceRead: gOut ? !!gOut.experienceRead : false,
          revision: gOut ? Number(gOut.revision || 0) : 0
        });
      }
      const keyIn = u.id + "->" + ownerId;
      if (!seenGrantKeys[keyIn]) {
        seenGrantKeys[keyIn] = true;
        const gIn = grantMap[keyIn];
        grantRows.push({
          viewer: u.id,
          viewerName: userLabelById[u.id] || u.id,
          owner: ownerId,
          ownerName: userLabelById[ownerId] || ownerId,
          historyRead: gIn ? !!gIn.historyRead : false,
          experienceRead: gIn ? !!gIn.experienceRead : false,
          revision: gIn ? Number(gIn.revision || 0) : 0
        });
      }
    });
    s.grants.forEach(function (g) {
      const key = g.viewer + "->" + g.owner;
      if (seenGrantKeys[key]) return;
      seenGrantKeys[key] = true;
      grantRows.push({
        viewer: g.viewer,
        viewerName: userLabelById[g.viewer] || g.viewer,
        owner: g.owner,
        ownerName: userLabelById[g.owner] || g.owner,
        historyRead: !!g.historyRead,
        experienceRead: !!g.experienceRead,
        revision: Number(g.revision || 0)
      });
    });

    if (foreign) {
      const uidTarget = String(s.libraryCtx || "");
      const uidKey = uidTarget.toLowerCase();
      const targetUser = s.controlUsers.find(function (u) { return String(u.id || "").toLowerCase() === uidKey; }) || {
        id: uidTarget,
        displayName: E.currentLibraryLabel(),
        openId: "",
        isAdmin: false,
        enabled: true
      };
      const dbName = historyDbs[targetUser.id] || historyDbs[uidKey] || ("evolvmem_history_" + uidTarget);
      const ms = (ta.member_status && (ta.member_status[uidKey] || ta.member_status[targetUser.id])) || {};
      const creds = credsByUser[uidKey] || [];
      const hdbInfo = ms.history_db || {};
      const expInfo = ms.experience || {};
      const mcpInfo = ms.mcp || {};
      const connState = ms.state || "never";
      const stateBadge = connState === "connected"
        ? `<span class="badge badge-ok">● 已接入</span>`
        : connState === "downloaded"
          ? `<span class="badge badge-warn">● 已下包待自检</span>`
          : connState === "web_only"
            ? `<span class="badge badge-brand">● 仅 Web 登录</span>`
            : `<span class="badge">○ 未接入</span>`;
      const scopedGrants = s.grants.filter(function (g) {
        return String(g.owner || "").toLowerCase() === uidKey || String(g.viewer || "").toLowerCase() === uidKey;
      });
      return `${head}<div class="stage-scroll">
        <section class="panel">
          <div class="panel-head">
            <h2>成员档案与独立底座 · ${esc(targetUser.displayName)}</h2>
            <button type="button" class="btn btn-sm btn-primary" data-act="switch-lib-self">← 返回我的主库管理全部成员</button>
          </div>
          <div class="kv-grid">
            <div class="kv-cell"><span>成员账号</span><b>${esc(targetUser.displayName)} <code class="mono">${esc(targetUser.id)}</code></b></div>
            <div class="kv-cell"><span>接入状态</span><b>${stateBadge} ${mcpInfo.last_mcp_at ? ("· MCP " + esc(formatRelTime(mcpInfo.last_mcp_at))) : ""}</b></div>
            <div class="kv-cell"><span>独立历史库</span><b class="mono">${esc(dbName)}</b></div>
            <div class="kv-cell"><span>同步计数</span><b>会话 ${esc(hdbInfo.block_count || 0)} · 归档 ${esc(hdbInfo.archive_count || 0)} · 经验 ${esc(expInfo.note_count || 0)}</b></div>
          </div>
        </section>
        <section class="panel">
          <div class="panel-head"><h2>该成员 MCP 设备凭据（只读）</h2><span class="badge">${esc(creds.length)} 个凭据</span></div>
          ${creds.length
            ? `<div class="table-wrap"><table><thead><tr><th>设备标识</th><th>凭据号</th><th>备注</th><th>签发时间</th></tr></thead><tbody>` +
              creds.map(function (c) {
                return `<tr><td class="mono">${esc(c.device_id)}</td><td class="mono">${esc(c.token_id)}</td><td>${esc(c.label || "—")}</td><td class="mono">${esc((c.created_at || "").slice(0, 16))}</td></tr>`;
              }).join("") + `</tbody></table></div>`
            : `<p class="muted" style="margin:0">该成员当前未登记 MCP 设备凭据。</p>`}
        </section>
        <section class="panel">
          <div class="panel-head"><h2>涉及该成员的跨库只读授权</h2><span class="badge">${esc(scopedGrants.length)} 条</span></div>
          ${scopedGrants.length
            ? `<div class="team-grant-list">` + scopedGrants.map(function (g) {
                return `<div class="team-grant-row"><div class="team-grant-who"><b>${esc(g.viewer)}</b> → <b>${esc(g.owner)}</b></div><div class="team-grant-btns"><span class="badge ${g.experienceRead ? "badge-ok" : ""}">读取经验：${g.experienceRead ? "允许" : "禁止"}</span><span class="badge ${g.historyRead ? "badge-ok" : ""}">读取历史：${g.historyRead ? "允许" : "禁止"}</span></div></div>`;
              }).join("") + `</div>`
            : `<p class="muted" style="margin:0">暂无涉及该成员的跨库授权记录。</p>`}
        </section>
      </div>`;
    }

    const panes = [["members", "成员接入"], ["grants", "跨库授权"]];
    if (isAdmin && typeof E.renderClientFleetSection === "function") panes.push(["fleet", "客户端管理"]);
    const selected = panes.some(([id]) => id === s.teamPane) ? s.teamPane : "members";
    const pane = (id) => `class="team-content" id="team-${id}" ${id === selected ? "" : "hidden"}`;
    return `${head}<div class="stage-scroll team-console">
      <div class="team-sections" role="group" aria-label="成员与授权管理">
        ${panes.map(([id, name]) => `<button type="button" data-act="team-pane" data-team-pane="${id}"
          aria-controls="team-${id}" aria-pressed="${id === selected}">${name}${id === "members" && s.pendingRegCount ? " · " + Number(s.pendingRegCount) + " 待审批" : ""}</button>`).join("")}
      </div>
      <div ${pane("members")}>
      <section class="panel team-endpoint-bar">
        <div class="team-endpoint-list">
          <div class="team-endpoint-item">
            <span class="team-ep-lbl">局域网 MCP</span>
            <code class="team-ep-url">${esc(ta.mcp_url)}</code>
            <button type="button" class="btn btn-sm btn-ghost" data-act="team-copy-text" data-text="${esc(ta.mcp_url)}" title="复制 MCP 地址">复制</button>
          </div>
          <div class="team-endpoint-item">
            <span class="team-ep-lbl">Web 入口</span>
            <code class="team-ep-url">${esc(webEntry)}</code>
            <button type="button" class="btn btn-sm btn-ghost" data-act="team-copy-text" data-text="${esc(webEntry)}" title="复制 Web 地址">复制</button>
          </div>
          ${ta.mcp_config_ready ? `<span class="badge badge-ok">热重载就绪</span>` : ""}
        </div>
        <div class="team-endpoint-actions">
          ${ta.windows_bundle_available !== false
            ? `<button type="button" class="btn btn-sm" data-act="team-download-zip">📦 Windows 安装包 (.zip)</button>`
            : ""}
          <button type="button" class="btn btn-sm btn-primary" data-act="team-open-provision" ${canAdminWrite ? "" : "disabled"}>+ 开通同事接入</button>
        </div>
      </section>

      ${(function () {
        const regData = (s.registrationRequests && typeof s.registrationRequests === "object") ? s.registrationRequests : { pending_count: 0, items: [] };
        const regItems = Array.isArray(regData.items) ? regData.items : [];
        const pendingRegs = regItems.filter(function (r) { return r && r.status === "pending"; });
        const reviewedRegs = regItems.filter(function (r) { return r && r.status !== "pending"; });
        if (!pendingRegs.length && !reviewedRegs.length) return "";
        return `<section class="panel">
          <div class="panel-head">
            <h2>新成员注册申请</h2>
            <span class="badge ${pendingRegs.length ? "badge-warn" : ""}">${pendingRegs.length ? (pendingRegs.length + " 条待审批") : "暂无待审批"}</span>
          </div>
          ${pendingRegs.length
            ? `<div class="reg-approval-list">` + pendingRegs.map(function (r, idx) {
                const defaultUid = r.id_conflict ? (r.suggested_user_id || "") : (r.requested_user_id || r.suggested_user_id || "");
                return `<div class="reg-approval-card">
                  <div class="reg-approval-top">
                    <div class="reg-approval-who">
                      <b>${esc(r.display_name || "飞书用户")}</b>
                      ${r.department ? `<span class="badge">${esc(r.department)}</span>` : ""}
                      ${r.id_conflict ? `<span class="badge badge-warn">期望 ID ${esc(r.requested_user_id)} 已占用，已建议 ${esc(defaultUid)}</span>` : ""}
                      <span class="muted mono" style="font-size:12px">${esc((r.updated_at || r.created_at || "").slice(0, 16).replace("T", " "))}</span>
                    </div>
                  </div>
                  ${r.reason ? `<p class="reg-approval-reason">${esc(r.reason)}</p>` : ""}
                  <div class="reg-approval-controls">
                    <label class="reg-approval-uid">
                      <span>账号 ID</span>
                      <input type="text" id="reg-approve-uid-${idx}" value="${esc(defaultUid)}" placeholder="lowercase id" autocomplete="off" ${canAdminWrite ? "" : "disabled"} />
                    </label>
                    <label class="reg-approval-chk"><input type="checkbox" id="reg-approve-exp-${idx}" ${canAdminWrite ? "" : "disabled"} /> 允许读取我的经验库</label>
                    <label class="reg-approval-chk"><input type="checkbox" id="reg-approve-mcp-${idx}" ${canAdminWrite ? "" : "disabled"} /> 同时签发 LAN MCP 凭据</label>
                    <div class="reg-approval-btns">
                      <button type="button" class="btn btn-sm btn-primary" data-act="team-reg-approve" data-oid="${esc(r.open_id)}" data-idx="${idx}" ${canAdminWrite ? "" : "disabled"}>通过并自动注册</button>
                      <button type="button" class="btn btn-sm btn-danger-ghost" data-act="team-reg-reject" data-oid="${esc(r.open_id)}" data-name="${esc(r.display_name || "")}" ${canAdminWrite ? "" : "disabled"}>拒绝</button>
                    </div>
                  </div>
                </div>`;
              }).join("") + `</div>`
            : `<p class="muted" style="margin:0 0 10px">当前没有待审批的注册申请。</p>`}
          ${reviewedRegs.length
            ? `<details class="reg-reviewed-details"><summary>最近审批记录（${reviewedRegs.length} 条）</summary><div class="reg-reviewed-list">` +
              reviewedRegs.slice(0, 12).map(function (r) {
                const approved = r.status === "approved";
                return `<div class="reg-reviewed-row">
                  <span><b>${esc(r.display_name || r.open_id)}</b>${r.department ? ` <span class="muted">(${esc(r.department)})</span>` : ""}</span>
                  <span class="badge ${approved ? "badge-ok" : "badge-danger"}">${approved ? ("已通过 · " + esc(r.approved_user_id || "")) : "已拒绝"}</span>
                  ${r.review_note ? `<span class="muted">${esc(r.review_note)}</span>` : ""}
                  <span class="muted mono">${esc((r.reviewed_at || "").slice(0, 16).replace("T", " "))}</span>
                </div>`;
              }).join("") + `</div></details>`
            : ""}
        </section>`;
      })()}

      <section class="panel">
        <div class="panel-head">
          <h2>成员账号 <span class="muted">${s.controlUsers.length}</span></h2>
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
            <span class="muted" style="font-size:12px">每位成员使用独立历史库，设备凭据可按需展开。</span>
            <button type="button" class="btn btn-sm" data-act="team-refresh-status">↻ 刷新状态</button>
          </div>
        </div>
        <div class="table-wrap">
          <table class="team-members">
            <thead>
              <tr>
                <th>成员</th>
                <th>接入状态</th>
                <th>独立历史库 (PG)</th>
                <th>MCP 设备凭据</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              ${s.controlUsers.map(function (u) {
                const uidKey = String(u.id || "").toLowerCase();
                const dbName = historyDbs[u.id] || historyDbs[uidKey] || "";
                const creds = credsByUser[uidKey] || [];
                const ms = (ta.member_status && (ta.member_status[uidKey] || ta.member_status[u.id])) || null;
                const connState = (ms && ms.state) || "never";
                const mcpInfo = (ms && ms.mcp) || {};
                const hdbInfo = (ms && ms.history_db) || {};
                const expInfo = (ms && ms.experience) || {};
                const mcpDevs = (mcpInfo && mcpInfo.devices) || {};

                const stateBadge = connState === "connected"
                  ? `<span class="badge badge-ok">● 已接入</span>`
                  : connState === "downloaded"
                    ? `<span class="badge badge-warn">● 已下包待自检</span>`
                    : connState === "web_only"
                      ? `<span class="badge badge-brand">● 仅 Web 登录</span>`
                      : `<span class="badge">○ 未接入</span>`;

                let primaryLine = "尚无连接记录";
                if (mcpInfo.last_mcp_at) {
                  primaryLine = "MCP " + formatRelTime(mcpInfo.last_mcp_at) + (mcpInfo.last_tool ? " · " + mcpInfo.last_tool : "");
                } else if (hdbInfo.last_sync_at) {
                  primaryLine = "同步 " + formatRelTime(hdbInfo.last_sync_at);
                } else if (mcpInfo.zip_downloaded_at) {
                  primaryLine = "已下安装包 " + formatRelTime(mcpInfo.zip_downloaded_at);
                } else if (ms && ms.web_login_at) {
                  primaryLine = "Web " + formatRelTime(ms.web_login_at);
                }

                const blkCnt = Number(hdbInfo.block_count || 0);
                const arcCnt = Number(hdbInfo.archive_count || 0);
                const ctxCnt = Number(hdbInfo.context_count || 0);
                const noteCnt = Number(expInfo.active_notes || 0);
                const impCnt = Number(expInfo.impression_count || 0);
                let countLine = "暂无同步数据";
                if (blkCnt > 0 || arcCnt > 0 || noteCnt > 0) {
                  countLine = `会话 ${blkCnt} · 归档 ${arcCnt} · 经验 ${noteCnt}`;
                } else if (ctxCnt > 0 || impCnt > 0) {
                  countLine = `上下文 ${ctxCnt} · 记忆注入 ${impCnt}`;
                } else if (Number(mcpInfo.mcp_request_count || 0) > 0) {
                  countLine = `MCP 调用 ${Number(mcpInfo.mcp_request_count || 0)} 次`;
                }

                const tipParts = [];
                if (mcpInfo.last_mcp_at) tipParts.push("最近 MCP 请求: " + mcpInfo.last_mcp_at.slice(0, 19).replace("T", " ") + " UTC");
                if (mcpInfo.last_client) tipParts.push("客户端: " + mcpInfo.last_client);
                if (mcpInfo.last_device_id) tipParts.push("最近设备: " + mcpInfo.last_device_id);
                if (mcpInfo.last_ip) tipParts.push("来源 IP: " + mcpInfo.last_ip);
                if (Number(mcpInfo.mcp_request_count || 0) > 0) tipParts.push("累计 MCP 请求: " + mcpInfo.mcp_request_count);
                if (mcpInfo.zip_downloaded_at) tipParts.push("安装包下载: " + mcpInfo.zip_downloaded_at.slice(0, 19).replace("T", " ") + " UTC");
                if (hdbInfo.last_sync_at) tipParts.push("最近入库: " + hdbInfo.last_sync_at.slice(0, 19).replace("T", " ") + " UTC");
                if (ms && ms.web_login_at) tipParts.push("Web 登录: " + ms.web_login_at.slice(0, 19).replace("T", " ") + " UTC");
                const connTip = tipParts.join("\n") || "尚未收到该同事的 MCP 或数据同步请求";

                const dbExists = dbName ? (hdbInfo.exists !== false) : false;
                let dbMetaLine = "";
                if (dbName && ms && ms.history_db && dbExists) {
                  const szStr = hdbInfo.size_bytes ? formatBytesShort(hdbInfo.size_bytes) : "";
                  const dataDesc = blkCnt > 0 ? `${blkCnt} 段会话` : (ctxCnt > 0 ? `${ctxCnt} 条上下文` : "空库");
                  dbMetaLine = `<div class="team-db-meta">${[szStr, dataDesc].filter(Boolean).join(" · ")}</div>`;
                }

                const credHtml = creds.length
                  ? creds.map(function (c) {
                      const lbl = c.label ? ` · ${esc(c.label)}` : "";
                      const devAct = mcpDevs[c.device_id] || null;
                      const devActiveTitle = devAct && devAct.last_seen_at
                        ? ` · 最近活跃 ${formatRelTime(devAct.last_seen_at)} (${Number(devAct.request_count || 0)} 次)`
                        : "";
                      return `<span class="team-cred-chip" title="凭据 ${esc(c.token_id)}${c.created_at ? " · 签发于 " + esc(c.created_at.slice(0, 16)) : ""}${esc(devActiveTitle)}">
                        ${devAct && devAct.last_seen_at ? `<span class="team-cred-dot" aria-hidden="true"></span>` : ""}
                        <span class="team-cred-dev">${esc(c.device_id)}${lbl}</span>
                        <code class="team-cred-tid">${esc(c.token_id)}</code>
                        <button type="button" class="team-cred-x" data-act="team-revoke-token" data-tid="${esc(c.token_id)}" data-uid="${esc(u.id)}" data-dev="${esc(c.device_id)}" title="吊销此设备凭据" ${canAdminWrite ? "" : "disabled"}>×</button>
                      </span>`;
                    }).join("")
                  : `<span class="muted" style="font-size:12px">未签发</span>`;
                return `<tr>
                  <td>
                    <div class="team-member-cell">
                      <div>
                        <b>${esc(u.displayName)}</b>
                        <code class="team-uid-tag">${esc(u.id)}</code>
                      </div>
                      <div class="team-member-badges">
                        <span class="badge ${u.isAdmin ? "badge-ok" : ""}">${u.isAdmin ? "管理员" : "成员"}</span>
                        ${u.openId
                          ? `<span class="badge badge-ok" title="飞书 open_id：${esc(u.openId)}">飞书已绑${fsByOid[u.openId] && fsByOid[u.openId].department_label ? " · " + esc(fsByOid[u.openId].department_label) : ""}</span>`
                          : `<span class="badge">未绑飞书</span>`}
                      </div>
                    </div>
                  </td>
                  <td>
                    <div class="team-conn-cell" title="${esc(connTip)}">
                      ${stateBadge}
                      <div class="team-conn-sub">${esc(primaryLine)}</div>
                      <div class="team-conn-sub muted">${esc(countLine)}</div>
                    </div>
                  </td>
                  <td>
                    ${dbName && dbExists
                      ? `<div class="team-db-cell"><code class="team-db-tag">✓ ${esc(dbName)}</code>${dbMetaLine}</div>`
                      : dbName
                        ? `<div class="team-db-miss">
                            <span class="badge badge-warn" title="history.json 已映射，但 PG 库尚未创建">⚠ ${esc(dbName)}（缺失）</span>
                            <button type="button" class="btn btn-sm" data-act="team-ensure-db" data-id="${esc(u.id)}" ${canAdminWrite ? "" : "disabled"}>一键建库</button>
                          </div>`
                        : `<div class="team-db-miss">
                            <span class="muted" style="font-size:12px">未建库</span>
                            <button type="button" class="btn btn-sm" data-act="team-ensure-db" data-id="${esc(u.id)}" ${canAdminWrite ? "" : "disabled"}>一键建库</button>
                          </div>`}
                  </td>
                  <td>
                    <details class="team-devices">
                      <summary>${creds.length ? creds.length + " 个凭据" : "未签发"}</summary>
                      <div class="team-cred-list">
                        ${creds.length ? credHtml : ""}
                        <button type="button" class="btn btn-sm btn-ghost" data-act="team-open-issue" data-id="${esc(u.id)}" ${canAdminWrite ? "" : "disabled"}>+ 签发</button>
                      </div>
                    </details>
                  </td>
                  <td>
                    <div class="team-row-ops">
                      ${!u.isAdmin && u.enabled
                        ? `<button type="button" class="btn btn-sm btn-primary" data-act="team-view-lib" data-id="${esc(u.id)}">查看库</button>`
                        : ""}
                      <button type="button" class="btn btn-sm" data-act="team-open-guide" data-id="${esc(u.id)}">接入命令</button>
                      ${u.isAdmin ? `<span class="badge">${u.enabled ? "启用中" : "已停用"}</span>` : `<details class="team-manage">
                        <summary>管理 · ${u.enabled ? "启用中" : "已停用"}</summary>
                        <div>
                          <button type="button" class="btn btn-sm" data-act="team-open-edit" data-id="${esc(u.id)}" ${canAdminWrite ? "" : "disabled"}>编辑</button>
                          <button type="button" class="btn btn-sm" data-act="toggle-user" data-id="${esc(u.id)}" ${canAdminWrite ? "" : "disabled"}>${u.enabled ? "停用账号" : "启用账号"}</button>
                          <button type="button" class="btn btn-sm btn-danger-ghost" data-act="team-open-cleanup" data-id="${esc(u.id)}" ${canAdminWrite ? "" : "disabled"}>清理 / 删除</button>
                        </div>
                      </details>`}
                    </div>
                  </td>
                </tr>`;
              }).join("")}
            </tbody>
          </table>
        </div>
      </section>

      </div>
      <div ${pane("grants")}>
      <section class="panel">
        <div class="panel-head">
          <h2>跨库只读授权</h2>
          <span class="muted" style="font-size:12px">箭头从查看人指向被查看的库。经验和历史分别授权，反向访问需单独设置。</span>
        </div>
        <div class="team-grant-list">
          ${grantRows.length
            ? grantRows.map(function (g) {
                const dirBadge = g.viewer === ownerId
                  ? `<span class="badge badge-brand">我看同事</span>`
                  : (g.owner === ownerId ? `<span class="badge">同事看我</span>` : `<span class="badge">成员互访</span>`);
                const canJumpView = g.viewer === ownerId && (g.experienceRead || g.historyRead);
                return `<div class="team-grant-row">
                  <div class="team-grant-who">
                    ${dirBadge}
                    <b>${esc(g.viewerName)}</b>
                    <code class="team-uid-tag">${esc(g.viewer)}</code>
                    <span class="muted">→</span>
                    <span>${esc(g.ownerName)} 的库</span>
                  </div>
                  <div class="team-grant-btns">
                    <button type="button" class="btn btn-sm ${g.experienceRead ? "btn-primary" : ""}"
                      data-act="team-toggle-grant"
                      data-viewer="${esc(g.viewer)}"
                      data-owner="${esc(g.owner)}"
                      data-field="experienceRead" aria-pressed="${!!g.experienceRead}"
                      data-hist="${g.historyRead ? "1" : "0"}"
                      data-exp="${g.experienceRead ? "1" : "0"}"
                      data-rev="${g.revision}"
                      ${canAdminWrite ? "" : "disabled"}>读取经验：${g.experienceRead ? "允许" : "禁止"}</button>
                    <button type="button" class="btn btn-sm ${g.historyRead ? "btn-primary" : ""}"
                      data-act="team-toggle-grant"
                      data-viewer="${esc(g.viewer)}"
                      data-owner="${esc(g.owner)}"
                      data-field="historyRead" aria-pressed="${!!g.historyRead}"
                      data-hist="${g.historyRead ? "1" : "0"}"
                      data-exp="${g.experienceRead ? "1" : "0"}"
                      data-rev="${g.revision}"
                      ${canAdminWrite ? "" : "disabled"}>读取历史：${g.historyRead ? "允许" : "禁止"}</button>
                    ${canJumpView
                      ? `<button type="button" class="btn btn-sm" data-act="team-view-lib" data-id="${esc(g.owner)}">切换查看 →</button>`
                      : ""}
                  </div>
                </div>`;
              }).join("")
            : `<p class="muted" style="margin:0">暂无其他成员，点击右上角「+ 开通同事接入」添加同事后即可在此分配只读权限。</p>`}
        </div>
      </section>
      </div>
      ${isAdmin && typeof E.renderClientFleetSection === "function"
        ? `<div ${pane("fleet")}>${E.renderClientFleetSection()}</div>` : ""}
    </div>`;
  };

  let teamBusy = false;

  function formatRelTime(isoStr) {
    if (!isoStr) return "";
    const ms = Date.parse(isoStr);
    if (!Number.isFinite(ms)) return String(isoStr).slice(0, 16).replace("T", " ");
    const diff = Date.now() - ms;
    if (diff < 0) return "刚刚";
    const mins = Math.floor(diff / 60000);
    if (mins < 1) return "刚刚";
    if (mins < 60) return mins + " 分钟前";
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return hrs + " 小时前";
    const days = Math.floor(hrs / 24);
    if (days < 7) return days + " 天前";
    const d = new Date(ms);
    const pad = function (n) { return n < 10 ? "0" + n : String(n); };
    return pad(d.getMonth() + 1) + "-" + pad(d.getDate()) + " " + pad(d.getHours()) + ":" + pad(d.getMinutes());
  }

  function formatBytesShort(bytes) {
    const n = Number(bytes || 0);
    if (!n || n <= 0) return "";
    if (n >= 1024 * 1024 * 1024) return (n / (1024 * 1024 * 1024)).toFixed(2) + " GB";
    if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MB";
    if (n >= 1024) return Math.round(n / 1024) + " KB";
    return n + " B";
  }

  function copyTextSafe(text) {
    const str = String(text || "");
    if (!str) return;
    if (root.isSecureContext && root.navigator && root.navigator.clipboard && typeof root.navigator.clipboard.writeText === "function") {
      root.navigator.clipboard.writeText(str).then(
        function () { E.toast("已复制到剪贴板"); },
        function () { fallbackCopy(str); }
      );
      return;
    }
    fallbackCopy(str);
  }

  function fallbackCopy(str) {
    const doc = root.document;
    if (!doc) return;
    const host = doc.getElementById("modal-body") || doc.body;
    const ta = doc.createElement("textarea");
    ta.value = str;
    ta.setAttribute("readonly", "readonly");
    ta.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0;";
    host.appendChild(ta);
    ta.focus();
    ta.select();
    let ok = false;
    try { ok = doc.execCommand("copy"); } catch (_e) { ok = false; }
    ta.remove();
    E.toast(ok ? "已复制到剪贴板" : "复制失败，请手动选中复制", ok ? "info" : "warn");
  }

  const sessionMintedTokens = new Map();

  function resolveClientZipUrl(mcpUrl, explicitZipUrl) {
    if (explicitZipUrl) return String(explicitZipUrl);
    const base = String(mcpUrl || "http://192.168.1.135:9378/mcp").trim();
    if (/\/mcp\/?$/i.test(base)) return base.replace(/\/mcp\/?$/i, "/client/windows.zip");
    return base.replace(/\/+$/, "") + "/client/windows.zip";
  }

  function resolveExpectedUserId(uid, principalOverride) {
    if (principalOverride) return String(principalOverride).trim();
    const s = E.state || {};
    const pidMap = s.teamAccess && s.teamAccess.principal_ids;
    if (pidMap && typeof pidMap === "object" && pidMap[uid]) {
      return String(pidMap[uid]).trim();
    }
    const u = (s.controlUsers || []).find(function (x) { return x.id === uid; });
    if (u && u.principalId) return String(u.principalId).trim();
    return uid;
  }

  function buildAgyInstallCmd(mcpUrl, zipUrl, expectedUser) {
    return [
      "# 1. 安全输入管理员发给你的专属 Token（输入时隐藏，不留命令历史）",
      "$s = Read-Host '粘贴你的 EvolvMem Token' -AsSecureString",
      "$b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)",
      "try {",
      "  $t = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b)",
      "  $inst = Join-Path $env:LOCALAPPDATA 'EvolvMem\\installer'; New-Item -ItemType Directory -Force -Path $inst | Out-Null",
      "  $zip = Join-Path $inst 'evolvmem-windows-client.zip'; $unpacked = Join-Path $inst 'unpacked'",
      "  $wc = New-Object System.Net.WebClient; $wc.Proxy = $null; $wc.Headers.Add('Authorization', \"Bearer $t\"); $wc.Headers.Add('X-EvolvMem-Expected-User', '" + expectedUser + "'); $wc.DownloadFile('" + zipUrl + "', $zip)",
      "  Expand-Archive -LiteralPath $zip -DestinationPath $unpacked -Force",
      `  $t | & "$unpacked\\evolvmem-windows-client\\agent\\evolvmem-agent.exe" install --url '${mcpUrl}' --expected-user '${expectedUser}' --token-stdin`,
      "} finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b); Remove-Variable t -ErrorAction SilentlyContinue }",
      "Write-Output '完成后请完全退出并重新打开 Antigravity'"
    ].join("\n");
  }

  function buildAgyAutoInstallPrompt(opts) {
    const mcpUrl = opts.mcpUrl;
    const zipUrl = opts.zipUrl;
    const uid = opts.uid;
    const expectedUser = opts.expectedUser || uid;
    const tokenLine = opts.rawToken
      ? opts.rawToken
      : "<请先点击上方「重签并填入 Token」，或在此粘贴管理员发给你的专属 Token>";
    return [
      "请帮我在当前 Windows 电脑上全自动安装并接入 EvolvMem（Antigravity 反重力客户端 + MCP + 生命周期钩子），全程非交互执行（不要使用 Read-Host）：",
      "",
      "### 接入参数",
      "- 局域网 MCP 地址：" + mcpUrl,
      "- 客户端安装包地址：" + zipUrl,
      "- 账号 ID：" + uid,
      "- ExpectedUser（principal_id）：" + expectedUser,
      "- 专属 Token：" + tokenLine,
      "",
      "### 执行步骤",
      "1. 在 PowerShell 中向 EvolvMem 直连下载并解压安装包（使用 System.Net.WebClient 并将 $wc.Proxy = $null 绕过系统代理，兼容 PS 5.1/7；严禁在终端输出、日志、配置文件或最终回复中打印明文 Token）：",
      "   - 创建目录 $inst = Join-Path $env:LOCALAPPDATA 'EvolvMem\\installer'，$zip = Join-Path $inst 'evolvmem-windows-client.zip'，$unpacked = Join-Path $inst 'unpacked'；",
      "   - 携带请求头 Authorization: \"Bearer $token\" 与 X-EvolvMem-Expected-User: \"" + expectedUser + "\" 下载 " + zipUrl + " 到 $zip；",
      "   - 执行 Expand-Archive -LiteralPath $zip -DestinationPath $unpacked -Force。",
      "2. 通过标准输入将 Token 传给一键安装命令完成写配置、Credential Manager 凭据保存、守护进程启动、Antigravity 插件写入（MCP + Hooks + 规则）与联调自检：",
      "   $token | & \"$unpacked\\evolvmem-windows-client\\agent\\evolvmem-agent.exe\" install --url '" + mcpUrl + "' --expected-user '" + expectedUser + "' --token-stdin",
      "3. 汇报 install 返回的 JSON 结果（version、device_id、antigravity_plugin、daemon、self_test；切勿输出 Token），并提醒我完全退出并重新打开 Antigravity 使 MCP 与钩子正式生效。"
    ].join("\n");
  }

  function buildCodexAutoInstallPrompt(opts) {
    const mcpUrl = opts.mcpUrl;
    const zipUrl = opts.zipUrl;
    const uid = opts.uid;
    const expectedUser = opts.expectedUser || uid;
    const tokenLine = opts.rawToken
      ? opts.rawToken
      : "<请先点击上方「重签并填入 Token」，或在此粘贴管理员发给你的专属 Token>";
    return [
      "请帮我在当前 Windows 电脑上全自动安装并接入 EvolvMem（Windows Codex 完整版），全程非交互执行（不要使用 Read-Host）：",
      "",
      "### 接入参数",
      "- 局域网 MCP 地址：" + mcpUrl,
      "- 客户端安装包地址：" + zipUrl,
      "- 账号 ID：" + uid,
      "- ExpectedUser（principal_id）：" + expectedUser,
      "- 专属 Token：" + tokenLine,
      "",
      "### 执行步骤",
      "1. 将上方专属 Token 写入 Windows 用户级环境变量 EVOLVMEM_TOKEN，并同步写入当前进程 $env:EVOLVMEM_TOKEN：",
      "   [Environment]::SetEnvironmentVariable('EVOLVMEM_TOKEN', $token, 'User'); $env:EVOLVMEM_TOKEN = $token",
      "   （安全红线：严禁在终端输出、日志、配置文件或最终回复中打印明文 Token。）",
      "2. 在 PowerShell 中直接向 EvolvMem 请求下载并解压安装包（使用 System.Net.WebClient 并将 $wc.Proxy = $null 绕过系统代理，兼容 PS 5.1/7）：",
      "   - 创建目录 $inst = Join-Path $env:LOCALAPPDATA 'EvolvMem\\installer'，$zip = Join-Path $inst 'evolvmem-windows-client.zip'，$unpacked = Join-Path $inst 'unpacked'；",
      "   - 携带请求头 Authorization: \"Bearer $env:EVOLVMEM_TOKEN\" 与 X-EvolvMem-Expected-User: \"" + expectedUser + "\" 下载 " + zipUrl + " 到 $zip；",
      "   - 执行 Expand-Archive -LiteralPath $zip -DestinationPath $unpacked -Force。",
      "3. 运行官方一键安装脚本并执行联调自检（需写 %LOCALAPPDATA%\\EvolvMem\\Codex、%USERPROFILE%\\.codex、用户环境变量与计划任务并访问局域网 MCP；若处于沙箱请申请非沙箱执行让我确认，不要修改脚本）：",
      "   powershell.exe -NoProfile -ExecutionPolicy Bypass -File \"$unpacked\\evolvmem-windows-client\\scripts\\windows\\install-evolvmem.ps1\" -Url '" + mcpUrl + "' -ExpectedUser '" + expectedUser + "' -RunSelfTest",
      "   （若提示已有旧身份配置冲突 identity differs，先向我展示旧配置并经确认后再决定是否追加 -ForceIdentity 重跑。）",
      "4. 执行 status 自查：powershell.exe -NoProfile -File \"$env:LOCALAPPDATA\\EvolvMem\\Codex\\evolvmem-codex.ps1\" -Action status",
      "   汇报安装与 self-test 联调结果，并提醒我完全退出并重新打开 Codex（桌面版或 CLI）使其正式生效。"
    ].join("\n");
  }

  function buildWinInstallCmd(mcpUrl, zipUrl, expectedUser) {
    return [
      "# 1. 写入专属 Token 到本机用户环境变量（输入时隐藏明文，不留命令历史）",
      "$s = Read-Host '粘贴你的 EvolvMem Token' -AsSecureString",
      "$b = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($s)",
      "try { $t = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b); [Environment]::SetEnvironmentVariable('EVOLVMEM_TOKEN', $t, 'User'); $env:EVOLVMEM_TOKEN = $t } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b) }",
      "",
      "# 2. 直连 EvolvMem 拉取安装包、解压并执行一键安装与自检",
      "$inst = Join-Path $env:LOCALAPPDATA 'EvolvMem\\installer'; New-Item -ItemType Directory -Force -Path $inst | Out-Null",
      "$zip = Join-Path $inst 'evolvmem-windows-client.zip'; $unpacked = Join-Path $inst 'unpacked'",
      "$wc = New-Object System.Net.WebClient; $wc.Proxy = $null; $wc.Headers.Add('Authorization', \"Bearer $env:EVOLVMEM_TOKEN\"); $wc.Headers.Add('X-EvolvMem-Expected-User', '" + expectedUser + "'); $wc.DownloadFile('" + zipUrl + "', $zip)",
      "Expand-Archive -LiteralPath $zip -DestinationPath $unpacked -Force",
      `powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$unpacked\\evolvmem-windows-client\\scripts\\windows\\install-evolvmem.ps1" -Url '${mcpUrl}' -ExpectedUser '${expectedUser}' -RunSelfTest`
    ].join("\n");
  }

  function buildCodexCliCmd(mcpUrl) {
    return `codex mcp add evolvmem --url "${mcpUrl}" --bearer-token-env-var EVOLVMEM_TOKEN`;
  }

  function buildGenericMcpJson(mcpUrl, expectedUser, rawToken) {
    const hdrs = {
      Authorization: "Bearer " + (rawToken || "<替换为你的EVOLVMEM_TOKEN>"),
      "X-EvolvMem-Expected-User": expectedUser
    };
    return JSON.stringify({
      mcpServers: {
        evolvmem: {
          url: mcpUrl,
          headers: hdrs
        }
      }
    }, null, 2);
  }

  function openTeamGuideModal(uid, mintedToken, endpointsOverride, dbInfo, principalOverride) {
    const s = E.state;
    const u = s.controlUsers.find(function (x) { return x.id === uid; }) || { id: uid, displayName: uid, openId: "", isAdmin: false };
    const ta = Object.assign({}, s.teamAccess || {}, endpointsOverride || {});
    const mcpUrl = ta.mcp_url || "http://192.168.1.135:9378/mcp";
    const zipUrl = resolveClientZipUrl(mcpUrl, ta.client_zip_url);
    const webEntry = ta.sso_enabled ? (ta.sso_origin || ta.web_url || "http://192.168.1.135") : (ta.web_url || "http://192.168.1.135:9377");
    const dbName = (dbInfo && dbInfo.db_name) || (s.teamAccess && s.teamAccess.history_dbs && s.teamAccess.history_dbs[uid]) || "";
    const expectedUser = resolveExpectedUserId(uid, principalOverride);
    const activeToken = (mintedToken && mintedToken.raw_token) ? mintedToken : (sessionMintedTokens.get(uid) || null);
    const rawToken = activeToken && activeToken.raw_token ? String(activeToken.raw_token) : "";
    const canAdminWrite = !!(s.apiMode === "live" && E.api && s.currentUser && s.currentUser.is_admin);

    const tokenBanner = rawToken
      ? `<div class="team-token-box">
          <div class="team-token-head">
            <strong>🔑 专属 Bearer Token（已自动填入下方提示词，仅本页内存暂存，刷新后不留存）</strong>
            <button type="button" class="btn btn-sm" data-act="team-copy-el" data-target="team-raw-token">仅复制 Token</button>
          </div>
          <code id="team-raw-token" class="team-token-val">${esc(rawToken)}</code>
          <div class="team-token-meta">
            <span>账号：<b>${esc(uid)}</b></span>
            <span>设备：<b>${esc(activeToken.device_id || "")}</b></span>
            <span>凭据号：<code>${esc(activeToken.token_id || "")}</code></span>
            ${dbName ? `<span>独立历史库：<code>${esc(dbName)}</code></span>` : ""}
          </div>
        </div>`
      : `<div class="team-info-strip team-info-strip-action">
          <div class="team-info-strip-meta">
            <span>账号 ID：<code>${esc(uid)}</code></span>
            ${dbName ? `<span>独立历史库：<code>${esc(dbName)}</code></span>` : `<span>独立历史库：<span class="muted">未建库</span></span>`}
            <span>服务端不保存明文 Token，点右侧按钮可立即重签并自动填入提示词</span>
          </div>
          ${canAdminWrite && !u.isAdmin
            ? `<button type="button" class="btn btn-sm btn-primary" id="team-reissue-fill-btn" data-act="team-reissue-fill-guide" data-id="${esc(uid)}">🔑 重签并自动填入 Token</button>`
            : canAdminWrite
              ? `<button type="button" class="btn btn-sm" data-act="team-open-issue" data-id="${esc(uid)}">+ 签发新设备 Token</button>`
              : ""}
        </div>`;

    const agyPrompt = buildAgyAutoInstallPrompt({
      mcpUrl: mcpUrl,
      zipUrl: zipUrl,
      uid: uid,
      expectedUser: expectedUser,
      rawToken: rawToken
    });
    const agyCmd = buildAgyInstallCmd(mcpUrl, zipUrl, expectedUser);
    const codexPrompt = buildCodexAutoInstallPrompt({
      mcpUrl: mcpUrl,
      zipUrl: zipUrl,
      uid: uid,
      expectedUser: expectedUser,
      rawToken: rawToken,
      displayName: u.displayName || uid
    });
    const winCmd = buildWinInstallCmd(mcpUrl, zipUrl, expectedUser);
    const cliCmd = buildCodexCliCmd(mcpUrl);
    const mcpJson = buildGenericMcpJson(mcpUrl, expectedUser, rawToken);

    const html = `<div class="team-modal-stack">
      ${tokenBanner}

      <div class="team-guide-card team-guide-featured">
        <div class="team-guide-head">
          <div class="team-guide-title-wrap">
            <strong>🚀 Antigravity（反重力）一键接入（推荐）</strong>
            <span class="badge badge-ok">免粘贴 Token · 浏览器授权</span>
          </div>
          <div class="team-guide-btns">
            <a class="btn btn-sm btn-primary" href="/api/console-v2/client/setup.exe" download="EvolvMem-Setup.exe">⬇ 下载一键安装包（EvolvMem-Setup.exe）</a>
          </div>
        </div>
        <div style="font-size:13px;line-height:1.6;"><b>1. 下载安装包</b>（<code>EvolvMem-Setup.exe</code>）→ <b>2. 双击运行</b> → <b>3. 浏览器点允许</b>；程序会自动签发设备专属 Token、写入配置与 Antigravity MCP/钩子/规则并自检，完成后重启 Antigravity 即可使用。</div>
        <details style="margin-top:8px;">
          <summary class="muted" style="cursor:pointer;font-size:12px;">高级 / 备用方式（PowerShell 手动传 Token 或由 Antigravity AI 代装）</summary>
          <div style="margin-top:8px;display:flex;flex-direction:column;gap:8px;">
            <div class="team-guide-btns">
              ${!rawToken && canAdminWrite && !u.isAdmin
                ? `<button type="button" class="btn btn-sm" data-act="team-reissue-fill-guide" data-id="${esc(uid)}">🔑 重签并填入</button>`
                : ""}
              <button type="button" class="btn btn-sm" data-act="team-copy-el" data-target="team-agy-prompt">复制给 Antigravity 的提示词</button>
              <button type="button" class="btn btn-sm" data-act="team-copy-el" data-target="team-agy-cmd">复制 PowerShell 命令</button>
            </div>
            <pre id="team-agy-prompt" class="team-code-pre team-prompt-pre">${esc(agyPrompt)}</pre>
            <div class="team-guide-subhead">
              <span class="muted">或直接在本机 PowerShell 运行（交互安全输入 Token）</span>
            </div>
            <pre id="team-agy-cmd" class="team-code-pre">${esc(agyCmd)}</pre>
          </div>
        </details>
      </div>

      <div class="team-guide-card">
        <div class="team-guide-head">
          <div class="team-guide-title-wrap">
            <strong>⚡ 扔给 Codex 一键自动安装提示词</strong>
            ${rawToken
              ? `<span class="badge badge-ok">已自动填入 Token · 含直连拉包</span>`
              : `<span class="badge">待填入 Token</span>`}
          </div>
          <div class="team-guide-btns">
            ${!rawToken && canAdminWrite && !u.isAdmin
              ? `<button type="button" class="btn btn-sm" data-act="team-reissue-fill-guide" data-id="${esc(uid)}">🔑 重签并填入</button>`
              : ""}
            <button type="button" class="btn btn-sm btn-primary" data-act="team-copy-el" data-target="team-codex-prompt">复制给 Codex 的提示词</button>
          </div>
        </div>
        <div class="muted" style="font-size:12px">直接发给同事，让同事整段粘贴进 Codex 对话框即可——Codex 会用专属 Token 直接向 EvolvMem 下载安装包、解压、安装并完成自检，无需手动传 .zip 文件。</div>
        <pre id="team-codex-prompt" class="team-code-pre team-prompt-pre">${esc(codexPrompt)}</pre>
      </div>

      <div class="team-guide-card">
        <div class="team-guide-head">
          <strong>方案 A · 本机 PowerShell 手动安装（自动直连拉包）</strong>
          <div class="team-guide-btns">
            <button type="button" class="btn btn-sm" data-act="team-download-zip">📦 手动下载 (.zip)</button>
            <button type="button" class="btn btn-sm" data-act="team-copy-el" data-target="team-cmd-win">复制命令</button>
          </div>
        </div>
        <pre id="team-cmd-win" class="team-code-pre">${esc(winCmd)}</pre>
      </div>

      <div class="team-guide-card">
        <div class="team-guide-head">
          <strong>方案 B · 纯局域网 MCP 接入（Codex CLI / Claude Code / Cursor）</strong>
          <button type="button" class="btn btn-sm" data-act="team-copy-el" data-target="team-cmd-cli">复制 Codex 命令</button>
        </div>
        <pre id="team-cmd-cli" class="team-code-pre">${esc(cliCmd)}</pre>
        <div class="team-guide-subhead">
          <span class="muted">通用 HTTP MCP JSON（Cursor / Windsurf / 其他支持 Streamable HTTP 的客户端）</span>
          <button type="button" class="btn btn-sm btn-ghost" data-act="team-copy-el" data-target="team-cmd-json">复制 JSON</button>
        </div>
        <pre id="team-cmd-json" class="team-code-pre">${esc(mcpJson)}</pre>
      </div>

      <div class="team-guide-card">
        <div class="team-guide-head">
          <strong>方案 C · Web 控制台登录（可选）</strong>
          <button type="button" class="btn btn-sm btn-ghost" data-act="team-copy-text" data-text="${esc(webEntry)}">复制入口地址</button>
        </div>
        <div class="team-web-note">
          <div>入口：<code>${esc(webEntry)}</code></div>
          ${u.openId
            ? `<div>飞书已绑定（<code>${esc(u.openId)}</code>）。若需使用 Web 控制台，确认该同事所属部门已在总控台开通 EvolvMem 访问权限；局域网 MCP 接入即时生效。</div>`
            : `<div class="muted">尚未关联飞书账号：在本页点「编辑」从飞书通讯录选中该同事即可完成绑定。</div>`}
        </div>
      </div>

      <div class="team-modal-foot">
        <button type="button" class="btn btn-primary" data-act="close-modal">完成并关闭</button>
      </div>
    </div>`;

    E.openModal("接入指引 · " + (u.displayName || uid) + " (" + uid + ")", html);
  }

  E.openTeamGuideModal = openTeamGuideModal;

  const fsPicker = {
    mode: "provision",
    query: "",
    dept: "",
    selectedOid: "",
    editUid: "",
    devManuallyEdited: false,
    composing: false
  };

  function getFeishuDir() {
    const ta = E.state && E.state.teamAccess;
    if (ta && ta.feishu_directory && typeof ta.feishu_directory === "object") {
      return ta.feishu_directory;
    }
    return { available: false, members: [], departments: [], member_count: 0, synced_at: "" };
  }

  function findFeishuMember(oid) {
    if (!oid) return null;
    const dir = getFeishuDir();
    return (dir.members || []).find(function (m) { return m.open_id === oid; }) || null;
  }

  function renderFeishuPickerRows(mode, editUid) {
    const dir = getFeishuDir();
    const members = Array.isArray(dir.members) ? dir.members : [];
    const q = String(fsPicker.query || "").trim().toLowerCase();
    const dept = String(fsPicker.dept || "").trim();
    const filtered = members.filter(function (m) {
      if (dept && !(Array.isArray(m.departments) && m.departments.indexOf(dept) >= 0)) return false;
      if (!q) return true;
      const hay = [m.name, m.en_name, m.department_label, m.suggested_id, m.employee_id].join(" ").toLowerCase();
      return hay.indexOf(q) >= 0;
    });

    // Show available (unbound) colleagues first, already-bound colleagues after
    filtered.sort(function (a, b) {
      const aBound = !!(a.bound_user_id && a.bound_user_id !== editUid);
      const bBound = !!(b.bound_user_id && b.bound_user_id !== editUid);
      if (aBound !== bBound) return aBound ? 1 : -1;
      return String(a.name || "").localeCompare(String(b.name || ""), "zh-Hans-CN");
    });

    if (!filtered.length) {
      return `<div class="team-fs-empty">没有匹配的飞书通讯录成员</div>`;
    }
    return filtered.map(function (m) {
      const boundOther = !!(m.bound_user_id && m.bound_user_id !== editUid);
      const isSelected = fsPicker.selectedOid && fsPicker.selectedOid === m.open_id;
      return `<button type="button" class="team-fs-row ${isSelected ? "is-selected" : ""} ${boundOther ? "is-bound" : ""}"
        data-act="team-fs-pick" data-mode="${esc(mode)}" data-oid="${esc(m.open_id)}" ${boundOther ? "disabled" : ""}>
        <div class="team-fs-row-main">
          <span class="team-fs-name">${esc(m.name)}</span>
          ${m.department_label ? `<span class="badge">${esc(m.department_label)}</span>` : ""}
        </div>
        <div class="team-fs-row-meta">
          ${boundOther
            ? `<span class="badge badge-ok">已开通 · ${esc(m.bound_user_id)}</span>`
            : `<code class="team-uid-tag">${esc(m.suggested_id || "")}</code>`}
        </div>
      </button>`;
    }).join("");
  }

  function renderFeishuPickerShell(mode, editUid) {
    const dir = getFeishuDir();
    const depts = Array.isArray(dir.departments) ? dir.departments : [];
    const picked = findFeishuMember(fsPicker.selectedOid);
    const showBrowser = !picked;

    const pickedBanner = picked
      ? `<div class="team-fs-selected" id="team-fs-selected-box">
          <div class="team-fs-selected-info">
            <span class="badge badge-ok">已选飞书成员</span>
            <b>${esc(picked.name)}</b>
            ${picked.department_label ? `<span class="badge">${esc(picked.department_label)}</span>` : ""}
            <code class="team-uid-tag">…${esc(picked.open_id.slice(-8))}</code>
          </div>
          <div class="team-fs-selected-ops">
            <button type="button" class="btn btn-sm btn-ghost" data-act="team-fs-clear" data-mode="${esc(mode)}">更换</button>
            ${mode === "edit" ? `<button type="button" class="btn btn-sm btn-ghost" data-act="team-fs-unbind-edit">解绑</button>` : ""}
          </div>
        </div>`
      : "";

    return `<div class="team-fs-box" id="team-fs-box">
      <div class="team-fs-head">
        <strong>从飞书通讯录选择同事${mode === "provision" ? " *" : ""}</strong>
        <span class="muted" style="font-size:11.5px">共 ${dir.member_count || 0} 位在职${dir.synced_at ? " · 同步于 " + esc(dir.synced_at) : ""}</span>
      </div>
      ${pickedBanner}
      <div id="team-fs-browser" ${showBrowser ? "" : "hidden"}>
        <div class="team-fs-filters">
          <input type="search" id="team-fs-search" class="team-fs-search" value="${esc(fsPicker.query)}" placeholder="搜索姓名、英文名或部门…" autocomplete="off" />
          <select id="team-fs-dept" class="compact-select team-fs-dept">
            <option value="">全部部门 (${dir.member_count || 0})</option>
            ${depts.map(function (d) {
              return `<option value="${esc(d)}" ${fsPicker.dept === d ? "selected" : ""}>${esc(d)}</option>`;
            }).join("")}
          </select>
        </div>
        <div class="team-fs-list" id="team-fs-list" role="listbox">${renderFeishuPickerRows(mode, editUid)}</div>
      </div>
    </div>`;
  }

  function refreshFeishuPickerListDom() {
    const doc = root.document;
    if (!doc) return;
    const listEl = doc.getElementById("team-fs-list");
    if (!listEl) return;
    listEl.innerHTML = renderFeishuPickerRows(fsPicker.mode, fsPicker.editUid);
  }

  function bindFeishuPickerDomListeners() {
    const doc = root.document;
    if (!doc || E._teamFsListenersBound) return;
    E._teamFsListenersBound = true;
    doc.addEventListener("compositionstart", function (ev) {
      if (ev.target && ev.target.id === "team-fs-search") fsPicker.composing = true;
    });
    doc.addEventListener("compositionend", function (ev) {
      if (ev.target && ev.target.id === "team-fs-search") {
        fsPicker.composing = false;
        fsPicker.query = ev.target.value || "";
        refreshFeishuPickerListDom();
      }
    });
    doc.addEventListener("input", function (ev) {
      const t = ev.target;
      if (!t) return;
      if (t.id === "team-fs-search") {
        if (fsPicker.composing) return;
        fsPicker.query = t.value || "";
        refreshFeishuPickerListDom();
      } else if (t.id === "team-prov-id") {
        if (!fsPicker.devManuallyEdited) {
          const devEl = doc.getElementById("team-prov-dev");
          const v = (t.value || "").trim().toLowerCase();
          if (devEl) devEl.value = v ? "lan-" + v : "";
        }
      } else if (t.id === "team-prov-dev") {
        fsPicker.devManuallyEdited = true;
      } else if (t.id === "team-del-confirm-uid") {
        syncCleanupModalState();
      }
    });
    doc.addEventListener("change", function (ev) {
      const t = ev.target;
      if (t && t.id === "team-fs-dept") {
        fsPicker.dept = t.value || "";
        refreshFeishuPickerListDom();
      } else if (t && (t.id === "team-del-tokens" || t.id === "team-del-db" || t.id === "team-del-account")) {
        syncCleanupModalState();
      }
    });
  }

  bindFeishuPickerDomListeners();

  function openProvisionModal() {
    const dir = getFeishuDir();
    fsPicker.mode = "provision";
    fsPicker.query = "";
    fsPicker.dept = "";
    fsPicker.selectedOid = "";
    fsPicker.editUid = "";
    fsPicker.devManuallyEdited = false;
    fsPicker.composing = false;

    const fsAvailable = !!dir.available;
    E.openModal("开通同事接入", `<div class="team-modal-stack">
      ${fsAvailable
        ? renderFeishuPickerShell("provision", "")
        : `<div class="banner banner-warn" style="margin:0">未检测到飞书通讯录同步库，当前回退为手工填写。</div>`}
      <input type="hidden" id="team-prov-openid" value="" />
      <div class="pm-field-row">
        <label class="team-field">
          <span>显示名称${fsAvailable ? "（由飞书通讯录自动同步）" : ""}</span>
          <input type="text" id="team-prov-name" placeholder="${fsAvailable ? "请先在上方选择飞书同事" : "例如 张三"}" ${fsAvailable ? "readonly" : ""} autocomplete="off" />
        </label>
        <label class="team-field">
          <span>账号 ID（英文标识，用于建库与客户端）*</span>
          <input type="text" id="team-prov-id" placeholder="选中同事后自动生成，可微调" autocomplete="off" />
        </label>
      </div>
      <div class="pm-field-row">
        <label class="team-field">
          <span>设备标识</span>
          <input type="text" id="team-prov-dev" placeholder="自动生成 lan-账号" autocomplete="off" />
        </label>
        <label class="team-field">
          <span>设备备注（可选）</span>
          <input type="text" id="team-prov-label" placeholder="例如 公司 Windows 笔记本" autocomplete="off" />
        </label>
      </div>
      <div class="team-check-row">
        <label class="team-check-item"><input type="checkbox" id="team-prov-exp" checked /> <span>允许只读我的经验库</span></label>
        <label class="team-check-item"><input type="checkbox" id="team-prov-hist" /> <span>允许只读我的历史会话</span></label>
        <label class="team-check-item"><input type="checkbox" id="team-prov-admin-read" /> <span>同时允许我（管理员）只读该同事的库</span></label>
      </div>
      <p class="muted" style="margin:0;font-size:12px">提交后自动创建成员账号、绑定飞书身份、初始化独立 PostgreSQL 历史库并签发 LAN MCP Token（热重载即时生效）。</p>
      <div class="team-modal-foot">
        <button type="button" class="btn" data-act="close-modal">取消</button>
        <button type="button" class="btn btn-primary" id="team-prov-btn" data-act="team-provision-submit" ${fsAvailable ? "disabled" : ""}>开通并生成接入指引</button>
      </div>
    </div>`);
  }

  function openEditMemberModal(u) {
    const dir = getFeishuDir();
    const fsAvailable = !!dir.available;
    fsPicker.mode = "edit";
    fsPicker.query = "";
    fsPicker.dept = "";
    fsPicker.selectedOid = u.openId || "";
    fsPicker.editUid = u.id;
    fsPicker.composing = false;

    const picked = findFeishuMember(u.openId || "");
    E.openModal("编辑成员 · " + u.id, `<div class="team-modal-stack">
      ${fsAvailable
        ? renderFeishuPickerShell("edit", u.id)
        : ""}
      <input type="hidden" id="team-edit-openid" value="${esc(u.openId || "")}" />
      <label class="team-field">
        <span>显示名称${picked ? "（跟随飞书通讯录）" : ""}</span>
        <input type="text" id="team-edit-name" value="${esc(picked ? picked.name : (u.displayName || u.id))}" ${picked ? "readonly" : ""} autocomplete="off" />
      </label>
      ${!fsAvailable
        ? `<label class="team-field">
            <span>飞书 open_id（留空即解绑）</span>
            <input type="text" id="team-edit-openid-manual" value="${esc(u.openId || "")}" placeholder="例如 ou_xxxx" autocomplete="off" />
          </label>`
        : ""}
      <div class="team-modal-foot">
        <button type="button" class="btn" data-act="close-modal">取消</button>
        <button type="button" class="btn btn-primary" id="team-edit-btn" data-act="team-edit-submit" data-id="${esc(u.id)}">保存修改</button>
      </div>
    </div>`);
  }

  function syncCleanupModalState() {
    const doc = root.document;
    if (!doc) return;
    const tokChk = doc.getElementById("team-del-tokens");
    const dbChk = doc.getElementById("team-del-db");
    const accChk = doc.getElementById("team-del-account");
    const confirmWrap = doc.getElementById("team-del-confirm-wrap");
    const confirmInput = doc.getElementById("team-del-confirm-uid");
    const submitBtn = doc.getElementById("team-del-submit-btn");
    if (!submitBtn) return;

    const delAcc = !!(accChk && accChk.checked);
    if (tokChk) {
      const hasTok = tokChk.getAttribute("data-has") === "1";
      if (delAcc && hasTok) {
        tokChk.checked = true;
        tokChk.disabled = true;
      } else {
        tokChk.disabled = !hasTok;
      }
    }
    if (dbChk) {
      const hasDb = dbChk.getAttribute("data-has") === "1";
      if (delAcc && hasDb) {
        dbChk.checked = true;
        dbChk.disabled = true;
      } else {
        dbChk.disabled = !hasDb;
      }
    }

    const delDb = !!(dbChk && dbChk.checked);
    const revTok = !!(tokChk && tokChk.checked);
    const needsConfirm = delDb || delAcc;
    if (confirmWrap) confirmWrap.hidden = !needsConfirm;

    const expected = (confirmInput && confirmInput.getAttribute("data-expected")) || "";
    const typed = (confirmInput && confirmInput.value || "").trim().toLowerCase();
    const confirmOk = !needsConfirm || (expected && typed === expected.toLowerCase());
    const anyChecked = revTok || delDb || delAcc;
    submitBtn.disabled = !(anyChecked && confirmOk);
    submitBtn.textContent = delAcc ? "确认彻底删除账号与数据" : (delDb ? "确认删除凭据与数据库" : "确认吊销所选凭据");
  }

  E._syncCleanupModalState = syncCleanupModalState;

  function openCleanupMemberModal(u) {
    const s = E.state;
    const ta = s.teamAccess || {};
    const uidKey = String(u.id || "").toLowerCase();
    const dbName = (ta.history_dbs && (ta.history_dbs[u.id] || ta.history_dbs[uidKey])) || "";
    const creds = (ta.credentials || []).filter(function (c) { return String(c.user_id || "").toLowerCase() === uidKey; });
    const ms = (ta.member_status && (ta.member_status[uidKey] || ta.member_status[u.id])) || {};
    const hdb = ms.history_db || {};
    const exp = ms.experience || {};
    const szStr = hdb.size_bytes ? formatBytesShort(hdb.size_bytes) : "";
    const hasTok = creds.length > 0;
    const hasDb = !!dbName;

    E.openModal("清理 / 删除成员资源 · " + (u.displayName || u.id) + " (" + u.id + ")", `<div class="team-modal-stack">
      <div class="team-cleanup-summary">
        <div><span>成员账号</span><b>${esc(u.displayName || u.id)}</b> <code class="team-uid-tag">${esc(u.id)}</code> <span class="badge ${u.enabled ? "badge-ok" : "badge-danger"}">${u.enabled ? "启用中" : "已停用"}</span></div>
        <div><span>MCP 凭据</span><b>${creds.length} 枚</b> ${creds.length ? creds.map(function (c) { return `<code>${esc(c.device_id)} (${esc(c.token_id)})</code>`; }).join(" ") : `<span class="muted">无</span>`}</div>
        <div><span>独立历史库</span>${dbName ? `<code>${esc(dbName)}</code> <span class="muted">${[szStr, `${Number(hdb.block_count || 0)} 段会话`, `${Number(hdb.context_count || 0)} 条上下文`].filter(Boolean).join(" · ")}</span>` : `<span class="muted">未建库</span>`}</div>
        <div><span>共享经验条数</span><b>${Number(exp.active_notes || 0)} 条</b></div>
      </div>

      <div class="team-cleanup-checks">
        <label class="team-check-item">
          <input type="checkbox" id="team-del-tokens" data-has="${hasTok ? "1" : "0"}" ${hasTok ? "checked" : "disabled"} />
          <span>吊销该账号全部 LAN MCP 凭据（${creds.length} 枚，即时失效）</span>
        </label>
        <label class="team-check-item">
          <input type="checkbox" id="team-del-db" data-has="${hasDb ? "1" : "0"}" ${hasDb ? "checked" : "disabled"} />
          <span>永久删除独立 PG 历史库${dbName ? ` <code>${esc(dbName)}</code>` : ""} 并从路由配置移除</span>
        </label>
        <label class="team-check-item">
          <input type="checkbox" id="team-del-account" />
          <span>彻底删除成员账号、跨库授权、飞书登录会话及个人经验数据（同时清除凭据与独立库）</span>
        </label>
      </div>

      <div class="team-cleanup-danger-box">
        ⚠ 删除 PostgreSQL 历史库与注销账号不可恢复；磁盘上若存在旧版只读 SQLite 目录会保留不动。
      </div>

      <div id="team-del-confirm-wrap" class="team-cleanup-confirm" ${hasDb ? "" : "hidden"}>
        <label class="team-field">
          <span>安全确认：请输入账号 ID <code>${esc(u.id)}</code> 后才能执行不可逆删除</span>
          <input type="text" id="team-del-confirm-uid" data-expected="${esc(u.id)}" placeholder="输入 ${esc(u.id)}" autocomplete="off" />
        </label>
      </div>

      <div class="team-modal-foot">
        <button type="button" class="btn" data-act="close-modal">取消</button>
        <button type="button" class="btn btn-danger" id="team-del-submit-btn" data-act="team-cleanup-submit" data-id="${esc(u.id)}">确认执行清理</button>
      </div>
    </div>`);
    syncCleanupModalState();
  }

  E._openCleanupMemberModal = openCleanupMemberModal;

  function openGrantAndViewModal(u) {
    const s = E.state;
    const ownerUser = s.controlUsers.find(function (x) { return x.id === s.ownerId; }) ||
      s.controlUsers.find(function (x) { return x.isAdmin; }) || null;
    const ownerName = (ownerUser && ownerUser.displayName) || s.ownerId || "我的账号";
    E.openModal("开通只读权限并查看 · " + (u.displayName || u.id), `<div class="team-modal-stack">
      <div class="banner banner-info" style="margin:0">
        跨库访问默认拒绝；为 <b>${esc(ownerName)}</b> 开通对 <b>${esc(u.displayName || u.id)}</b>（<code>${esc(u.id)}</code>）的只读授权后，即可立即切换查看其库内容（不可写入）。
      </div>
      <div class="team-check-row">
        <label class="team-check-item"><input type="checkbox" id="team-gv-exp" checked /> <span>允许只读 TA 的经验库</span></label>
        <label class="team-check-item"><input type="checkbox" id="team-gv-hist" checked /> <span>允许只读 TA 的历史会话</span></label>
      </div>
      <div class="team-modal-foot">
        <button type="button" class="btn" data-act="close-modal">取消</button>
        <button type="button" class="btn btn-primary" id="team-gv-submit-btn" data-act="team-grant-view-submit" data-id="${esc(u.id)}">开通并立即查看 →</button>
      </div>
    </div>`);
  }

  E._openGrantAndViewModal = openGrantAndViewModal;

  E.handleTeamAccessAction = function (act, ds) {
    const s = E.state;
    const doc = root.document;
    if (act && act.startsWith("fleet-") && typeof E.handleClientFleetAction === "function") {
      return E.handleClientFleetAction(act, ds);
    }

    if (act === "team-copy-text") {
      copyTextSafe(ds.text || "");
      return false;
    }
    if (act === "team-copy-el") {
      const el = doc && ds.target ? doc.getElementById(ds.target) : null;
      copyTextSafe(el ? el.textContent : "");
      return false;
    }
    if (act === "team-download-zip") {
      if (s.apiMode !== "live") {
        E.toast("离线演示模式不可下载安装包", "warn");
        return false;
      }
      root.fetch("/api/console-v2/control/windows-client.zip", { credentials: "same-origin" }).then(function (resp) {
        if (!resp.ok) {
          return resp.json().catch(function () { return {}; }).then(function (j) {
            E.toast("安装包下载失败：" + (j.error || resp.status), "danger");
          });
        }
        return resp.blob().then(function (blob) {
          const url = root.URL && root.URL.createObjectURL ? root.URL.createObjectURL(blob) : null;
          if (!url || !doc) {
            root.location.href = "/api/console-v2/control/windows-client.zip";
            return;
          }
          const a = doc.createElement("a");
          a.href = url;
          a.download = "evolvmem-windows-client.zip";
          doc.body.appendChild(a);
          a.click();
          a.remove();
          setTimeout(function () { root.URL.revokeObjectURL(url); }, 2000);
          E.toast("已开始下载 evolvmem-windows-client.zip");
        });
      }).catch(function () {
        E.toast("下载请求失败，请检查网络连接", "danger");
      });
      return false;
    }
    if (act === "team-open-guide") {
      openTeamGuideModal(ds.id || "", null, null, null);
      return false;
    }
    if (act === "team-open-provision") {
      openProvisionModal();
      return false;
    }
    if (act === "team-fs-pick") {
      const oid = ds.oid || "";
      const mode = ds.mode || fsPicker.mode || "provision";
      const m = findFeishuMember(oid);
      if (!m || !doc) return false;
      fsPicker.selectedOid = m.open_id;
      const box = doc.getElementById("team-fs-box");
      if (box) box.outerHTML = renderFeishuPickerShell(mode, fsPicker.editUid);
      if (mode === "provision") {
        const oidEl = doc.getElementById("team-prov-openid");
        const nameEl = doc.getElementById("team-prov-name");
        const idEl = doc.getElementById("team-prov-id");
        const devEl = doc.getElementById("team-prov-dev");
        const btnEl = doc.getElementById("team-prov-btn");
        if (oidEl) oidEl.value = m.open_id;
        if (nameEl) nameEl.value = m.name || "";
        if (idEl) idEl.value = m.suggested_id || "";
        fsPicker.devManuallyEdited = false;
        if (devEl) devEl.value = m.suggested_id ? "lan-" + m.suggested_id : "";
        if (btnEl) btnEl.disabled = false;
      } else if (mode === "edit") {
        const oidEl = doc.getElementById("team-edit-openid");
        const nameEl = doc.getElementById("team-edit-name");
        if (oidEl) oidEl.value = m.open_id;
        if (nameEl) {
          nameEl.value = m.name || "";
          nameEl.readOnly = true;
        }
      }
      return false;
    }
    if (act === "team-fs-clear") {
      const mode = ds.mode || fsPicker.mode || "provision";
      if (!doc) return false;
      fsPicker.selectedOid = "";
      const box = doc.getElementById("team-fs-box");
      if (box) box.outerHTML = renderFeishuPickerShell(mode, fsPicker.editUid);
      if (mode === "provision") {
        const oidEl = doc.getElementById("team-prov-openid");
        const nameEl = doc.getElementById("team-prov-name");
        const idEl = doc.getElementById("team-prov-id");
        const devEl = doc.getElementById("team-prov-dev");
        const btnEl = doc.getElementById("team-prov-btn");
        if (oidEl) oidEl.value = "";
        if (nameEl) nameEl.value = "";
        if (idEl) idEl.value = "";
        if (devEl) devEl.value = "";
        if (btnEl) btnEl.disabled = true;
      }
      const searchEl = doc.getElementById("team-fs-search");
      if (searchEl) searchEl.focus();
      return false;
    }
    if (act === "team-fs-unbind-edit") {
      if (!doc) return false;
      fsPicker.selectedOid = "";
      const box = doc.getElementById("team-fs-box");
      if (box) box.outerHTML = renderFeishuPickerShell("edit", fsPicker.editUid);
      const oidEl = doc.getElementById("team-edit-openid");
      const nameEl = doc.getElementById("team-edit-name");
      if (oidEl) oidEl.value = "";
      if (nameEl) nameEl.readOnly = false;
      return false;
    }
    if (act === "team-provision-submit") {
      if (teamBusy || !doc) return false;
      const dir = getFeishuDir();
      const openId = (doc.getElementById("team-prov-openid")?.value || "").trim();
      if (dir.available && !openId) {
        E.toast("请先从飞书通讯录选择要开通的同事", "warn");
        return false;
      }
      const uid = (doc.getElementById("team-prov-id")?.value || "").trim().toLowerCase();
      if (!/^[a-z][a-z0-9_-]{1,31}$/.test(uid)) {
        E.toast("账号 ID 需为 2~32 位小写字母/数字/下划线/连字符，且以字母开头", "warn");
        return false;
      }
      const payload = {
        action: "provision_colleague",
        id: uid,
        display_name: (doc.getElementById("team-prov-name")?.value || "").trim() || uid,
        device_id: (doc.getElementById("team-prov-dev")?.value || "").trim(),
        device_label: (doc.getElementById("team-prov-label")?.value || "").trim(),
        open_id: openId,
        allow_manual_without_feishu: !dir.available,
        grant_experience_read: !!doc.getElementById("team-prov-exp")?.checked,
        grant_history_read: !!doc.getElementById("team-prov-hist")?.checked,
        grant_admin_read: !!doc.getElementById("team-prov-admin-read")?.checked
      };
      if (s.apiMode !== "live" || !E.api) {
        E.toast("仅正式环境支持开通同事与建库", "warn");
        return false;
      }
      const btn = doc.getElementById("team-prov-btn");
      teamBusy = true;
      if (btn) { btn.disabled = true; btn.textContent = "正在建库与签发…"; }
      E.api.postControlTeamAction(payload, "同事接入已开通，LAN MCP 自动热重载生效").then(function (data) {
        if (data && data.ok) {
          if (data.token && data.token.raw_token) sessionMintedTokens.set(uid, data.token);
          const pid = (data.user && data.user.principal_id) || "";
          openTeamGuideModal(uid, data.token || null, data.endpoints || null, data.db || null, pid);
        }
      }).finally(function () {
        teamBusy = false;
        if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = "开通并生成接入指引"; }
      });
      return false;
    }
    if (act === "team-reissue-fill-guide") {
      if (teamBusy || !doc || s.apiMode !== "live" || !E.api) return false;
      const uid = ds.id || "";
      const u = s.controlUsers.find(function (x) { return x.id === uid; });
      if (!uid || (u && u.isAdmin)) return false;
      const creds = ((s.teamAccess && s.teamAccess.credentials) || []).filter(function (c) { return c.user_id === uid; });
      const preferredCred = creds.find(function (c) { return c.device_id === "lan-" + uid; }) || creds[0] || null;
      const devId = (preferredCred && preferredCred.device_id) || ("lan-" + uid);
      const devLabel = (preferredCred && preferredCred.label) || "";
      const btn = doc.getElementById("team-reissue-fill-btn");
      teamBusy = true;
      if (btn) { btn.disabled = true; btn.textContent = "正在重签并填入…"; }
      E.api.postControlTeamAction({
        action: "issue_mcp_token",
        user_id: uid,
        device_id: devId,
        label: devLabel,
        replace_device: true
      }, "已重签 Token 并自动填入提示词，旧凭据已作废").then(function (data) {
        if (data && data.ok) {
          if (data.token && data.token.raw_token) sessionMintedTokens.set(uid, data.token);
          openTeamGuideModal(uid, data.token || null, data.endpoints || null, null, data.principal_id || "");
        }
      }).finally(function () {
        teamBusy = false;
        if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = "🔑 重签并自动填入 Token"; }
      });
      return false;
    }
    if (act === "team-open-issue") {
      const uid = ds.id || "";
      const u = s.controlUsers.find(function (x) { return x.id === uid; });
      const titleName = u ? u.displayName : uid;
      E.openModal("签发 / 重签 MCP Token · " + titleName, `<div class="team-modal-stack">
        <div class="pm-field-row">
          <label class="team-field">
            <span>设备标识</span>
            <input type="text" id="team-issue-dev" value="${esc("lan-" + uid)}" autocomplete="off" />
          </label>
          <label class="team-field">
            <span>设备备注（可选）</span>
            <input type="text" id="team-issue-label" placeholder="例如 win-pc / macbook" autocomplete="off" />
          </label>
        </div>
        <div class="team-check-row">
          <label class="team-check-item"><input type="checkbox" id="team-issue-replace" checked /> <span>同名设备重签时自动吊销旧 Token</span></label>
        </div>
        <div class="team-modal-foot">
          <button type="button" class="btn" data-act="close-modal">取消</button>
          <button type="button" class="btn btn-primary" id="team-issue-btn" data-act="team-issue-submit" data-id="${esc(uid)}">签发 Token</button>
        </div>
      </div>`);
      return false;
    }
    if (act === "team-issue-submit") {
      if (teamBusy || !doc) return false;
      const uid = ds.id || "";
      if (!uid || s.apiMode !== "live" || !E.api) return false;
      const payload = {
        action: "issue_mcp_token",
        user_id: uid,
        device_id: (doc.getElementById("team-issue-dev")?.value || "").trim(),
        label: (doc.getElementById("team-issue-label")?.value || "").trim(),
        replace_device: !!doc.getElementById("team-issue-replace")?.checked
      };
      const btn = doc.getElementById("team-issue-btn");
      teamBusy = true;
      if (btn) { btn.disabled = true; btn.textContent = "签发中…"; }
      E.api.postControlTeamAction(payload, "新 MCP 凭据已签发并即时生效").then(function (data) {
        if (data && data.ok) {
          if (data.token && data.token.raw_token) sessionMintedTokens.set(uid, data.token);
          openTeamGuideModal(uid, data.token || null, data.endpoints || null, null, data.principal_id || "");
        }
      }).finally(function () {
        teamBusy = false;
        if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = "签发 Token"; }
      });
      return false;
    }
    if (act === "team-revoke-token") {
      const tid = ds.tid || "";
      const uid = ds.uid || "";
      const dev = ds.dev || "";
      E.openModal("确认吊销 MCP 凭据", `<div class="team-modal-stack">
        <p style="margin:0">确认吊销成员 <b>${esc(uid)}</b> 设备 <code>${esc(dev)}</code>（凭据 <code>${esc(tid)}</code>）的接入权限？</p>
        <p class="muted" style="margin:0;font-size:12.5px">吊销后该设备将在 1 秒内无法调用局域网 MCP，需要重新签发 Token。</p>
        <div class="team-modal-foot">
          <button type="button" class="btn" data-act="close-modal">取消</button>
          <button type="button" class="btn btn-danger" id="team-revoke-btn" data-act="team-revoke-confirm" data-tid="${esc(tid)}">确认吊销</button>
        </div>
      </div>`);
      return false;
    }
    if (act === "team-revoke-confirm") {
      if (teamBusy || s.apiMode !== "live" || !E.api) return false;
      const tid = ds.tid || "";
      const btn = doc && doc.getElementById("team-revoke-btn");
      teamBusy = true;
      if (btn) { btn.disabled = true; btn.textContent = "吊销中…"; }
      E.api.postControlTeamAction({ action: "revoke_mcp_token", token_id: tid }, "MCP 凭据已吊销").then(function (data) {
        if (data && data.ok) {
          sessionMintedTokens.forEach(function (v, k) {
            if (v && v.token_id === tid) sessionMintedTokens.delete(k);
          });
          E.closeModal();
        }
      }).finally(function () {
        teamBusy = false;
        if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = "确认吊销"; }
      });
      return false;
    }
    if (act === "team-ensure-db") {
      if (teamBusy || s.apiMode !== "live" || !E.api) return false;
      teamBusy = true;
      E.api.postControlTeamAction({ action: "ensure_history_db", user_id: ds.id || "" }, "独立历史库已创建并注册")
        .finally(function () { teamBusy = false; });
      return false;
    }
    if (act === "team-open-edit") {
      const uid = ds.id || "";
      const u = s.controlUsers.find(function (x) { return x.id === uid; });
      if (!u) return false;
      openEditMemberModal(u);
      return false;
    }
    if (act === "team-edit-submit") {
      if (teamBusy || !doc || s.apiMode !== "live" || !E.api) return false;
      const uid = ds.id || "";
      const u = s.controlUsers.find(function (x) { return x.id === uid; });
      if (!u) return false;
      const dname = (doc.getElementById("team-edit-name")?.value || "").trim() || u.id;
      const manualOidEl = doc.getElementById("team-edit-openid-manual");
      const openId = ((manualOidEl ? manualOidEl.value : doc.getElementById("team-edit-openid")?.value) || "").trim();
      const btn = doc.getElementById("team-edit-btn");
      teamBusy = true;
      if (btn) { btn.disabled = true; btn.textContent = "保存中…"; }
      E.api.postControlTeamAction({
        action: "update_user",
        id: u.id,
        display_name: dname,
        open_id: openId,
        sync_feishu_name: !!openId,
        enabled: !!u.enabled,
        revision: Number(u.revision || 0)
      }, "成员信息已更新").then(function (data) {
        if (data && data.ok) E.closeModal();
      }).finally(function () {
        teamBusy = false;
        if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = "保存修改"; }
      });
      return false;
    }
    if (act === "team-toggle-grant") {
      if (teamBusy || s.apiMode !== "live" || !E.api) return false;
      const curHist = ds.hist === "1";
      const curExp = ds.exp === "1";
      const nextHist = ds.field === "historyRead" ? !curHist : curHist;
      const nextExp = ds.field === "experienceRead" ? !curExp : curExp;
      teamBusy = true;
      E.api.postControlTeamAction({
        action: "set_grant",
        viewer_id: ds.viewer || "",
        owner_id: ds.owner || "",
        history_read: nextHist,
        experience_read: nextExp,
        revision: Number(ds.rev || 0)
      }, "跨库只读授权已保存").finally(function () { teamBusy = false; });
      return false;
    }
    if (act === "team-refresh-status") {
      if (teamBusy || s.apiMode !== "live" || !E.api) return false;
      teamBusy = true;
      E.api.loadControl().then(function () {
        E.renderAll();
        E.toast("已刷新成员接入状态");
      }).finally(function () { teamBusy = false; });
      return false;
    }
    if (act === "team-view-lib") {
      const uid = ds.id || "";
      if (!uid) return false;
      const lib = (s.availableLibraries || []).find(function (l) { return l.id === uid; });
      if (lib && (lib.can_read_history || lib.can_read_experience)) {
        if (s.apiMode === "live" && E.api && typeof E.api.switchLibrary === "function") {
          const targetRoute = lib.can_read_history ? "history" : (lib.can_read_experience ? "experiences" : "overview");
          E.api.switchLibrary(uid, targetRoute);
        }
        return false;
      }
      const u = s.controlUsers.find(function (x) { return x.id === uid; });
      if (u) openGrantAndViewModal(u);
      return false;
    }
    if (act === "team-grant-view-submit") {
      if (teamBusy || !doc || s.apiMode !== "live" || !E.api) return false;
      const uid = ds.id || "";
      const expRead = !!doc.getElementById("team-gv-exp")?.checked;
      const histRead = !!doc.getElementById("team-gv-hist")?.checked;
      if (!expRead && !histRead) {
        E.toast("请至少勾选一项只读权限", "warn");
        return false;
      }
      const viewerId = s.ownerId || (s.currentUser && s.currentUser.id) || "jiangli";
      const existingG = (s.grants || []).find(function (g) { return g.viewer === viewerId && g.owner === uid; });
      const rev = existingG ? Number(existingG.revision || 0) : 0;
      const btn = doc.getElementById("team-gv-submit-btn");
      teamBusy = true;
      if (btn) { btn.disabled = true; btn.textContent = "正在开通并切换…"; }
      E.api.postControlTeamAction({
        action: "set_grant",
        viewer_id: viewerId,
        owner_id: uid,
        history_read: histRead,
        experience_read: expRead,
        revision: rev
      }, "").then(function (data) {
        if (data && data.ok) {
          E.closeModal();
          E.toast("已开通只读授权，正在切换至 " + uid + " 的库");
          if (typeof E.api.switchLibrary === "function") {
            return E.api.switchLibrary(uid, histRead ? "history" : "experiences");
          }
        }
      }).finally(function () {
        teamBusy = false;
        if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = "开通并立即查看 →"; }
      });
      return false;
    }
    if (act === "team-open-cleanup") {
      const uid = ds.id || "";
      const u = s.controlUsers.find(function (x) { return x.id === uid; });
      if (!u || u.isAdmin) return false;
      openCleanupMemberModal(u);
      return false;
    }
    if (act === "team-cleanup-submit") {
      if (teamBusy || !doc || s.apiMode !== "live" || !E.api) return false;
      const uid = ds.id || "";
      const revTok = !!doc.getElementById("team-del-tokens")?.checked;
      const dropDb = !!doc.getElementById("team-del-db")?.checked;
      const delAcc = !!doc.getElementById("team-del-account")?.checked;
      const confirmUid = (doc.getElementById("team-del-confirm-uid")?.value || "").trim().toLowerCase();
      if (!(revTok || dropDb || delAcc)) {
        E.toast("请至少勾选一项清理操作", "warn");
        return false;
      }
      if ((dropDb || delAcc) && confirmUid !== uid.toLowerCase()) {
        E.toast("请先正确输入确认账号 ID：" + uid, "warn");
        return false;
      }
      const btn = doc.getElementById("team-del-submit-btn");
      teamBusy = true;
      if (btn) { btn.disabled = true; btn.textContent = "正在清理…"; }
      E.api.postControlTeamAction({
        action: "cleanup_colleague",
        user_id: uid,
        revoke_tokens: revTok,
        drop_history_db: dropDb,
        delete_account: delAcc,
        delete_experience_data: delAcc,
        confirm_user_id: confirmUid
      }, "").then(function (data) {
        if (data && data.ok) {
          sessionMintedTokens.delete(uid);
          E.closeModal();
          const parts = [];
          if (Array.isArray(data.revoked_token_ids) && data.revoked_token_ids.length) {
            parts.push("吊销凭据 " + data.revoked_token_ids.length + " 枚");
          }
          if (data.dropped_db) {
            parts.push("已删库 " + data.dropped_db);
          }
          if (data.account_deleted) {
            parts.push("账号已彻底移除");
          }
          E.toast("已完成清理（" + uid + "）：" + (parts.join(" · ") || "无残留项"));
        }
      }).finally(function () {
        teamBusy = false;
        if (btn && btn.isConnected) syncCleanupModalState();
      });
      return false;
    }
    if (act === "team-reg-approve") {
      if (teamBusy || !doc || s.apiMode !== "live" || !E.api) return false;
      const oid = ds.oid || "";
      const idx = ds.idx != null ? String(ds.idx) : "";
      const uid = String(doc.getElementById("reg-approve-uid-" + idx)?.value || "").trim().toLowerCase();
      if (!/^[a-z][a-z0-9_-]{1,31}$/.test(uid)) {
        E.toast("账号 ID 需为 2~32 位小写字母/数字/下划线/连字符，且以字母开头", "warn");
        return false;
      }
      const grantExp = !!doc.getElementById("reg-approve-exp-" + idx)?.checked;
      const issueMcp = !!doc.getElementById("reg-approve-mcp-" + idx)?.checked;
      teamBusy = true;
      E.api.postControlTeamAction({
        action: "approve_registration",
        open_id: oid,
        user_id: uid,
        grant_admin_read: true,
        grant_experience_read: grantExp,
        issue_mcp_token: issueMcp
      }, "已审批通过，已自动创建账号与独立历史库").then(function (data) {
        if (data && data.ok && data.token && data.token.raw_token && data.user && data.user.id) {
          sessionMintedTokens.set(data.user.id, data.token);
          openTeamGuideModal(data.user.id, data.token, data.endpoints, data.db, data.user.principal_id || "");
        }
      }).finally(function () { teamBusy = false; });
      return false;
    }
    if (act === "team-reg-reject") {
      const oid = ds.oid || "";
      const name = ds.name || "该同事";
      E.openModal("拒绝注册申请", `<div class="team-modal-form">
        <p class="secondary" style="margin:0">确认拒绝 <b>${esc(name)}</b> 的注册申请？对方仍可在修改后重新提交。</p>
        <label class="team-field">
          <span>拒绝说明（选填，将展示给申请人）</span>
          <textarea id="reg-reject-note" rows="2" maxlength="300" placeholder="例如：请先在总控台确认部门权限，或更换英文账号 ID"></textarea>
        </label>
        <div class="team-modal-foot">
          <button type="button" class="btn" data-act="close-modal">取消</button>
          <button type="button" class="btn btn-danger" id="reg-reject-submit-btn" data-act="team-reg-reject-submit" data-oid="${esc(oid)}">确认拒绝</button>
        </div>
      </div>`);
      return false;
    }
    if (act === "team-reg-reject-submit") {
      if (teamBusy || !doc || s.apiMode !== "live" || !E.api) return false;
      const oid = ds.oid || "";
      const note = String(doc.getElementById("reg-reject-note")?.value || "").trim();
      const btn = doc.getElementById("reg-reject-submit-btn");
      teamBusy = true;
      if (btn) { btn.disabled = true; btn.textContent = "处理中…"; }
      E.api.postControlTeamAction({
        action: "reject_registration",
        open_id: oid,
        review_note: note
      }, "已拒绝该注册申请").then(function (data) {
        if (data && data.ok) E.closeModal();
      }).finally(function () {
        teamBusy = false;
        if (btn && btn.isConnected) { btn.disabled = false; btn.textContent = "确认拒绝"; }
      });
      return false;
    }
    return false;
  };
})(typeof window !== "undefined" ? window : globalThis);
