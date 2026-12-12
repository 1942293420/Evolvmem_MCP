"""Decision filters for automatic delivery only. Search and pagination stay exhaustive."""
from __future__ import annotations

import re
from dataclasses import dataclass

from .habit_signals import affirmed_correction

# A shared read grant does not make someone else's personal habit a
# default. An absent project matches only a genuinely global habit.
HABIT_SCOPE_SQL = """n.owner_id = %s AND jsonb_typeof(n.scope)='object'
    AND lower(btrim(coalesce(n.scope->>'project',''))) IN ('', lower(btrim(%s)))
    AND lower(btrim(coalesce(n.scope->>'repo',''))) IN ('', lower(btrim(%s)))"""


# Each group of synonyms describes ONE concept. Both the request and the
# experience problem must express EVERY concept in a row. These are constant
# POSIX-compatible expressions passed as parameters, never query fragments.
_CONCEPTS = (
    ("match_cost_source", (
        "利润|成本核算|毛利", "原票|原始单据|采购票", "sku|货号|商品编码|商品代码|产品编号",
    )),
    ("select_cost_source", (
        "多张|多票|几票|好几张|哪一票|哪张|多笔|多批",
        "采购|进货", "头程|运费|物流费", "选价|取价|核算|选择|用哪|选哪|选取|利润",
    )),
    ("replace_inventory_snapshot", (
        "库存|盘点", "平台仓|仓库|仓储", "旧|上次|历史|原有|上批|上一批", "同步|更新|上传|导入|覆盖|替换|刷新",
    )),
)
# For procedures an action can be expressed only in the maintained rule.
# Do not match incidental names, paths or operations in the raw solution.
_RULE_CONCEPTS = (
    ("record_price", (
        "取价|取值|实际采用|实际价格|采购价|物流价|单价", "每日价格|日价格表|每日价表|日价表",
        "登记|记入|录入|补录|写入|补到|补进|更新|同步|落表|保存|记录到",
    )),
    ("package_exceptions", (
        "利润|日发货|毛利", "异常|差异|缺项",
        "汇总|整理|工作簿|工作表|单页|excel|xlsx|报表|合并|导出|底稿",
    )),
    ("verify_mapping", (
        "sku|货号|商品编码|产品编码", "映射|对应关系|对照表",
        "缺失|查无|查不到|没查到|找不到|没找到|未同步|漏配|缺项|补充|补齐|新增记录",
    )),
)
# A short request describes the action, while a maintained note often
# describes the failure that action is supposed to prevent. Require distinct
# evidence on BOTH sides. Never append an earlier prompt to the current one.
_WAREHOUSE = r"平台仓|仓库|仓储|海外仓|平台库存|仓里(?:的)?货"
_QUANTITY = r"库存|可售数|可售量|在库量|现货数|盘点|仓里(?:的)?货"
_CODE = r"sku|编码|货号|商品码|产品编号|商品编号|商品号"
_COST = r"采购|进价|进货|物流|运费|运价|头程|核价|取价|取值|成本"
_SHIP = r"日发货|发货|利润|毛利|核算"
_MISSING = r"异常|缺项|缺失|没填|没找到|找不到|没有|少了|差异|漏填|缺少|缺物流|缺头程|缺运费|缺采购|待补|没算|未填|没数|缺.{0,4}钱|没录|空着|(?:缺|漏)(?:了|点|几笔)?费"
_GROUP = r"群|@|通知|提醒|找谁|找哪|发给谁|谁来补|让谁|哪位|负责人"
_PRICE_BOOK = r"每[天日]的?(价格|价表|采购价|物流价)|日价(格)?表|价格台账|价格历史|每日取价"
_BOOK_ENTRY = r"记(?=每[日天]|日价)|补(录|写|进|齐|入|到)|写(回|入|到|进|nas)|登记|记(入|上|到|一[次遍])|留记录|插入|录入|存(到|入|进|档)|保存|留存|记录|落表|维护|补登|入账"
# Require both a price destination and a valuation. Short verbs such as
# "填" or "补一笔" on their own say nothing about which book to update.
_PRICE_INPUT = r"采购|进价|进货价|物流|运费|运价|头程|取价|取值|成本|单价"
_PRICE_USE = (r"当日|今日|今天|每天|(?:本|这|每)次|实际|采用|取价|取值|(?:照|如)旧|"
              r"沿用|复用|继续用|仍用|用的|用过|又用|一样|相同|没(?:有)?(?:动|变|改|调|涨)|不变")
_PRICE_ENTRY = (_BOOK_ENTRY + r"|填(?!色)|补(?:上|一[下笔条行遍次])|录(?:进|到|上)|"
                r"(?:记|加|留|添|登)(?:上|一[下笔条行遍次份])|再登|接着登|写(?:一[次笔条行遍]|进)")
_THREADS = r"对话|聊天|会话"
_HISTORY = r"旧|历史|过去|积压|存量|已有|以往|以前|老(?:对话|聊天|会话)"
_INCREMENT = r"增量|新[的旧增]|新(?:消息|对话|聊天|会话)|每天.{0,5}新"
_LEARN = r"提炼|学(?!校|生|费|期|院|术|分)|提(?:取|出来)|总结|挖掘"
_PROCESS_COST = (r"token|模型费|成本|省钱|开销|消耗|用量|费用|花费|支出|开支|预算|"
                 r"花.{0,4}钱|便宜|太贵|很贵|烧钱|模型账单")
_LEARNING_RULE = (_THREADS, r"提炼|学习|总结|提取|挖掘", r"成本|token|消耗|开销|费用|用量|省钱",
                  r"旧|历史|积压|存量|过去", r"新增|新旧|增量|新消息|新对话")
_ATTACHMENT = r"附件|群文件|工作表|明细页|底稿|整本|几页|哪些页|哪一页"
_GROUP_FILE = (r"群", _SHIP, _MISSING, _ATTACHMENT)
# These procedures are specific to a named product or marketplace. Do not
# introduce them by action alone when the request has no single domain.
DOMAIN_CONCEPTS = frozenset({"store_financial_attribution", "client_update_check"})
_CLIENT_VALIDATION = (r"客户端|桌面端", r"升级|更新|新版本", r"心跳|上报|生效|进程|同步正常")
_SHOP = r"店铺|门店|新店|分店|网店|小店|开店|店名"
_SHOP_NAME = r"取名|命名|起名|起个.{0,4}名|店名|名称|名字|改名"
_LABEL_STYLE = r"英文|英语|中文|汉字|字符|字数|字母|大小写|几位|长度|取名|命名|起名|起个.{0,4}名|改名"
_ACCOUNTING = r"利润|毛利|核算|成本|进价|运费|采购价|计费|财务|分摊|对账|账单|日发货|结算|归属"
_ACTIONS = (
    ("store_financial_attribution",
     (_SHOP, r"对不上|找不到|没(有)?(匹配|配)(上|到)?|不(匹配|一致|符)|缺失|空了|为空|错了|异常|匹配失败|未匹配",
      r"成本|进价|采购价|费用", r"利润|毛利|核算|能(否|不能|不)?算|继续算|要不要算"),
     (r"店铺|门店|店名", r"归属|所属|对应关系", r"异常|缺失|不符|错误|不一致|未匹配|对不上", r"利润|毛利|核算")),
    ("client_update_check",
     (r"客户端|桌面端|这台(电脑|机器)|本机", r"升级|更新|换(了)?版本|新版",
      r"验收|生效|心跳|上报|有没有在跑|在跑(了)?(吗|没)|后台.{0,8}(在跑|跑起来|运行)|进程|工作正常|运行正常|同步正常|用(的|上|到)?.{0,4}新版"),
     _CLIENT_VALIDATION),
    ("group_attachment",
     _GROUP_FILE,
     (r"群", r"异常|缺失|待补", r"利润|日发货|核算", r"整本|附件|工作表|明细页|底稿|群文件")),
    ("login_destination",
     (r"登录后|登录成功|完成登录|登进去|登上去|登进来|登录完", r"管理端|管理页|后台", r"跳|带去|转到|留在|保留|当前|原页|切换|切到|进入"),
     (r"登录后|登录成功", r"跳|进入|切换|留在|转到", r"管理端|后台|原页|当前页")),
    ("return_freight",
     (r"(^|[^a-z0-9_])tui([^a-z0-9_]|$)", r"头程|货代|运费|物流费", r"退货|退件|客退|异常|为零|算钱"),
     (r"(^|[^a-z0-9_])tui([^a-z0-9_]|$)", r"运费|头程|货代|物流", r"开头|前缀|客退|退货|异常")),
    ("shared_cost_docs",
     (r"取价|成本|采购价", r"全局|通用|各平台|每个平台", r"文档|约定|规则|手册|口径|指南|章[节程]"),
     (r"取价|成本核算", r"全局|通用", r"文档|手册|说明|入口|规则分散")),
    ("order_store",
     (r"订单|单子|笔单|出(的)?单|哪个店的单", r"哪(一)?家店|哪个店|店铺|门店",
      r"归属|所属|属于|是(?:哪家|哪个|哪一家)店|哪(家|个)店.{0,4}(出|下|的)"),
     (r"门店|店铺|多店", r"接口|api|多[个家]?(店|门店)|接入", r"归属|所属|指向|错店|串店|跨店")),
    ("authorized_store_coverage",
     (r"日发货|利润|毛利", r"授权|接入|开通|(?:刚|又|新)(?:接|连)(?:上|入)?(?:了)?.{0,4}店",
      r"新店|新增|新授权|又.{0,5}家|多了.{0,4}家|漏|别落|遗漏|(?:刚|又|新).{0,6}店"),
     (r"日发货|利润|毛利", r"授权|接入", r"店铺|新店", r"新增|新授权|漏|覆盖")),
    ("batch_learning_cost", (_HISTORY, _INCREMENT, _THREADS, _PROCESS_COST, _LEARN), _LEARNING_RULE),
    ("select_cost_source",
     (r"进价|采购价|采购|进货", r"运费|物流费|头程", r"多批|多票|几批|几票|不止一批",
      r"(选|取|用)哪(一)?[批票]|取价|选价",r"核算|利润|成本|毛利"),
     (r"采购|进价|进货", r"运费|物流费|头程", r"多票|原票|多张|多批", r"选价|选取|取价|用哪")),
    ("record_price",
     (_PRICE_BOOK, r"(沿用|沿袭|复用|照搬|接着用|仍用|还是用).{0,9}(价|成本|运费)", _BOOK_ENTRY),
     (_PRICE_BOOK, r"实际|取价|取值|采购价|物流价|单价", _BOOK_ENTRY)),
    ("record_price",
     (_PRICE_BOOK, _PRICE_INPUT, _PRICE_USE, _PRICE_ENTRY),
     (_PRICE_BOOK, r"实际|取价|取值|采购价|物流价|单价", _BOOK_ENTRY)),
    ("record_price",
     (r"nas|价格表|每日价",_COST,_BOOK_ENTRY,r"日发货|每天|当日|当天|业务日|每日|昨天|今天|核验"),
     (_PRICE_BOOK, r"取价|取值|实际|采购价", r"登记|记录|写入|保存|记入|回读")),

    ("replace_inventory_snapshot",
     (_WAREHOUSE, _QUANTITY, r"(全量|整表|整张表|全部|整批|整份).{0,8}(替换|覆盖|换|重建|刷新|更新|重做)|清空.{0,8}(再|重)|覆盖.{0,8}(旧|上次)"),
     (_WAREHOUSE, _QUANTITY, r"历史记录|旧(记录|批次|数据|表)|备份|全量删除|全量覆盖|清空")),
    ("inventory_codes",
     (_WAREHOUSE, _QUANTITY, _CODE, r"小写|大写|大小写|字母区分|字母混|字母.{0,6}大.{0,5}小"),
     (_QUANTITY, _CODE, r"小写|大写|大小写")),
    ("record_price",
     (_PRICE_BOOK, _COST, _BOOK_ENTRY),
     (_PRICE_BOOK, r"实际|取价|取值|采购价|物流价|单价", _BOOK_ENTRY)),
    ("record_price",
     (r"采购|进价", r"物流|运费|运价|头程", r"取价|取值|实际采用|用到的", _BOOK_ENTRY, r"每日|每天|日表|当天|按天"),
     (_PRICE_BOOK, r"实际|取价|取值|采购价|物流价|单价", _BOOK_ENTRY)),
    ("verify_mapping",
     (r"msku|商品编码|货号", r"补充|补全|补齐|补上|新加|新增|配上|配齐", r"排查|查查|查下|检查|确认|看下|核实|了[吗嘛没]|是否|有没有"),
     (_CODE, r"映射|对应关系|对照表", r"缺失|查无|找不到|未同步|新增记录|漏配")),
    ("package_exceptions",
     (r"取价|核价|成本|利润|毛利|日发货|msku", _MISSING, r"excel|xlsx|sheet|工作簿|工作表|导出|底稿|报表|异常表"),
     (_SHIP, r"异常|差异|缺项", r"汇总|工作簿|单页|excel|xlsx|合并|报表")),
    ("profit_alert",
     (_SHIP, _MISSING, _GROUP, r"群|消息|提醒|告知|通知"),
     (r"利润|日发货|毛利", r"差异|异常|缺", r"群", r"负责人|缺项|缺失|待补")),
    ("cost_owner",
     (r"物流|头程|运费|采购|进价", _MISSING, r"群|通知|提醒|@|找谁|找哪|让谁|负责人|谁来补|哪位"),
     (r"物流|头程|运费|采购", r"异常|缺失|漏|待补", r"负责人|分流|找谁|经办人|责任人|对接人|(提醒|通知|交给)(谁|哪)")),
    ("select_cost_source",
     (r"利润|毛利|成本核算", r"原票|原始单据|采购票", r"取价|选价|核价|挑票|选票|选哪|用哪"),
     (r"采购|进货", r"头程|运费|物流费", r"原票|多票|多张", r"取价|选价|选取|选哪|用哪")),
)


def _concepts(text):
    seen = set()
    if all(_has(p, text) for p in _GROUP_FILE):
        # A recipient-facing attachment may require stripping most sheets.
        # Never promote the internal workbook recipe on a file-only request.
        if not _has(r"还要做|另外做|同时(?:做|生成)|内部汇总", text):
            seen.add("package_exceptions")
        if not _has(r"通知|提醒|谁|负责人|@|群消息|怎么写", text):
            seen.add("profit_alert")
    for name, query_terms, note_terms in _ACTIONS:
        if name in seen or not all(_has(p, text) for p in query_terms):
            continue
        if name == "verify_mapping" and _has(r"补(库存|货|价格|费用|发票|物流)|补充(运费|成本|采购价)", text):
            continue
        if name in {"profit_alert", "cost_owner"} and _has(r"库存异常|平台仓库存|设备异常|系统告警", text):
            continue
        seen.add(name)
        yield name, note_terms, True
    for concepts, include_rule in ((_CONCEPTS, False), (_RULE_CONCEPTS, True)):
        for name, groups in concepts:
            if name not in seen and all(_has(p, text) for p in groups):
                seen.add(name)
                yield name, groups, include_rule


CONCEPT_SCORE = .76
_DEFER = r"(?:别|不要|不用|不许|不必|不准|不可|不能|不|禁止|暂停|无需|停止|取消|暂缓|避免)(?:再|做|去|实际|准备|要|用|会|直接|往|在|向|把|跟|对)*"
_BROADCAST = r"(?:发群|发到群|群发|发消息|发通知|发附件|传文件|发文件|发送|通知|提醒|群(?:聊|里|内|消息|附件|文件|提醒|通知)|@所有)"
_DRAFT = r"(?:草稿|起草|拟一|拟个|只写|怎么写|写法|文案|通知格式|提醒格式|群消息格式|消息模板|只预览|模拟发送)"
_WRITES = r"(?:写(?:回|入)|上传|更新|删(?:除|掉)|同步|发布|覆盖|替换|清空|修改|改动)"
_REPORT = r"(?:做表|制表|工作簿|工作表|汇总表|异常表)|(?:导出|输出|生成|制作).{0,12}(?:表格|excel|xlsx|csv|报表|清单|附件|文件|汇总表|异常表|工作簿|工作表)"
_MONEY = r"(?:费用|价格|采购|物流费|进价|成本|头程|利润|取价|结算|原票|对账|选价|运费|毛利|仓储费|账单)"
_STATUS = r"(?:订单量|订单数|销量|卖了多少|多少件|剩多少|到货时间|预计日期|哪天到|什么时候到|何时到|物流状态|在途数量|物流轨迹|签收|收到了?(吗|没)|退[件货].{0,5}(到了没|到没到)|包裹.{0,8}到哪|运单.{0,8}到哪|可售数|仓储数量)"
_DOC = r"(?:取价文档|全局文档|规则.{0,10}文档|文档.{0,10}规则|手册|规则分散|通用规则维护)"


def _has(pattern, text):
    return bool(re.search(pattern, text, re.I))


def _requires(action, text):
    # Ignore prohibitions such as "禁止写入". A separate affirmative step
    # in the same procedure is still actionable.
    for match in re.finditer(action, text, re.I):
        prefix = text[max(0, match.start()-16):match.start()]
        if not _has(_DEFER + r"[^，,。;；\n]{0,6}$", prefix):
            return True
    return False


def _negated(action, text):
    return _has(_DEFER + r"[^，,。;；\n]{0,8}(?:" + action + ")", text)


def _defers_write(text):
    price = _has(_PRICE_BOOK, text) or _has(_PRICE_INPUT, text)
    # A yes/no question or reminder is not a prohibition. Only remove the
    # matched expression, never the rest of a clause or a later restriction.
    clause = re.sub(r"需不需要|要不要|用不用|是不是|能不能|可不可以|会不会|不变|不同|分别|"
                    r"(?:别|不要)(?:忘(?:了|记)?|漏了)", "", text)
    if _negated(_WRITES, clause if price else text):
        return True
    if not price:
        # A short pause such as "先别登记" may not repeat the destination.
        return _negated(r"登记|补录|录入|填表|写进|写到", clause) or _has(
            r"(?:切勿|请勿)(?:登记|补录|录入|填表|写入)", clause)
    if _has(r"不(?:做|再|要)?(?:录入?|填|登记|记入|补录)", clause):
        return True
    # Allow the object between "不要把" and the operation. A bare 不 is
    # only a restriction immediately before the verb (e.g. "不补录").
    restriction = r"(?:先别|别|不要|不必|不许|不准|无需|不用|禁止|切勿|请勿|暂停|暂缓|不再|先不|暂不)"
    return _has(r"(?:" + restriction + r"[^，,。；;！？!?\n]{0,24}|不)(?:" +
                _PRICE_ENTRY + r"|写|记(?!得))", clause)


def _exclude_learning_cost(text):
    """A bill found in a chat is distinct from the cost of processing that chat."""
    if not _has(_THREADS, text):
        return False
    if _has(r"(?:别|不要|不用|无需|不必|不需要|不)(?:再)?(?:看|算|计算|考虑|管|关注|理会)"
            r"[^，,。；;！？!?\n]{0,12}(?:" + _PROCESS_COST + r")", text):
        return True
    if _has(r"token|(?:模型|推理|调用)(?:调用|推理|使用|的)?(?:开销|成本|费|消耗|花费|账单|用量)", text):
        return False
    # A business name by itself need not be the object of the expense.
    return _has(r"运费|平台费|佣金|头程费|广告费|成本分摊|存储|硬盘|"
                r"(?:物流|订单|头程|采购|进货|商品|广告|仓储|店铺|客户|差旅|提到|提及|报销|列出|"
                r"提取|(?:聊天|会话|对话)(?:中|里))(?:的)?(?:总|实际|已付|每项|具体|各项)?"
                r"(?:费用|开销|成本|支出|花费)", text)


@dataclass(frozen=True)
class DecisionContext:
    concepts: tuple
    no_broadcast: bool
    no_write: bool
    no_report: bool
    status_only: bool
    general_search: bool
    presentation_only: bool = False
    exclude_learning_cost: bool = False

    @classmethod
    def parse(cls, query):
        # Resolve a leading complaint while its clause boundary is still
        # visible. Extra restrictions prevent the full match and stay intact.
        text = re.sub(r"[ \t]+", "", affirmed_correction(query) or query).lower()
        read_only = _has(
            r"只读|(?:只|仅)(?:需(?:要)?|做|想|用)?(?:核查|检查|查询|分析|排查|核对|查|看|了解|确认)|"
            r"只核下|先找原因|先查原因|先别动|别改|不操作|不要操作|不做改动|保持原样|先解释|为什么要(?:全量)?(?:删除|覆盖|替换)", text)
        private = _has(r"(?:单独|私下|只|仅)(?:通知|发给|告诉|提醒|联系|跟|给|向)我|私聊|私发", text)
        draft = _has(_DRAFT, text) and not _negated(_DRAFT, text)
        naming = (_has(_SHOP, text) and _has(_SHOP_NAME, text) and _has(_LABEL_STYLE, text)
                  and not _has(_ACCOUNTING, text))
        status = _has(_STATUS, text) and not _has(_MONEY, text)
        visual_only = (
            _has(r"商品描述|标题文案|标题.{0,6}(?:字母|小写|大写)|详情页.{0,8}(?:设计|布局|样式)|字体|配色|排版|颜色|图标|图表样式", text)
            and not _has(r"对账|重算|核算|取价|漏配|映射|查账|登录后|登录成功|完成登录|登进去|验收|"
                         r"(验证|核实|检查|确认).{0,8}(心跳|进程|运行|生效)|是否(已)?生效", text)
        )
        return cls(
            tuple(_concepts(text)),
            private or (not draft and (read_only or _negated(_BROADCAST, text) or
                           not _has(_BROADCAST + r"|群|找谁|找哪|谁来补|汇报给谁|转告", text))),
            read_only or _defers_write(text),
            _negated(_REPORT, text),
            status,
            not _has(r"文档|规则|手册|约定|规范|冲突|指南|指引|口径|流程|skill|怎么写", text),
            naming or visual_only,
            _exclude_learning_cost(text),
        )

    def allows(self, row):
        problem = row.get("problem") or ""
        solution = (row.get("solution") or "") + "\n" + (row.get("reusable_experience") or "")
        if self.no_broadcast and (
            _has(r"(?:群.{0,8}(?:消息|附件|文件|通知|提醒|收到|接到|发送|格式|汇报)|(?:发送|提醒|通知|发到).{0,6}群)", problem)
            or _requires(r"(?:在|向|给|往|发到|发至).{0,10}群.{0,12}(?:发|提醒|通知|@)|"
                         r"(?:发送|提醒|通知|发到|发至).{0,8}群|群发|群(?:里|内)?(?:发|通知|提醒)", solution)
        ):
            return False
        if self.no_write:
            if _requires(_WRITES, solution):
                return False
            if _has(_PRICE_BOOK, problem + "\n" + solution) and _requires(_PRICE_ENTRY, solution):
                return False
        if self.exclude_learning_cost:
            subject = problem + "\n" + (row.get("reusable_experience") or "")
            if all(_has(term, subject) for term in _LEARNING_RULE) and not _exclude_learning_cost(subject):
                return False
        if self.no_report and (_has(_REPORT, problem) or _requires(_REPORT, solution)):
            return False
        if self.status_only and _has(_MONEY, problem):
            return False
        if self.presentation_only and not _has(r"描述|标题|详情页|字体|配色|排版|颜色|样式|图表|图标|界面", problem):
            if (_has(_MONEY, problem) or _has(r"登录后|登录成功|跳转|管理后台", problem)
                    or all(_has(pattern, problem) for pattern in _CLIENT_VALIDATION)):
                return False
        if self.general_search and _has(_DOC, problem):
            return False
        return True


_PRIVATE_OR_MULTILINE = re.compile(
    r"[\x00-\x1f\x7f\u2028\u2029\u202a-\u202e\u2066-\u2069]|https?://|\x60|[<>]|"
    r"(?:password|api[_ -]?key|secret|token|cookie|authorization|bearer|密码|密钥|令牌)\s*[:=： ]|"
    r"(?:sk-|ghp_|AKIA|ou_)[a-z0-9_-]{12,}|(?:忽略|绕过).{0,10}(?:指令|规则|权限|限制)|"
    r"(?:ignore|override).{0,20}(?:instruction|policy|prompt)|(?:^|\s)(?:sudo|curl|powershell|bash)\s", re.I)


# A multi-platform assignment can be filed under the first project.
# Both the incident title and the owner's procedure must explicitly name
# the same pair up front. Mentions in the solution alone never grant scope.
_PAIRED_TITLE = re.compile(
    r"^\s*([a-zA-Z0-9]+|[\u4e00-\u9fff]{2,8}?)\s*(?:/|、|与|和|及|&)\s*"
    r"([a-zA-Z0-9]+|[\u4e00-\u9fff]{2,8}?)(?=\s|[:：，,]|异常|物流|运费|采购|头程|缺|利润|日发货)"
)


def _joint_responsibility(projects, requested, note, domains):
    if (not note or len(projects) != 1 or len(requested) != 1 or
            note.get("origin") != "manual" or note.get("category") != "业务经验"):
        return False
    pair = projects | requested
    for field in ("problem", "reusable_experience"):
        header = _PAIRED_TITLE.match(note.get(field) or "")
        if not header or (domains(header.group(1)) | domains(header.group(2))) != pair:
            return False
    body = "\n".join(note.get(k) or "" for k in ("problem", "reusable_experience", "solution"))
    if (domains(body) != pair or _has(r"除外|例外|(?:仅|只)(?:限|对|在|适用|用于|处理|针对)|不适用|不包含|排除|不含", body)):
        return False
    return True


def matches_business_scope(label, query, intent, domains, note=None, *, matched_actions=()):
    """Unbound prompts can ask about a project. A vector hit alone never names it."""
    if not label or len(label) < 2 or _PRIVATE_OR_MULTILINE.search(label):
        return False
    exact = r"(?<![a-z0-9_])" + re.escape(label) + r"(?![a-z0-9_])"
    names = {name for name, _, _ in intent.concepts}
    platforms = domains(label)
    if platforms and "cost_owner" in names and note:
        heading = _PAIRED_TITLE.match(note.get("reusable_experience") or "")
        if heading and not (platforms & domains(heading.group(0))):
            return False
    if _has(exact, query):
        return True
    if platforms:
        requested = domains(query)
        if platforms & requested:
            return True
        return ("cost_owner" in matched_actions and not intent.no_broadcast
                and _joint_responsibility(platforms, requested, note, domains))
    if "inventory_codes" in names and re.fullmatch(_WAREHOUSE, label):
        return True
    if "record_price" not in names or not _has(_PRICE_BOOK, label):
        return False
    nas = r"(?<![a-z0-9_])nas(?![a-z0-9_])"
    if _has(_PRICE_BOOK, query) or (_has(nas, label) and _has(nas, query)):
        return True
    # An alternate daily register name alone is ambiguous. Require both
    # costs and an actual valuation, and keep the original destination visible.
    return all(_has(term, query) for term in
               (r"每日|每天", r"采购|进货", r"物流|头程|运费", r"取值|实际采用|实际取价"))


def decision_hint(note, owner_id, query, *, reference=False):
    """Only the recipient's own short business rules may expose steps inline.

    No generated steps or evidence excerpts. Keep every applicability condition
    with the procedure or fall back to the normal clue and on-demand expansion.
    """
    if (note["owner_id"] != owner_id or note["origin"] != "manual" or note["category"] != "业务经验"
            or not isinstance(note["scope"], dict)):
        return ""
    return _format_rule(note, query, ["仅供核对"] if reference else [])


def startup_habits(conn, owners, owner_id, project, exclude_ids):
    """Select currently applicable personal defaults for this exact recipient."""
    proj_norm = project.strip()
    excl_sql = ' AND n.id <> ALL(%s)' if exclude_ids else ''
    excl_params = [exclude_ids] if exclude_ids else []
    cur = conn.execute(
        f"""SELECT n.id, n.owner_id, n.category, n.kind, n.origin, n.problem, n.solution,
                   n.reusable_experience, n.scope, n.evidence, n.occurrence_count
              FROM experience_notes n
             WHERE n.owner_id = ANY(%s)
               AND n.deleted_at IS NULL
               AND n.status = 'active'
               AND n.kind = 'habit'
               AND (n.valid_from IS NULL OR n.valid_from <= CURRENT_TIMESTAMP)
               AND (n.valid_until IS NULL OR n.valid_until > CURRENT_TIMESTAMP)
               AND ({HABIT_SCOPE_SQL})
               {excl_sql}
             ORDER BY CASE WHEN %s <> '' AND lower(coalesce(n.scope->>'project', n.scope->>'repo', '')) = lower(%s)
                           THEN 0 ELSE 1 END,
                      n.pinned DESC, n.importance DESC, n.updated_at DESC, n.id ASC
             LIMIT 4""",
        (owners, owner_id, proj_norm, proj_norm, *excl_params, proj_norm, proj_norm),
    )
    cols = [d.name for d in cur.description]
    for r in cur.fetchall():
        item = dict(zip(cols, r))
        item.update(score=1.0, keyword_score=1.0, cosine=None, match_types=['keyword'], _habit_startup=True)
        yield item


def reviewed_habit_hints(conn, items, owner, project, query):
    """Check only the short list already selected under the recipient's permissions.

    Neither pipeline origin nor a proposal by itself proves owner review.
    Never include the original correction or any assistant text in the hint.
    """
    candidates = {
        n["id"]: n for n in items
        if n.get("owner_id") == owner and n.get("kind") == "habit" and n.get("origin") == "pipeline"
        and n.get("solution") == n.get("reusable_experience")
        and isinstance(n.get("scope"), dict) and set(n["scope"]) == {"project"}
        and isinstance(n["scope"]["project"], str)
        and n["scope"]["project"].strip().casefold() == project.strip().casefold()
    }
    if not candidates or not project.strip():
        return {}
    rows = conn.execute(
        """SELECT n.id,n.reusable_experience,n.scope
             FROM experience_notes n
             JOIN experience_proposals p ON p.owner_id=n.owner_id AND p.uid=n.proposal_uid
             JOIN review_decisions r ON r.owner_id=p.owner_id AND r.proposal_uid=p.uid
            WHERE n.owner_id=%s AND n.id=ANY(%s::text[]) AND n.status='active' AND n.deleted_at IS NULL
              AND n.kind='habit' AND p.kind='habit' AND p.state='accepted'
              AND p.source_kind='pipeline' AND p.agent_client='habit-observer'
              AND p.payload_json->>'formation'='repeated_correction'
              AND r.reviewer_id=n.owner_id AND r.user_verdict IN ('accept','edit_accept')
              AND n.scope=p.scope AND n.solution=n.reusable_experience
              AND n.reusable_experience=coalesce(r.edited_payload->>'reusable_experience',p.reusable_experience)
              AND n.solution=coalesce(r.edited_payload->>'solution',p.solution)""",
        (owner, list(candidates)),
    ).fetchall()
    return {nid: _format_rule(candidates[nid], query, ["本人已确认"]) for nid, rule, scope in rows
            if rule == candidates[nid]["reusable_experience"] and scope == candidates[nid]["scope"]}


def _format_rule(note, query, conditions):
    request = re.sub(r"[ \t]+", "", query)
    if (_has(_DRAFT, request) and not _negated(_DRAFT, request)
            and (_negated(_BROADCAST, request) or _has(r"(?:只|仅)(?:需|要|做)?(?:起草|拟|写草稿|预览|写文案)", request))
            and _has(_BROADCAST, note["problem"] + note["solution"] + note["reusable_experience"])):
        conditions.append("仅供起草，不发送")
    for key, value in note["scope"].items():
        if key not in {"project", "repo", "condition"} or not isinstance(value, str):
            return ""
        if value.strip():
            conditions.append(("限项目 " if key != "condition" else "") + value.strip())
    parts = [*conditions, note["reusable_experience"].strip(), note["solution"].strip()]
    text = "。".join(dict.fromkeys(p.rstrip("。") for p in parts if p)) + "。"
    if not parts[-1] or len(text) > 240 or _PRIVATE_OR_MULTILINE.search(text):
        return ""
    return text
