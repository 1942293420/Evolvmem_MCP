"""Task 2.6: L0 deterministic hard rules, task-log rejection, secret scan, and evidence verifier."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Protocol, Sequence
import uuid

from evolvmem.experience_v2.gate.propose import VALID_KINDS
from evolvmem.experience_v2.writer import CATEGORIES

REASON_CODES: dict[str, str] = {
    'common_knowledge': '常识',
    'task_log': '任务日志',
    'one_off_bug': '一次性 bug',
    'weak_evidence': '证据不足',
    'duplicate': '重复',
    'wrong': '内容错误',
    'wrong_scope': '范围不对',
    'other': '其他',
}

L0_LIMITS = {
    'problem': 180,
    'solution': 400,
    'reusable_experience': 220,
    'misbelief': 200,
}

_LINE_BREAKS_RE = re.compile(r'[\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029]')
_LEGACY_TASK_LOG_RE = re.compile(
    r'^(?:'
    r'用户(?:要求|询问|希望|让|指示|提到|请求|反馈了)|'
    r'帮用户|查看了|检查了|'
    r'已(?:完成|创建并|按要求)|'
    r'本次(?:会话|对话|任务)|'
    r'(?:按照|根据)用户(?:要求|指示)'
    r')'
)
# A narrative introduction is allowed in every field. Only clear, one-off
# reports in both outcome fields can stop a proposal before semantic review.
_OUTCOME_CLAUSES = re.compile(r'[。.!?！？；;，,：:\n]+')
_RECEIPT_FRAME = re.compile(
    r'^(?:已|本次|这次|此次|本轮|今天|今日|按(?:照)?(?:用户)?(?:要求|指示|请求)|'
    r'用户(?:要求|询问|希望|请求)|(?:查看|检查|核对|更新|同步|完成|处理)了)|'
    r'(?:已完成|已结束|完毕|成功)$'
)
# Consume only stock reporting language. Any substantive or unfamiliar text,
# even after “已完成”, leaves the decision to the downstream value check.
_RECEIPT_WORDS = re.compile(
    r'[（(](?:样本|工单|编号)\s*\d+[）)]|第?\d+次|\d+|\s+|'
    r'本次|这次|此次|本轮|今日|今天|单次|相关|上述|已经|按照|用户|要求|指示|请求|询问|希望|'
    r'任务|会话|对话|操作|场景|回执|日志|结果|配置|数据|库存|文件|报表|记录|'
    r'完成|结束|完毕|成功|执行|处理|排查|检查|查看|核对|核查|盘点|修复|更新|同步|'
    r'提交|上传|导出|输出|汇总|按|已|并|了|的'
)
_SECRET_RES = (
    re.compile(r'\b(?:sk|ghp|gho|xoxb|xoxp|AKIA)[A-Za-z0-9_-]{8,}\b'),
    re.compile(r'(?i)\bbearer\s+[A-Za-z0-9._~+/-]{8,}'),
    re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----'),
    re.compile(r'(?i)\b(?:postgres(?:ql)?|mysql|redis|amqp)://[^:\s/]+:[^@\s]+@'),
)
_PTR_RE = re.compile(r'^(archive|session|context|event):([A-Za-z0-9._:-]{1,128})\Z')
_WS_NORM_RE = re.compile(r'\s+')
_TRUNCATED_TAIL_RE = re.compile(r'(?:…|\.{3,})\s*$')
_DANGLING_TAIL_RE = re.compile(
    r'(?:(?<![参添增叠累])(?:与|和|及|或|加|的|将|把|以及|并且|配合|包括)\s*$|'
    r'\s--?[A-Za-z][A-Za-z0-9_-]*\s*$|'
    r'[\\,，、：:（(\[]\s*$)'
)
_PREMISE_ONLY_RE = re.compile(r'^适用前提[:：][^。；，,;:：]+$')
_SPECULATIVE_HEAD_RE = re.compile(r'^(?:推测|猜测|初步推测|初步判断)[:：]')
_INCOMPLETE_BODY_RE = re.compile(
    r'(?:正式优化尚未实施|优化尚未实施|尚未实施优化|未验证优化效果|本轮只做核查|仅做核查|'
    r'本轮未改代码|未改代码|现有日志还不能精确区分|正在补修并复测|尚未安装或试跑|'
    r'仅完成文档和源码评估|待进一步排查|暂未修复|本次未改动线上页面|'
    r'根因未在片段中(?:暴露|体现|明确|给出)|原因未在片段中|'
    r'真实根因(?:未知|无法确认|未暴露|未体现)|'
    r'(?:Traceback|报错|输出)被截断[，,、）)]*(?:无法确认|无法定位|看不到完整报错)|'
    r'属(?:于)?工具调用手滑)'
)
_HOLLOW_PLACEHOLDER_RE = re.compile(
    r'(?:(?:禁用|使用|修改|替换|保持|调用|去掉|新增)某\s*(?:class|控件|字段|接口|方法|组件|表|参数)|'
    r'(?:同时)?调用两个指定接口|通过指定机制完成|用指定替代写法|'
    r'若某字段存在.{0,12}以其值作为对应字段)'
)
_HARNESS_NOISE_RE = re.compile(
    r'(?:\.system_generated[/\\]steps[/\\]|'
    r'Tool\s+is\s+running\s+as\s+a\s+background\s+task|'
    r'task\s+is\s+not\s+running\s*\(status:\s*DONE\)|'
    r'InitializeDefaultDrives|'
    r'exec\s+cell\s+\d+\s+not\s+found|'
    r'StartLine\s*<=\s*EndLine|invalid\s+line\s+range|'
    r'Plan\s+mode.*(?:禁止\s*write_file|write_file.*拒绝|pre-tool\s+hook))',
    re.IGNORECASE,
)


def _has_broken_truncation(text: str, *, is_reusable: bool = False) -> bool:
    s = str(text or '').strip()
    if not s:
        return False
    if _TRUNCATED_TAIL_RE.search(s) or _DANGLING_TAIL_RE.search(s):
        return True
    for left, right in (('(', ')'), ('（', '）'), ('[', ']'), ('【', '】')):
        if s.count(left) > s.count(right):
            return True
    if is_reusable and _PREMISE_ONLY_RE.fullmatch(s):
        return True
    return False


class EvidenceVerifier(Protocol):
    def verify_all(self, evidence: list[dict[str, Any]]) -> tuple[bool, str]: ...


class SqliteHistoryEvidenceVerifier:
    """Read-only ?mode=ro verifier checking experience evidence pointers in SQLite history."""

    def __init__(self, db_path: Path | str | Sequence[Path | str]):
        raw = [db_path] if isinstance(db_path, (str, Path)) else list(db_path)
        self.db_paths: tuple[Path, ...] = tuple(Path(p) for p in raw if p and str(p).strip())
        self.db_path = self.db_paths[0] if self.db_paths else Path('')

    @staticmethod
    def _has_ref(conn: sqlite3.Connection, tables: set[str], kind: str, ref_id: str) -> tuple[bool, str]:
        if kind == 'archive':
            row = None
            if 'session_archives' in tables:
                row = conn.execute('SELECT 1 FROM session_archives WHERE id = ?', (int(ref_id),)).fetchone()
            if row is None and 'conversation_history' in tables:
                row = conn.execute('SELECT 1 FROM conversation_history WHERE archive_id = ?', (int(ref_id),)).fetchone()
            return (row is not None), f'未找到归档记录 archive:{ref_id}'
        if kind == 'session':
            if 'session_archives' not in tables:
                return False, '缺少 session_archives 表'
            row = conn.execute(
                'SELECT 1 FROM session_archives WHERE external_session_id = ? OR CAST(id AS TEXT) = ?',
                (ref_id, ref_id),
            ).fetchone()
            return (row is not None), f'未找到会话记录 session:{ref_id}'
        if kind == 'context':
            if 'context_items' not in tables:
                return False, '未找到上下文条目'
            row = conn.execute('SELECT 1 FROM context_items WHERE id = ?', (int(ref_id),)).fetchone()
            return (row is not None), f'未找到上下文 context:{ref_id}'
        if 'project_events' not in tables:
            return False, '缺少 project_events 表'
        row = conn.execute('SELECT 1 FROM project_events WHERE event_id = ?', (ref_id,)).fetchone()
        return (row is not None), f'未找到项目事件 event:{ref_id}'

    def verify_all(self, evidence: list[dict[str, Any]]) -> tuple[bool, str]:
        if not isinstance(evidence, list) or not evidence:
            return False, '缺少历史会话证据指针'
        existing = [p for p in self.db_paths if p.is_file()]
        if not existing:
            return False, '历史库文件不存在，无法核验证据'

        parsed_refs: list[tuple[str, str]] = []
        for item in evidence:
            if not isinstance(item, dict):
                return False, '证据条目格式错误'
            src = item.get('source')
            if not isinstance(src, str):
                return False, '证据缺少 source 指针'
            match = _PTR_RE.fullmatch(src.strip())
            if not match:
                return False, f'不支持的证据指针格式: {src[:32]}'
            kind, ref_id = match.group(1), match.group(2)
            if kind in ('archive', 'context') and not ref_id.isdigit():
                return False, f'{kind} 指针必须为整数ID'
            parsed_refs.append((kind, ref_id))

        conns: list[tuple[sqlite3.Connection, set[str]]] = []
        try:
            for path in existing:
                try:
                    c = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=5)
                    c.execute('PRAGMA query_only=ON')
                    tbls = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                    conns.append((c, tbls))
                except sqlite3.Error:
                    continue
            if not conns:
                return False, '只读打开历史库失败'
            for kind, ref_id in parsed_refs:
                err_msg = '证据校验失败'
                found = False
                for c, tbls in conns:
                    ok, msg = self._has_ref(c, tbls, kind, ref_id)
                    if ok:
                        found = True
                        break
                    err_msg = msg
                if not found:
                    return False, err_msg
            return True, 'ok'
        finally:
            for c, _ in conns:
                try:
                    c.close()
                except Exception:
                    pass


def _contains_secret(texts: list[str]) -> bool:
    for text in texts:
        for pat in _SECRET_RES:
            if pat.search(text):
                return True
    return False


def task_log_trigger(proposal: dict[str, Any]) -> dict[str, str] | None:
    """Explain a stored decision made by the old prefix-only rule."""
    for field in ('problem', 'reusable_experience', 'solution'):
        match = _LEGACY_TASK_LOG_RE.match(str(proposal.get(field) or '').strip())
        if match:
            return {'field': field, 'prefix': match.group()}
    return None


def outcomes_are_task_log(proposal: dict[str, Any]) -> bool:
    """Leave ambiguous clauses to the later value gate and the reviewer."""
    for field in ('solution', 'reusable_experience'):
        text = str(proposal.get(field) or '')
        clauses = [part.strip() for part in _OUTCOME_CLAUSES.split(text) if part.strip()]
        if not clauses or any(not _RECEIPT_FRAME.search(part) or _RECEIPT_WORDS.sub('', part) for part in clauses):
            return False
    return True


def evaluate_l0_fields(
    proposal: dict[str, Any],
    *,
    evidence_verifier: EvidenceVerifier | None = None,
    require_evidence: bool = True,
) -> tuple[str, str | None, str]:
    category = proposal.get('category')
    kind = proposal.get('kind')
    if category not in CATEGORIES or kind not in VALID_KINDS:
        return 'reject', 'other', '分类或类型不合法'

    problem = str(proposal.get('problem') or '').strip()
    solution = str(proposal.get('solution') or '').strip()
    reusable = str(proposal.get('reusable_experience') or '').strip()
    misbelief = str(proposal.get('misbelief') or '').strip()

    for name, val in (('problem', problem), ('solution', solution), ('reusable_experience', reusable)):
        if not val or _LINE_BREAKS_RE.search(val):
            return 'reject', 'other', f'{name} 不能为空且必须单行'
        if len(val) > L0_LIMITS[name]:
            return 'reject', 'other', f'{name} 超过 {L0_LIMITS[name]} 字限制'
    if misbelief:
        if _LINE_BREAKS_RE.search(misbelief) or len(misbelief) > L0_LIMITS['misbelief']:
            return 'reject', 'other', f"misbelief 超过 {L0_LIMITS['misbelief']} 字或含换行"

    if _contains_secret([problem, solution, reusable, misbelief]):
        return 'reject', 'wrong', '检测到疑似密钥或凭据片段，已拦截'

    if outcomes_are_task_log(proposal):
        return 'reject', 'task_log', '解决办法和可复用规则都只交代了本次任务的处理情况，没有写出下次可照做的办法。'

    norm_p = _WS_NORM_RE.sub(' ', problem).strip()
    norm_s = _WS_NORM_RE.sub(' ', solution).strip()
    norm_r = _WS_NORM_RE.sub(' ', reusable).strip()
    if len(norm_p) >= 4 and (norm_p == norm_r or norm_p == norm_s):
        return 'reject', 'weak_evidence', '可复用原则或解法仅机械复读问题标题，缺少独立结论与答案'

    if _has_broken_truncation(solution) or _has_broken_truncation(reusable, is_reusable=True):
        return 'reject', 'weak_evidence', '解法或可复用原则被截断成残句或缺少规则正文，缺少完整闭环结论'

    if (
        _SPECULATIVE_HEAD_RE.search(solution)
        or _SPECULATIVE_HEAD_RE.search(reusable)
        or any(_INCOMPLETE_BODY_RE.search(t) for t in (problem, solution, reusable))
    ):
        return 'reject', 'weak_evidence', '仅含未验证推测、工具手滑自述或半程核查记录，缺少最终根因与已验证解法'

    if any(_HOLLOW_PLACEHOLDER_RE.search(t) for t in (problem, solution, reusable)):
        return 'reject', 'weak_evidence', '含“某class/指定接口/某字段”等脱敏空壳占位词，缺少具体可执行对象'

    if any(_HARNESS_NOISE_RE.search(t) for t in (problem, solution, reusable)):
        return 'reject', 'one_off_bug', '属于 AI 客户端运行机制噪音或单次工具调用手滑，不入经验库'

    evidence = proposal.get('evidence') or []
    if require_evidence:
        if evidence_verifier is None:
            if not isinstance(evidence, list) or not evidence:
                return 'reject', 'weak_evidence', '缺少可核验的历史证据指针'
        else:
            ok, msg = evidence_verifier.verify_all(evidence)
            if not ok:
                return 'reject', 'weak_evidence', msg[:200]

    return 'pass', None, 'L0 硬规则校验通过'


def run_l0_gate(
    conn,
    proposal_uid: str,
    *,
    evidence_verifier: EvidenceVerifier | None = None,
    require_evidence: bool = True,
) -> dict[str, Any]:
    from evolvmem.experience_v2.gate import review_deduplication as groups
    mark = conn.execute("""SELECT owner_id,rule_key,evidence_source,closed_with FROM experience_review_members
        WHERE proposal_uid=%s""",(proposal_uid,)).fetchone()
    row = conn.execute(
        """
        SELECT category, kind, problem, solution, reusable_experience, misbelief, evidence_json
        FROM experience_proposals
        WHERE uid = %s
        FOR UPDATE
        """,
        (proposal_uid,),
    ).fetchone()
    if row is None:
        raise ValueError(f'proposal_not_found: {proposal_uid}')

    ev = row[6] if not isinstance(row[6], str) else json.loads(row[6])
    proposal = {
        'category': row[0], 'kind': row[1], 'problem': row[2], 'solution': row[3],
        'reusable_experience': row[4], 'misbelief': row[5], 'evidence': ev,
    }
    verdict, reason_code, detail = evaluate_l0_fields(
        proposal,
        evidence_verifier=evidence_verifier,
        require_evidence=require_evidence,
    )
    l0_meta = {
        'field_lengths': {k: len(str(v or '').strip()) for k, v in (('problem', row[2]), ('solution', row[3]), ('reusable_experience', row[4]), ('misbelief', row[5]))},
        'limits': dict(L0_LIMITS),
        'require_evidence': bool(require_evidence),
        'evidence_count': len(ev) if isinstance(ev, list) else 0,
    }
    if reason_code == 'task_log':
        l0_meta['task_log_basis'] = 'outcomes'
    decision_id = 'dec-l0-' + uuid.uuid4().hex[:20]
    with conn.transaction():
        conn.execute(
            """
            INSERT INTO proposal_decisions(
                decision_id, proposal_uid, layer, verdict, reason_code, confidence, judge_model, detail, meta_json
            ) VALUES (%s, %s, 'L0', %s, %s, %s, 'rule-l0', %s, %s::jsonb)
            """,
            (decision_id, proposal_uid, verdict, reason_code, 1.0, detail[:200], json.dumps(l0_meta, ensure_ascii=False)),
        )
        if mark and not mark[3] and verdict=='pass' and require_evidence and evidence_verifier is not None:
            previous = groups.reuse_decision(conn,mark[0],proposal_uid,mark[1:],ev)
            if previous:
                return previous
        if verdict == 'reject':
            conn.execute(
                "UPDATE experience_proposals SET state = 'rejected', updated_at = now() WHERE uid = %s",
                (proposal_uid,),
            )
    return {
        'decision_id': decision_id,
        'layer': 'L0',
        'verdict': verdict,
        'reason_code': reason_code,
        'confidence': 1.0,
        'judge_model': 'rule-l0',
        'detail': detail[:200],
    }
