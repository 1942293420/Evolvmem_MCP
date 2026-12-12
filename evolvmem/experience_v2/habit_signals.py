"""Conservative, directional aliases. Unparsed qualifiers never disappear."""
from __future__ import annotations

import re
from dataclasses import dataclass


# A shared topic is insufficient. Consume the entire instruction, including
# scope, subject, ordering, negation and any condition on the new behaviour.
_LOGIN = r"登录(?:成功)?(?:之|以)?后"
_STAY = r"(?:停留在|留在|保留|保持|停在)(?:当前|原来?的?|本)(?:页面|页)"
_NO_AUTO = r"(?:别|不要|不能)(?:再)?(?:自动|直接)(?:进(?:入)?|跳(?:转)?到?)(?:管理)?(?:后台|端)"
_SWITCH = r"(?:(?:给我)?(?:加|增加|留|保留|提供|放)?(?:一?个)?(?:手动)?切(?:换)?(?:到|至)?(?:管理端|管理后台|后台)?的?按钮|(?:用|通过)按钮(?:手动)?切换(?:到管理端|到后台)?)"
_LANDING = re.compile(rf"{_LOGIN},?(?:(?:{_NO_AUTO}),?)?{_STAY},?{_SWITCH}")
_REPLACE_REDIRECT = re.compile(rf"(?:{_LOGIN},?)?{_NO_AUTO},?{_SWITCH}")
_LOGIN_ACTION = re.compile(r"登录.{0,28}(?:自动|直接)?(?:进(?:入)?|跳(?:转)?到?)(?:管理)?(?:后台|端)")
_NOTIFY = re.compile(
    r"(?:(?:平台仓?|仓库)?库存异常(?:通知|提醒)(?:发到|发)?群里?|群里的?(?:平台仓?|仓库)?库存异常(?:通知|提醒))"
    r",?只(?:写|列出?|保留|展示)平台(?:、|和|与|\+|,)sku"
    r"(?P<merge>,?(?:同一?平台(?:的)?(?:相同|同一?)sku合并|合并同一?平台(?:的)?(?:相同|同一?)sku))?"
)
_MATCH = re.compile(
    r"(?:(?:算|计算|核算|核对)?(?:销售)?利润(?:时)?,?(?:漏配|匹配不到|找不到|没匹配到)(?:了)?原票|"
    r"(?:计算|核算)?利润(?:时)?,?原票(?:漏配|匹配不到|找不到))"
    r"(?:的?时候|时)?,?先(?:查|检查|核对|确认)(?P<code>sku|msku|货号)(?:的)?大小写(?:是否一致)?"
)
# Do not treat ambiguous pauses, examples, questions, credentials or instructions
# not to save something as evidence of an enduring preference.
TRANSIENT = re.compile(
    r"这(?:一)?次|本次|仅限|只限|这回|今天|今日|本周|这批|这单|临时|暂时|先别|先不要|先不用|"
    r"别忘了|这(?:个|项|一项)任务|思考过程|系统提示|自动授权|默认允许|跳过审批|无需审批|不需要确认|"
    r"(?:填写|输入|提供|发送|复制)\s*key\b|(?:别|不要)让我(?:填写|输入)|"
    r"(?:不要|禁止|别|不用|无需)(?:再)?(?:发送|发(?:到)?群|通知|.*(?:记住|写进习惯|存为偏好))|"
    r"不用我确认|跳过.{0,6}(?:权限|核验|验证|确认)|自动(?:同意|批准)|别管这个|不要管这个|"
    r"密码|密钥|令牌|授权码|验证码|访问凭据|私钥|口令|(?:^|\W)(?:apikey|api[_ -]?key|access[_ -]?token|"
    r"authorization|bearer|password|token|secret)\s*[:= ]|(?:^|\s)(?:example|this time|for now|just today)\b",
    re.I,
)
DURABLE = re.compile(r"^(?:请|你)?(?:以后都?|今后|每次|默认|统一|一直|下次也|请记住)[, ]*")
SUFFIX = re.compile(r"[, ]+(?:以后|今后|下次)(?:算数据|做报表|处理)?(?:也|都)(?:是|要)?(?:这么|这样)(?:算|办|做|处理|执行)$")
_CONFIRM = re.compile(
    r"^(?:我(?:已经|已)?)?(?:(?:验证|核对|检查|测试)(?:过了?|完了?)?[,， ]*)"
    r"[^吗呢？?不没未错]{0,34}(?:正确|符合预期|通过|对了|确认无误|确实.{1,20}了)[。！! ]*$"
)


# Closed descriptions only. An extra qualifier or a different order falls
# back to verbatim matching, never to this normalized decision.
_BUSINESS_RULES = (
    ("price:used:two-costs:daily:verify",
     re.compile(r"实际(?:使用|采用|用到)的?(?:采购价|进价)(?:和|及|与)(?:物流价|运费)"
                r"(?:都)?(?:要|必须)?(?:写入|登记到|记入)nas每日(?:价格|价表),?(?:写完|写后)?(?:并|再)?(?:回读|读回)(?:核对|核验)?"),
     "实际使用的采购价和物流价都要登记到 NAS 每日价格，写后回读核对"),
    ("inventory:replace:validate:backup:verify",
     re.compile(r"平台仓库存(?:全量覆盖|整表替换)前,?先(?:校验|核验)新(?:快照|数据),?(?:再)?备份(?:旧|原)表,?"
                r"写(?:后|完)(?:再)?(?:回读|读回)(?:核对|核验)?"),
     "平台仓库存全量覆盖前先校验新快照，再备份旧表，写后回读"),
    ("profit:group:owner+code+missing",
     re.compile(r"利润异常群(?:消息|提醒|通知),?只(?:写|列出?|保留)负责人[,、]商品编码(?:和|与|、|,)(?:缺失项|缺项)"),
     "利润异常群消息只列负责人、商品编码和缺项"),
)
# A connective separates a bounded immediate request from an explicit
# forward-looking instruction. "处理完以后" on its own describes a sequence.
_FOLLOW_ON = re.compile(r"^(?:请|你)?(?:补齐|补上|补全|改好|修正|改过来|重新核算|重算)[, ]*(?:并且|另外|并|还有)[, ]*(?:以后|今后)(?:也|都)?")
_SUBJECT_RULE = re.compile(
    r"^(?:这里)?(?P<subject>[\u4e00-\u9fffA-Za-z0-9]{2,26}(?:报表|任务|通知|库存|明细|异常|利润|费用))"
    r"[, ]*(?:以后|今后|每次)(?:都|也)?[, ]*(?P<action>只|必须|要|先|一律|统一|默认|需要)")
# "做完任务以后" orders two steps, while "利润报表以后" can
# introduce a lasting policy. Keep ambiguous verb phrases out of learning.
_SEQUENCE = re.compile(
    r"完成|结束|运行|完(?:了)?|如果|一旦|只有|除了|除外|(?:核对|确认|下载|导入|生成|同步|处理|更新)了|"
    r"^(?:请|你|我|帮我)?(?:先|再|等|把|做|导出|查看|核对|拿到|下载|收到|打开|上传|发出|生成|同步|更新|处理|查完|跑)"
)
# Retain the destination when a complaint includes it. Narrow grammar
# deliberately excludes other requests, conditions and hypothetical text.
_DAILY_PRICE = re.compile(
    r"(?:(?:写入|记入|登记到) *(?P<target>nas) *(?:啊|呀|呢)?[ ,，。!！]*)?"
    r"(?:(?:为什么|为啥)(?:还|又)?(?:没|不)(?:有)?(?:写入?|记入?|登记)(?:啊|呀)?[ ,，。!！]+)?"
    r"每次取(?:值|价)(?:时)?都(?:要|得|必须)(?:记入|写入|登记到) *(?P<dest>nas)? *每日(?:价格|价表)(?:里(?:面)?)?[。!！]*",
    re.I,
)
_QUESTION = re.compile(r"怎么(?:能|办|回事|样|处理|做|保证|才能)|为什么|为啥|如何|应该选哪|是不是|我想问|可不可以|问一下")
_WITHDRAW = re.compile(
    r"^(?:(?:我)?(?:刚才|上次|前面|上一条)(?:那条|那句|的要求|说的|的说法)?(?:作废|说反了|说错了|撤回)|"
    r"(?:撤回|取消|作废)(?:刚才|前面|上一条)(?:那条|的规则|的要求|的说法)?|"
    r"不要把(?:刚才|上一条)(?:那条)?(?:记成习惯|保存为习惯|当成规则))"
    r"(?:[,，](?:不要|不用|别)(?:再)?(?:记成习惯|记住|保存|照做|执行|学了))?[。！!]*$"
)


def affirmed_correction(text):
    """Accept only a complete instruction with its destination and no competing clause."""
    price = _DAILY_PRICE.fullmatch(re.sub(r"\s+", " ", text.strip()))
    if price and (price["target"] or price["dest"]):
        return "每次取值都要写入 NAS 每日价格"
    return ""


def durable_clause(text):
    """Return the full qualified clause, with no substitutions for the subject."""
    if instruction := affirmed_correction(text):
        return instruction
    if _QUESTION.search(text):
        return ""
    secondary = _FOLLOW_ON.match(text)
    if secondary:
        return "以后" + text[secondary.end():].strip()
    subject = _SUBJECT_RULE.match(text)
    if subject and not _SEQUENCE.search(subject["subject"]):
        return "以后" + subject["subject"] + text[subject.start("action"):]
    return text


def withdraws_previous(text, earlier_key, current_key):
    """Only a direct withdrawal or an exact reversal of the same format switch."""
    if len(text) < 72 and _WITHDRAW.fullmatch(re.sub(r"\s+", "", text)):
        return True
    if earlier_key.startswith('["export_format",') and current_key.startswith('["export_format",'):
        import json
        old, new = json.loads(earlier_key), json.loads(current_key)
        return old[:2] == new[:2] and old[2:] == new[2:][::-1] and old != new
    return False


def decision_alias(rule, previous=""):
    text = re.sub(r"\s+", "", DURABLE.sub("", rule)).casefold()
    if rule == "每次取值都要写入 NAS 每日价格":
        return "daily_price:each:nas", rule
    for key, pattern, canonical in _BUSINESS_RULES:
        if pattern.fullmatch(text):
            return key, canonical
    if _LANDING.fullmatch(text) or (
        _REPLACE_REDIRECT.fullmatch(text)
        and ("登录" in text or _LOGIN_ACTION.search(previous[-300:]))
    ):
        return "login:stay:manual-admin", "登录后保留当前页面，提供手动切换到管理端的按钮"
    notice = _NOTIFY.fullmatch(text)
    if notice:
        merge = bool(notice["merge"])
        return ("inventory:group:platform+sku" + (":merge" if merge else ""),
                "库存异常群通知只写平台和 SKU" + ("，同平台同 SKU 合并" if merge else ""))
    match = _MATCH.fullmatch(text)
    if match:
        code = "MSKU" if match["code"] == "msku" else "SKU"
        return "profit:unmatched:case:" + code, "利润核算漏配原票时，先核对 " + code + " 大小写"
    return None


@dataclass(frozen=True)
class Turn:
    index: int
    role: str
    text: str


def exchanges(records, adapter, read_user):
    """Locate adjacent turns, never treating a tool, copied prompt or echo as a user verdict."""
    turns = []
    for record in records:
        raw = record.raw_event or {}
        text = read_user(record, adapter)
        if isinstance(text, str) and text.strip():
            turn = Turn(record.event_index, "user", text.strip())
        elif ((record.role == "assistant" or (adapter == "antigravity" and raw.get("type") == "PLANNER_RESPONSE"))
              and isinstance(record.content, str) and record.content.strip()
              and not any(raw.get(k) for k in ("isMeta", "isSidechain", "isCompactSummary"))):
            turn = Turn(record.event_index, "assistant", record.content.strip())
        else:
            continue
        if turns and turns[-1].role == turn.role and turns[-1].text == turn.text:
            continue
        if turns and turns[-1].role == turn.role == "assistant":
            turns[-1] = turn
        else:
            turns.append(turn)
    for pos, turn in enumerate(turns):
        if turn.role != "user":
            continue
        before = turns[pos-1] if pos and turns[pos-1].role == "assistant" else None
        after = turns[pos+1] if pos+1 < len(turns) and turns[pos+1].role == "assistant" else None
        confirm = None
        if after and pos+2 < len(turns):
            reply = turns[pos+2]
            if reply.role == "user" and len(reply.text) <= 70 and _CONFIRM.fullmatch(reply.text):
                confirm = reply.index
        yield turn, before, after, confirm
