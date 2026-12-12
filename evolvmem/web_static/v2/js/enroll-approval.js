/* Web Console v2: device-code enrollment approval modal & persistent Setup.exe download link */
(function (root) {
  "use strict";
  const E = root.EvolvMemV2;
  if (!E || !root.document) return;
  const doc = root.document;
  const esc = function (v) { return typeof E.esc === "function" ? E.esc(v) : String(v == null ? "" : v); };

  const ERROR_MESSAGES = {
    enroll_code_expired: "验证码已过期（超过 10 分钟），请回到安装程序重新生成。",
    enroll_code_not_found: "未找到该接入请求，请核对校验码或重启安装程序。",
    enroll_already_decided: "该请求已被处理过，不能重复审批。",
    enroll_code_invalid: "校验码格式不正确（应为 8 位字符）。",
    principal_unavailable: "当前账号尚未完成身份标识映射，请联系管理员处理。"
  };

  function errText(code, fallback) {
    return ERROR_MESSAGES[code] || fallback || code || "操作失败，请稍后重试。";
  }

  function revealDownloadButton() {
    const btn = doc.getElementById("enroll-setup-download");
    if (!btn) return;
    const ready = !!(E.session && typeof E.session.isReady === "function" && E.session.isReady());
    const live = !!(E.state && E.state.apiMode === "live");
    btn.hidden = !(ready && live);
  }

  function formatCountdown(sec) {
    const rem = Math.max(0, Math.floor(sec));
    const m = Math.floor(rem / 60);
    const s = rem % 60;
    return m + " 分 " + (s < 10 ? "0" : "") + s + " 秒";
  }

  function stripEnrollQuery() {
    try {
      const u = new URL(root.location.href);
      if (u.searchParams.has("enroll")) {
        u.searchParams.delete("enroll");
        root.history.replaceState(null, "", u.pathname + (u.search ? u.search : "") + (u.hash || ""));
      }
    } catch (_) {}
  }

  function showModal(title, html) {
    if (typeof E.openModal === "function") {
      E.openModal(title, html);
      return doc.getElementById("modal-body");
    }
    let box = doc.getElementById("enroll-fallback-modal");
    if (!box) {
      box = doc.createElement("div");
      box.id = "enroll-fallback-modal";
      box.style.cssText = "position:fixed;inset:0;background:rgba(15,23,42,.55);z-index:9999;display:flex;align-items:center;justify-content:center;padding:16px;";
      doc.body.appendChild(box);
    }
    box.innerHTML = '<div style="background:#fff;color:#0f172a;max-width:520px;width:100%;border-radius:12px;padding:20px;box-shadow:0 20px 50px rgba(0,0,0,.25);"><h3 style="margin-top:0">' + esc(title) + '</h3><div id="enroll-fallback-body">' + html + '</div></div>';
    return doc.getElementById("enroll-fallback-body");
  }

  async function runEnrollFlow(code) {
    const deadline = Date.now() + 60000;
    while (Date.now() < deadline) {
      const ready = !!(E.session && typeof E.session.isReady === "function" && E.session.isReady());
      const csrf = E.state && E.state.csrfToken;
      if (ready && csrf) break;
      await new Promise(function (r) { setTimeout(r, 300); });
    }
    if (!(E.session && E.session.isReady && E.session.isReady() && E.state && E.state.csrfToken)) {
      return;
    }

    let timerId = null;
    try {
      const resp = await fetch("/api/console-v2/enroll?code=" + encodeURIComponent(code), {
        credentials: "same-origin",
        cache: "no-store"
      });
      const data = await resp.json().catch(function () { return {}; });
      if (!resp.ok || !data.ok) {
        showModal("设备接入校验失败", '<p style="color:#b91c1c;font-weight:600">' + esc(errText(data.error)) + '</p><div style="margin-top:14px;text-align:right"><button type="button" class="btn btn-sm" data-act="close-modal">关闭</button></div>');
        return;
      }

      const req = data.request || {};
      const peerIp = String(req.peer_ip || "");
      const approverIp = String(data.approver_ip || "");
      const ipDiff = !!(peerIp && approverIp && peerIp !== approverIp);

      const bodyHtml = [
        '<div style="display:flex;flex-direction:column;gap:12px;">',
        '  <div style="text-align:center;padding:12px;border-radius:10px;background:#f1f5f9;border:1px solid #cbd5e1;">',
        '    <div style="font-size:12px;color:#475569;margin-bottom:4px;">请核对安装窗口显示的 8 位校验码</div>',
        '    <div style="font-size:26px;font-weight:700;letter-spacing:3px;font-family:monospace;color:#0f172a;">' + esc(req.user_code || code) + '</div>',
        '  </div>',
        '  <dl style="display:grid;grid-template-columns:110px 1fr;gap:6px 12px;margin:0;font-size:13px;">',
        '    <dt style="color:#64748b;">设备名称</dt><dd style="margin:0;font-weight:600;">' + esc(req.device_label || req.device_id || "未知设备") + '</dd>',
        '    <dt style="color:#64748b;">设备标识</dt><dd style="margin:0;font-family:monospace;font-size:12px;">' + esc(req.device_id || "") + '</dd>',
        '    <dt style="color:#64748b;">系统平台</dt><dd style="margin:0;">' + esc(req.platform || "unknown") + '</dd>',
        '    <dt style="color:#64748b;">安装器版本</dt><dd style="margin:0;">' + esc(req.client_version || "unknown") + '</dd>',
        '    <dt style="color:#64748b;">安装程序 IP</dt><dd style="margin:0;font-family:monospace;">' + esc(peerIp || "未知") + '</dd>',
        '    <dt style="color:#64748b;">当前浏览器 IP</dt><dd style="margin:0;font-family:monospace;">' + esc(approverIp || "未知") + '</dd>',
        '    <dt style="color:#64748b;">剩余有效期</dt><dd id="enroll-countdown" style="margin:0;font-weight:600;"></dd>',
        '  </dl>',
        ipDiff ? '  <div style="padding:10px 12px;border-radius:8px;background:#fef2f2;border:1px solid #fecaca;color:#b91c1c;font-size:13px;font-weight:600;">⚠️ IP 不一致，请确认是你本人的电脑</div>' : '',
        '  <div style="padding:10px 12px;border-radius:8px;background:#fffbeb;border:1px solid #fde68a;color:#92400e;font-size:12px;">⚠️ 只有当这是你本人刚刚在自己电脑上运行的安装程序时才点允许；不要批准别人发来的链接。</div>',
        '  <div id="enroll-action-status" style="font-size:13px;"></div>',
        '  <div style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px;">',
        '    <button type="button" class="btn btn-sm" id="enroll-deny-btn">拒绝</button>',
        '    <button type="button" class="btn btn-sm btn-primary" id="enroll-approve-btn">允许这台电脑接入</button>',
        '  </div>',
        '</div>'
      ].join("\n");

      const container = showModal("授权电脑接入 EvolvMem", bodyHtml);
      if (!container) return;

      const expAt = Number(req.expires_at || 0);
      function tickCountdown() {
        const el = doc.getElementById("enroll-countdown");
        if (!el) {
          if (timerId) { clearInterval(timerId); timerId = null; }
          return;
        }
        const rem = expAt - Date.now() / 1000;
        el.textContent = rem > 0 ? formatCountdown(rem) : "已过期";
      }
      tickCountdown();
      timerId = setInterval(tickCountdown, 1000);

      async function sendDecision(decision) {
        const approveBtn = doc.getElementById("enroll-approve-btn");
        const denyBtn = doc.getElementById("enroll-deny-btn");
        const statusEl = doc.getElementById("enroll-action-status");
        if (approveBtn) approveBtn.disabled = true;
        if (denyBtn) denyBtn.disabled = true;
        if (statusEl) { statusEl.style.color = "#475569"; statusEl.textContent = "正在提交授权决定…"; }
        try {
          const r = await fetch("/api/console-v2/enroll/decide", {
            method: "POST",
            credentials: "same-origin",
            cache: "no-store",
            headers: {
              "Content-Type": "application/json",
              "X-CSRF-Token": E.state.csrfToken
            },
            body: JSON.stringify({ code: req.user_code || code, decision: decision })
          });
          const d = await r.json().catch(function () { return {}; });
          if (!r.ok || !d.ok) {
            if (statusEl) { statusEl.style.color = "#b91c1c"; statusEl.textContent = errText(d.error); }
            if (approveBtn) approveBtn.disabled = false;
            if (denyBtn) denyBtn.disabled = false;
            return;
          }
          if (timerId) { clearInterval(timerId); timerId = null; }
          stripEnrollQuery();
          if (statusEl) {
            if (decision === "approve") {
              statusEl.style.color = "#15803d";
              statusEl.style.fontWeight = "600";
              statusEl.textContent = "✅ 已允许，请回到安装窗口，几秒后自动完成。";
            } else {
              statusEl.style.color = "#b91c1c";
              statusEl.style.fontWeight = "600";
              statusEl.textContent = "已拒绝本次接入请求。";
            }
          }
        } catch (_) {
          if (statusEl) { statusEl.style.color = "#b91c1c"; statusEl.textContent = "网络错误，请稍后重试。"; }
          if (approveBtn) approveBtn.disabled = false;
          if (denyBtn) denyBtn.disabled = false;
        }
      }

      const approveBtn = doc.getElementById("enroll-approve-btn");
      const denyBtn = doc.getElementById("enroll-deny-btn");
      if (approveBtn) approveBtn.addEventListener("click", function () { sendDecision("approve"); });
      if (denyBtn) denyBtn.addEventListener("click", function () { sendDecision("deny"); });
    } catch (_) {
      if (timerId) clearInterval(timerId);
    }
  }

  function init() {
    revealDownloadButton();
    setInterval(revealDownloadButton, 1000);
    const code = new URLSearchParams(root.location.search).get("enroll");
    if (code && code.trim()) {
      runEnrollFlow(code.trim());
    }
  }

  if (doc.readyState === "loading") {
    doc.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})(typeof window === "undefined" ? {} : window);
