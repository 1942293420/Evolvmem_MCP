(function (root) {
  "use strict";
  const E = root.EvolvMemV2;
  if (!E) return;
  const { esc } = E;

  function relTime(isoStr) {
    if (!isoStr) return "—";
    const ms = Date.parse(isoStr);
    if (!Number.isFinite(ms)) return String(isoStr).slice(0, 16);
    const mins = Math.floor((Date.now() - ms) / 60000);
    if (mins < 1) return "刚刚";
    if (mins < 60) return mins + " 分钟前";
    const hrs = Math.floor(mins / 60);
    if (hrs < 24) return hrs + " 小时前";
    return Math.floor(hrs / 24) + " 天前";
  }

  function fmtBytes(n) {
    const v = Number(n || 0);
    if (!v || v <= 0) return "—";
    if (v >= 1024 * 1024 * 1024) return (v / (1024 * 1024 * 1024)).toFixed(1) + " GB";
    if (v >= 1024 * 1024) return (v / (1024 * 1024)).toFixed(1) + " MB";
    return Math.round(v / 1024) + " KB";
  }

  function healthBadge(h) {
    if (h === "healthy") return `<span class="badge badge-ok">● 正常</span>`;
    if (h === "behind") return `<span class="badge badge-warn">● 落后/待传</span>`;
    if (h === "offline_or_error") return `<span class="badge badge-danger">● 失联/故障</span>`;
    return `<span class="badge">○ 未上报</span>`;
  }

  E.renderClientFleetSection = function () {
    const s = E.state || {};
    const doc = root.document;
    const cf = s.clientFleet || null;
    if (!cf) {
      return `<section class="panel"><div class="panel-head"><h2>桌面客户端状态与灰度发布</h2><button type="button" class="btn btn-sm" data-act="fleet-refresh">↻ 加载</button></div><p class="muted" style="margin:0">正在加载客户端心跳、签名版本与排除策略…</p></section>`;
    }
    const devices = Array.isArray(cf.devices) ? cf.devices : [];
    const rel = cf.releases || {};
    const channels = rel.channels || {};
    const versions = Array.isArray(rel.versions) ? rel.versions : [];
    const policies = Array.isArray(cf.policies) ? cf.policies : [];
    const verOpts = versions.filter(v => v.signature_ok).map(v => v.version);

    const devRows = devices.length
      ? devices.map(function (d) {
          const errs = Array.isArray(d.error_codes) && d.error_codes.length ? d.error_codes.join(", ") : "—";
          return `<tr>
            <td><b>${esc(d.user_id || "—")}</b><br/><code class="mono">${esc(d.device_id)}</code></td>
            <td>${healthBadge(d.health)}<br/><small class="muted">${esc(d.last_heartbeat_at ? relTime(d.last_heartbeat_at) : "无心跳")}</small></td>
            <td><code>${esc(d.version || "—")}</code><br/><small class="muted">目标 ${esc(d.target_version || "—")}</small></td>
            <td>
              <select class="input" style="min-width:92px" id="fleet-dev-ch-${esc(d.device_id)}">
                ${["canary", "early", "stable"].map(c => `<option value="${c}" ${d.channel === c ? "selected" : ""}>${c}</option>`).join("")}
              </select>
              <input class="input" style="width:120px;margin-top:4px" id="fleet-dev-pin-${esc(d.device_id)}" placeholder="锁版(留空随渠道)" value="${esc(d.pinned_version || "")}" />
            </td>
            <td><small>待传 ${esc(d.pending_versions || 0)} · 失败 ${esc(d.pending_failed_versions || 0)}<br/>Hooks: ${esc(d.hooks_status || "unknown")} · 磁盘: ${esc(fmtBytes(d.disk_free_bytes))}</small><br/><small class="muted">${esc(errs)}</small></td>
            <td><button type="button" class="btn btn-sm" data-act="fleet-save-device" data-dev="${esc(d.device_id)}">保存</button></td>
          </tr>`;
        }).join("")
      : `<tr><td colspan="6" class="muted">暂无客户端心跳或设备记录</td></tr>`;

    const chNames = ["canary", "early", "stable"];
    const chRows = chNames.map(function (cname) {
      const cfg = channels[cname] || { version: "", rollout_percent: 100, halted: false, rollback_to: "" };
      return `<tr>
        <td><b>${esc(cname)}</b> ${cfg.halted ? `<span class="badge badge-danger">已暂停</span>` : `<span class="badge badge-ok">发布中</span>`}</td>
        <td><input class="input" style="width:170px" id="fleet-ch-ver-${cname}" value="${esc(cfg.version || "")}" list="fleet-ver-datalist" /></td>
        <td><input class="input" style="width:72px" type="number" min="0" max="100" id="fleet-ch-pct-${cname}" value="${esc(cfg.rollout_percent ?? 100)}" />%</td>
        <td><input class="input" style="width:170px" id="fleet-ch-rb-${cname}" placeholder="回滚版本" value="${esc(cfg.rollback_to || "")}" list="fleet-ver-datalist" /></td>
        <td>
          <button type="button" class="btn btn-sm btn-primary" data-act="fleet-save-channel" data-ch="${cname}">应用</button>
          <button type="button" class="btn btn-sm ${cfg.halted ? "" : "btn-danger"}" data-act="fleet-toggle-halt" data-ch="${cname}" data-halted="${cfg.halted ? "1" : "0"}">${cfg.halted ? "恢复" : "一键暂停"}</button>
        </td>
      </tr>`;
    }).join("");

    const scopeSel = s._fleetPolScope || "global";
    const scopeIdVal = s._fleetPolId || "*";
    const curPol = policies.find(p => p.scope_type === scopeSel && p.scope_id === (scopeSel === "global" ? "*" : scopeIdVal)) || {
      excluded_session_ids: [], excluded_workspaces: [], excluded_projects: [], policy_version: 0
    };

    return `
      <datalist id="fleet-ver-datalist">${verOpts.map(v => `<option value="${esc(v)}"></option>`).join("")}</datalist>
      <section class="panel">
        <div class="panel-head">
          <h2>客户端健康状态（P0 心跳监控）</h2>
          <button type="button" class="btn btn-sm" data-act="fleet-refresh">↻ 刷新</button>
        </div>
        <div class="table-wrap">
          <table><thead><tr><th>成员 / 设备</th><th>健康状态</th><th>客户端版本</th><th>渠道 / 锁版</th><th>队列与终端状态</th><th>操作</th></tr></thead><tbody>${devRows}</tbody></table>
        </div>
      </section>
      <section class="panel">
        <div class="panel-head">
          <h2>已签名客户端发布与灰度控制</h2>
          <span class="badge ${rel.available ? "badge-ok" : "badge-warn"}">${rel.available ? ("已签名版本 " + verOpts.length + " 个") : "未配置签名发布库"}</span>
        </div>
        <div class="table-wrap">
          <table><thead><tr><th>渠道</th><th>目标版本</th><th>灰度比例</th><th>暂停回滚目标</th><th>控制</th></tr></thead><tbody>${chRows}</tbody></table>
        </div>
      </section>
      <section class="panel">
        <div class="panel-head">
          <h2>服务端排除名单（隐私强制拦截）</h2>
          <span class="muted" style="font-size:12px">当前策略版本 v${esc(curPol.policy_version || 1)} · 在采集/上传/改名三处强制过滤</span>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:10px">
          <select class="input" id="fleet-pol-scope" style="width:120px">
            <option value="global" ${scopeSel === "global" ? "selected" : ""}>全局 (global)</option>
            <option value="user" ${scopeSel === "user" ? "selected" : ""}>按成员 (user)</option>
            <option value="device" ${scopeSel === "device" ? "selected" : ""}>按设备 (device)</option>
          </select>
          <input class="input" id="fleet-pol-id" style="width:200px" placeholder="成员ID或设备ID(global填*)" value="${esc(scopeSel === "global" ? "*" : scopeIdVal)}" />
          <button type="button" class="btn btn-sm" data-act="fleet-switch-policy">载入该作用域</button>
        </div>
        <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px">
          <div><label class="muted" style="font-size:12px">排除会话 ID（每行一个，支持前缀 *）</label><textarea class="input" id="fleet-pol-sess" rows="4" style="width:100%">${esc((curPol.excluded_session_ids || []).join("\n"))}</textarea></div>
          <div><label class="muted" style="font-size:12px">排除工作目录（每行一个）</label><textarea class="input" id="fleet-pol-ws" rows="4" style="width:100%">${esc((curPol.excluded_workspaces || []).join("\n"))}</textarea></div>
          <div><label class="muted" style="font-size:12px">排除项目名（每行一个）</label><textarea class="input" id="fleet-pol-proj" rows="4" style="width:100%">${esc((curPol.excluded_projects || []).join("\n"))}</textarea></div>
        </div>
        <div style="margin-top:10px"><button type="button" class="btn btn-sm btn-primary" data-act="fleet-save-policy">保存排除名单到 PG</button></div>
      </section>`;
  };

  E.handleClientFleetAction = function (act, ds) {
    const doc = root.document;
    const s = E.state || {};
    if (!act || !act.startsWith("fleet-")) return false;
    if (act === "fleet-refresh") {
      if (E.api && E.api.loadClientFleet) E.api.loadClientFleet().then(() => E.renderAll());
      return false;
    }
    if (act === "fleet-switch-policy" && doc) {
      s._fleetPolScope = (doc.getElementById("fleet-pol-scope")?.value || "global").trim();
      s._fleetPolId = s._fleetPolScope === "global" ? "*" : (doc.getElementById("fleet-pol-id")?.value || "").trim();
      E.renderAll();
      return false;
    }
    if (act === "fleet-save-policy" && doc && E.api && E.api.postClientFleet) {
      const sc = (doc.getElementById("fleet-pol-scope")?.value || "global").trim();
      const sid = sc === "global" ? "*" : (doc.getElementById("fleet-pol-id")?.value || "").trim();
      s._fleetPolScope = sc;
      s._fleetPolId = sid;
      E.api.postClientFleet("/policy", {
        scope_type: sc,
        scope_id: sid,
        excluded_session_ids: doc.getElementById("fleet-pol-sess")?.value || "",
        excluded_workspaces: doc.getElementById("fleet-pol-ws")?.value || "",
        excluded_projects: doc.getElementById("fleet-pol-proj")?.value || ""
      }, "排除名单已下发");
      return false;
    }
    if (act === "fleet-save-device" && doc && E.api && E.api.postClientFleet) {
      const dev = ds.dev || "";
      E.api.postClientFleet("/device", {
        device_id: dev,
        channel: doc.getElementById("fleet-dev-ch-" + dev)?.value || "stable",
        pinned_version: (doc.getElementById("fleet-dev-pin-" + dev)?.value || "").trim()
      }, "设备发布渠道已更新");
      return false;
    }
    if (act === "fleet-save-channel" && doc && E.api && E.api.postClientFleet) {
      const ch = ds.ch || "stable";
      E.api.postClientFleet("/channel", {
        channel: ch,
        version: (doc.getElementById("fleet-ch-ver-" + ch)?.value || "").trim() || null,
        rollout_percent: Number(doc.getElementById("fleet-ch-pct-" + ch)?.value ?? 100),
        rollback_to: (doc.getElementById("fleet-ch-rb-" + ch)?.value || "").trim()
      }, "渠道发布配置已更新");
      return false;
    }
    if (act === "fleet-toggle-halt" && doc && E.api && E.api.postClientFleet) {
      const ch = ds.ch || "stable";
      const curHalted = ds.halted === "1";
      E.api.postClientFleet("/channel", {
        channel: ch,
        halted: !curHalted,
        rollback_to: (doc.getElementById("fleet-ch-rb-" + ch)?.value || "").trim()
      }, !curHalted ? ("已一键暂停 " + ch + " 渠道") : ("已恢复 " + ch + " 渠道"));
      return false;
    }
    return false;
  };
})(typeof window !== "undefined" ? window : globalThis);
