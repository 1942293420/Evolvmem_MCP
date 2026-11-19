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
    const head = `
      <div class="page-head">
        <div class="page-head-left">
          <h1>权限与底座</h1>
          <div class="subtabs" role="tablist">
            <button type="button" class="subtab ${s.ctrlSubtab === "users" ? "active" : ""}" data-act="ctrl-subtab" data-sub="users">成员与跨库授权</button>
            <button type="button" class="subtab ${s.ctrlSubtab === "reputation" ? "active" : ""}" data-act="ctrl-subtab" data-sub="reputation">Agent 信誉与配额</button>
            <button type="button" class="subtab ${s.ctrlSubtab === "infra" ? "active" : ""}" data-act="ctrl-subtab" data-sub="infra">数据底座与配置</button>
          </div>
        </div>
      </div>
      ${!w ? `<div class="banner banner-warn">当前为他人授权只读视角，禁用成员启停与跨库授权变更。</div>` : ""}`;

    if (s.ctrlSubtab === "reputation") {
      return `${head}<div class="stage-scroll">
        <section class="panel">
          <div class="panel-head"><h2>多端 Agent 与模型信誉表</h2><button type="button" class="btn btn-sm" data-act="open-rep-l3">防冒充与降级规则 (L3)</button></div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>协同客户端</th><th>运行环境</th><th>绑定模型</th><th>信誉分级</th><th>单次提议上限</th><th>状态说明</th></tr></thead>
              <tbody>
                ${s.agents.map(function (a) {
                  return `<tr><td><b>${esc(a.title)}</b></td><td>${esc(a.os)}</td><td>${esc(a.model)}</td><td><span class="badge">${esc(a.tier)}</span></td><td>${a.quota} 条/会话</td><td>${esc(a.syncNote)}</td></tr>`;
                }).join("")}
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

    return `${head}<div class="stage-scroll">
      <div class="grid-2">
        <section class="panel">
          <div class="panel-head"><h2>成员账号与活动会话</h2></div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>成员</th><th>角色</th><th>活跃会话</th><th>账号控制</th></tr></thead>
              <tbody>
                ${s.controlUsers.map(function (u) {
                  return `<tr><td><b>${esc(u.displayName)}</b></td><td>${u.isAdmin ? "系统管理员" : "普通成员"}</td><td>${u.activeSessions == null ? "尚未接入" : u.activeSessions + " 个"}</td>
                    <td><button type="button" class="btn btn-sm ${u.enabled ? "btn-ok" : "btn-danger"}" data-act="toggle-user" data-id="${esc(u.id)}" ${w && !u.isAdmin ? "" : "disabled"}>${u.enabled ? "启用中" : "已停用"}</button></td></tr>`;
                }).join("")}
              </tbody>
            </table>
          </div>
        </section>

        <section class="panel">
          <div class="panel-head"><h2>定向跨库只读授权</h2></div>
          ${s.grants.map(function (g, idx) {
            return `<div style="padding:12px 14px;border-radius:10px;background:var(--bg-subtle);border:1px solid var(--line);display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
              <div><b>${esc(g.viewer)}</b> → ${esc(g.owner)}</div>
              <div style="display:flex;gap:8px;flex-wrap:wrap">
                <button type="button" class="btn btn-sm ${g.historyRead ? "btn-primary" : ""}" data-act="toggle-grant" data-idx="${idx}" data-field="historyRead" ${w ? "" : "disabled"}>读取历史：${g.historyRead ? "允许" : "禁止"}</button>
                <button type="button" class="btn btn-sm ${g.experienceRead ? "btn-primary" : ""}" data-act="toggle-grant" data-idx="${idx}" data-field="experienceRead" ${w ? "" : "disabled"}>读取经验：${g.experienceRead ? "允许" : "禁止"}</button>
              </div>
            </div>`;
          }).join("")}
        </section>
      </div></div>`;
  };
})(typeof window !== "undefined" ? window : globalThis);
