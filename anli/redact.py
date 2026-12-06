"""对外发送前的脱敏。

红线：不得把用户上传的敏感材料写进对外产物或第三方服务。
`anli/llm_intake.py` 把案情描述发给大模型之前，必须先过这里。

脱敏是**打码**不是**删除**：保留长度与结构，让模型仍能理解上下文，
但看不出具体是谁、卡号是多少。

2026-10-02 的三条修正，都是实测踩出来的：

1. **不对全文做 NFKC 归一化**。早先版本把整段文本 NFKC 一遍，结果用户的
   全角逗号「，」被改成半角「,」——脱敏不该顺手改写别人的原话。
   现在改成：正则里直接容忍全角数字与各类连字符，**只替换命中处，其余原样不动**。
2. **身份证分组位数写错**。误写成 6+4+2+3+1=16 位，导致
   「110101 19900101 1234」这种带空格的写法整条漏网。正确是 6+8+3+1=18。
3. **自然人姓名完全没有规则**，而原 docstring 却写着"看不出具体是谁"。
   现在按高频姓氏 + 语境共现 + 功能字截断打码。
   截断时必须把被砍掉的尾字接回去，否则「原告张某**与**被告」的「与」会消失——
   脱敏绝不能吃掉用户的原话。
"""

from __future__ import annotations

import re

# 高频中文姓氏（覆盖绝大多数人口）。
# 取舍：宁可过度打码也不可漏网。误伤只影响模型理解力，漏网则让真实姓名出境。
_COMMON_SURNAMES = (
    "王李张刘陈杨黄赵周吴徐孙马朱胡林郭何高罗郑梁谢宋唐许韩冯邓曹彭曾萧田董袁潘于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤"
)
# 姓氏 + 1~2 个汉字。不加后视断言：中文人名后常紧跟动词（张三被驾车撞了），
# 加断言会让「张三被」整体不匹配，反而漏网。代价由功能字截断 + 停用词兜住。
_SURNAME_RE = re.compile(rf"[{_COMMON_SURNAMES}][一-鿿]{{1,2}}")

# 名字后面几乎不会出现的字：虚词、动词、连词。用于把三字截回两字。
_NOT_NAME_TAIL = re.compile(r"[被把在和与的了就都也很来去说骑要将于从对向给让叫]$")

# 明显不是人名的组合（法律术语、普通词、地名连用等）
_NOT_NAME = re.compile(
    r"^(?:"
    r"偿付|偿还|赔偿|补偿|法令|法则|法典|法院|法院|法条|法定|法规|法理|法律|法援|"
    r"王者|王朝|史上|程控|程序|程度|章程|余生|万元|千古|白某|金某|方某|田某|"
    r"金额|金钱|石某|江某|毛某|龙某|史某|陶某|黎某|贺某|顾某|郝某|龚某|邵某|万某|钱某|"
    r"严某|戴某|莫某|孔某|向某|汤某|陆某|汪某|范某|钟某|谭某|叶某|蔡某|余某|"
    r"杜某|苏某|魏某|任某|沈某|姚某|卢某|姜某|崔某|段某|雷某|侯某|薛某|尹某|"
    r"邱某|秦某|熊某|孟某|邹某|白某|付某|韦某|夏某|贾某|廖某|某|张力|"
    r"六经|万一|未曾|江南|北国|南方|北上|东家|西瓜|金山|石灰|水磨|审理|偿付"
    r")"
)

# 只有句子里出现人名语境时才动手，避免把「程序」「法定」这类词打掉
_NAME_CONTEXT = re.compile(
    r"(原告|被告|申请人|被申请人|当事人|受害人|伤者|死者|家属|我方|对方|"
    r"我是|其|系|由|称|名叫|名字|身份|驾驶|撞|殴打|伤害|死亡|遗体|"
    r"律师|法官|医生|警官|先生|女士|同志|住|欠|赔)"
)

# 全角数字 + 各类连字符/分隔符：直接写进字符类，避免动全文。
# 分隔符要能匹配**多个**：用户手打常写成「110101  19900101」或「138 - 0013 - 8000」，
# 写成单个字符组会整条漏网。
_D = r"[0-9０-９]"          # 半角或全角数字
_DX = r"[0-9０-９xX]"        # 数字 + 身份证校验码 x/X（不能写成 [{_D}xX]，那是嵌套字符集）
_D1 = r"[1１]"               # 手机号首位：全角「１」也必须能匹配
_D39 = r"[3-9３-９]"         # 手机号第二位
_SEP = r"[\s\-‐‑‒–—―ー－]{0,3}"


def _mask_digits(head: str, tail: str) -> str:
    return head + "*" * len(tail)


# 顺序有意义：18 位身份证要先处理，否则会被银行卡规则先吃掉。
_RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        "身份证号",
        # 6 位地址码 + 8 位出生日期 + 3 位顺序码 + 1 位校验码 = 18 位
        re.compile(rf"(?<!{_D})({_D}{{6}}){_SEP}({_D}{{8}}){_SEP}({_D}{{3}}{_DX})(?!{_D})"),
        r"\1********\3",
    ),
    (
        "手机号",
        re.compile(rf"(?<!{_D})({_D1}{_D39}{_D}){_SEP}({_D}{{4}}){_SEP}({_D}{{4}})(?!{_D})"),
        r"\1****\3",
    ),
    (
        "银行卡号",
        # 中间段允许再次出现分隔符：用户常按 4 位一组打（6222 0212 3456 7890），
        # 只允许「8~11 位连续」会把这种整条漏掉。
        re.compile(
            rf"(?<!{_D})({_D}{{4}}){_SEP}"
            rf"(?:{_D}{{4}}(?:{_SEP}{_D}{{4}}){{0,2}})"
            rf"{_SEP}({_D}{{4}})(?!{_D})"
        ),
        r"\1********\2",
    ),
    (
        "证件号（护照/驾照等）",
        re.compile(r"(?<![A-Za-z0-9])([A-Za-z])[\s-]?(\d{6,8})(?![A-Za-z0-9])"),
        r"\1******",
    ),
    (
        "邮箱",
        re.compile(r"([A-Za-z0-9._%+-]{1,3})[A-Za-z0-9._%+-]*@([A-Za-z0-9.-]+\.[A-Za-z]{2,})"),
        r"\1***@\2",
    ),
    (
        "详细住址",
        # 只打码行政区划之后的门牌部分，保留省市区便于判断管辖。
        # 后缀扩到 楼/号/室/幢/苑/单元——原先只认「路街巷大道小区村组」，
        # 「XX苑X幢X室」这类常见写法会整条漏掉。
        re.compile(
            r"((?:[一-鿿]{2,10}?(?:省|自治区|市|区|县|旗)){1,3})"
            r"([一-鿿]{1,12}(?:路|街|巷|大道|小区|村|组|苑|里|弄|楼|号|室|幢|单元)[一-鿿\d]{0,12})"
        ),
        r"\1***",
    ),
]

# 这些词后面出现的编号也一并打码
_LABELED_NUMBER = re.compile(
    r"((?:账号|帐号|卡号|账户|流水号|保单号|证件号|统一社会信用代码|身份证号|手机号|护照号|驾照号)"
    r"[:：\s]{0,4})([A-Za-z0-9]{6,})"
)


# ---------------------------------------------------------------- 姓名
# 正则做中文人名识别有天花板，这里不追求"全覆盖"，只保两条高精度路径：
#
#   A. **称谓紧邻**：原告/被告/我是/我叫/由 … 直接跟姓氏+名
#   B. **动作紧邻**：姓氏+名 后面（可隔一个「被/把/将」）紧跟说话或受害类动词
#
# 早先版本是"整段文本里出现任意人名语境，就把全文里所有 姓氏+2字 打掉"，
# 结果「请求**偿付**审理」「陈六**因**交通事故」这类被误伤。
# 误伤会吃掉用户的原话（比漏网更让人莫名其妙），所以宁可漏。
#
# **残余局限（如实写进 TRUST.md）**：没有紧贴称谓或动作的姓名
# （例如「我和张三昨天去看了医生」）识别不到。这需要 NER 模型，
# 不是正则能解决的；当前的选择是「宁可漏，不可吃掉原话」。
_DESIGNATOR = r"(?:原告|被告|上诉人|被上诉人|申请人|被申请人|当事人|受害人|伤者|死者|家属|委托人|姓名\s*[:：]?|名叫|我是|我叫|我方|对方|由|经)"
_NAME_TAIL_CTX = r"(?:说|诉|称|表示|反映|主张|驾驶|撞|殴打|杀害|死亡|受伤|住院|起诉|的身份证|的手机|的住址)"

# A：称谓 + 姓名
_RE_NAME_BY_DESIGNATOR = re.compile(
    rf"({_DESIGNATOR}\s*)([{_COMMON_SURNAMES}][一-鿿]{{1,2}})"
)
# B：姓名 +（可隔一个助词与一个字）+ 动作/说话。
# 允许隔一个字，是为了让「张三被驾车撞了」这种「被 + 施事者」的写法也能命中；
# 只隔一个字是刻意的，再放宽就会开始误伤普通动宾结构。
_RE_NAME_BY_ACTION = re.compile(
    rf"([{_COMMON_SURNAMES}][一-鿿]{{1,2}})(?=[被把将]?[一-鿿]?{_NAME_TAIL_CTX})"
)
# 三字截回两字：姓氏 + 2 字时末位是虚词/动词
_TAIL_PARTICLE = re.compile(r"[被把在和与的了就都也很来去说骑要将于从对向给让叫]$")


def _looks_like_word(name: str) -> bool:
    """停用词判定：命中就不当人名。"""

    if "某" in name:
        return True
    return bool(_NOT_NAME.match(name) or _NOT_NAME.match(name[:2]))


def _mask_name(name: str) -> str:
    suffix = ""
    if len(name) == 3 and _TAIL_PARTICLE.search(name):
        suffix = name[-1]
        name = name[:2]
    return name[0] + "*" * (len(name) - 1) + suffix


def _redact_names(text: str) -> tuple[str, int]:
    """按上面 A / B 两条高精度路径打码疑似自然人姓名。"""

    hits = 0

    def _sub_a(match: re.Match) -> str:
        nonlocal hits
        prefix, name = match.group(1), match.group(2)
        if _looks_like_word(name):
            return match.group(0)
        hits += 1
        return prefix + _mask_name(name)

    def _sub_b(match: re.Match) -> str:
        nonlocal hits
        name = match.group(1)
        if _looks_like_word(name):
            return match.group(0)
        hits += 1
        return _mask_name(name)

    result = _RE_NAME_BY_ACTION.sub(_sub_b, text)
    result = _RE_NAME_BY_DESIGNATOR.sub(_sub_a, result)
    return result, hits


def redact_with_counts(text: str) -> tuple[str, dict[str, int]]:
    """返回 (脱敏后文本, 各类型命中次数)，便于日志与自查。

    除命中处外，**原文本一字不改**。
    """

    if not text:
        return text, {}
    counts: dict[str, int] = {}
    result = text

    # 「带标签的编号」必须**先跑**。否则「身份证号330106…1234」会先被身份证规则
    # 打成「330106********1234」，再被标签规则把「身份证号330106」整段打掉，
    # 变成「身份证号***…********1234」——既多此一举，又让星号数量对不上原文长度。
    result, hit = _LABELED_NUMBER.subn(r"\1***", result)
    if hit:
        counts["带标签的编号"] = counts.get("带标签的编号", 0) + hit

    for label, pattern, replacement in _RULES:
        result, hit = pattern.subn(replacement, result)
        if hit:
            counts[label] = counts.get(label, 0) + hit

    result, name_hits = _redact_names(result)
    if name_hits:
        counts["疑似姓名"] = counts.get("疑似姓名", 0) + name_hits

    return result, counts


def redact(text: str) -> str:
    """把敏感信息打码。只替换命中处，不改写其余原话。"""

    return redact_with_counts(text)[0]


def has_sensitive(text: str) -> bool:
    """是否含敏感信息（用于提示用户「本次对外发送已脱敏」）。"""

    return bool(redact_with_counts(text)[1])


def coverage_report(text: str) -> dict[str, int]:
    """自检用：本次会命中哪些类型。"""

    return redact_with_counts(text)[1]


def describe(counts: dict[str, int]) -> str:
    """给用户看的一句话说明。"""

    if not counts:
        return "未识别到格式规整的个人信息（仍请勿填写身份证号与真实姓名）"
    parts = [f"{label} {number} 处" for label, number in counts.items()]
    return "已打码：" + "、".join(parts)
