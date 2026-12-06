"""模型自由文本里的法条引用扫描与三态核验。

为什么需要这个模块
------------------
`CitationVerifier`（stores.py）验证的是**检索链路**产出的引用：
`agents.py:322-330` 用 `source_id=检索结果.provision_id`、`quote=条文原文[:40]`
构造 citation——也就是说它在验证「我抄的和我自己存的是不是一样」，
在正常流程里两个 reject 分支都走不到。

真正没有覆盖的是**另一条链路**：大模型在论证、策略、风险提示里**自由撰写**的法条提及。
这些文字直接进入交付物，不经过任何核验。
本模块补的正是这一段。

三态判据（借鉴法律数据库的通行做法：只说「库里有没有对上的」，不武断说「这是假的」）
------------------------------------------------------------------------------
  article_exists  库内有该法该条且为现行已核验条文，仅证明定位，不证明模型观点
  unverified      库内有该法该条，但该条尚未核验
  article_mismatch 库内有这部法、但**没有这个条号**——多半是条号迁移或模型记错
  not_in_library  库内连这部法都没有——系统无法验证，相关模型论证不作为结论依据
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 「《民法典》第一千一百七十九条」/「《民法典》第 1179 条」/「民法典第一千一百七十九条」
#
# 两个陷阱（都踩过）：
#  1) 法名用贪婪匹配会把前面一整句吞进来（「……，另民法典」被当成法名）→ 限定不跨标点
#  2) 「本条第 5 条」「上述第 3 条」不是法条引用 → 前置否定词一律排除
_CITE = re.compile(
    r"(?:《(?P<bracket>[^《》\n]{2,40}?)》|(?P<plain>[^《》\n。，；：、！？（）\s]{2,30}?))"
    r"\s*第\s*(?P<num>[0-9零〇一二三四五六七八九十百千万两]+)\s*条"
)

# 这些词开头的「法名」不是法律，是程序性指代或连接词
_NOT_A_LAW = re.compile(
    r"^(本|该|上|此|某|前|后|以下|上述|前引|如上|同上|本引|另|参见|参考|"
    r"另见|依据|根据|按|依|见|以及|和|与|或)"
)
# 句子里出现这些标点时，法名一定已经结束
_NAME_STOP = re.compile(r"[。，；：、！？（）\s]")

_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNIT = {"十": 10, "百": 100, "千": 1000, "万": 10000}

# 简称 → 内置库里的规范全称
LAW_ALIASES: dict[str, str] = {
    "民法典": "中华人民共和国民法典",
    "道路交通安全法": "中华人民共和国道路交通安全法",
    "道交法": "中华人民共和国道路交通安全法",
    "消费者权益保护法": "中华人民共和国消费者权益保护法",
    "消保法": "中华人民共和国消费者权益保护法",
    "刑法": "中华人民共和国刑法",
    "劳动争议调解仲裁法": "中华人民共和国劳动争议调解仲裁法",
    "劳动仲裁法": "中华人民共和国劳动争议调解仲裁法",
    "行政复议法": "中华人民共和国行政复议法",
    "行政处罚法": "中华人民共和国行政处罚法",
}

# 「本条第 5 条」「该条」「上述第 3 条」是程序性指代，不是法条引用
_PRONOUN = re.compile(
    r"^(本|该|此|某|前|后|上述|以下|前引|如上|同上|本引|本款|本项)"
)
# 连接词：出现在法名前面时要剥掉，而不是连着法名一起否掉。
# 「另，民法典第…条」剥掉「另」之后仍应识别为「民法典」。
_CONNECTIVE = re.compile(
    r"^(另见|另|参见|参考|依据|根据|按照|按|依|见|以及|和|与|或|其中)"
)
# 句子里出现这些标点时，法名一定已经结束
_NAME_STOP = re.compile(r"[。，；：、！？（）\s]")

# Compatibility name: matching a known article is NOT verification of the model's words.
GRADE_AUTHORITATIVE = "article_exists"
GRADE_UNVERIFIED = "unverified"
GRADE_MISMATCH = "article_mismatch"
GRADE_NOT_IN_LIB = "not_in_library"

GRADE_LABEL = {
    GRADE_AUTHORITATIVE: "条号在库，引文与适用观点待核验",
    GRADE_UNVERIFIED: "库内但未核验",
    GRADE_MISMATCH: "该法在库、但无此条号",
    GRADE_NOT_IN_LIB: "不在内置法条库，系统无法验证",
}


def cn_to_int(text: str) -> int | None:
    """中文条号转整数。支持「一千一百七十九」「第七十六」「第一千零七十九」「188」。

    朴素写法（遇到单位就结算）在「零」和跨级「十」上会错：
    「第七十六」应��� 76、「第一千零七十九」应是 1079。
    这里用「段 + ���数」的标准写法：低位段先累计，遇到大单位才并入总和。
    """

    text = (text or "").strip()
    # 容忍调用方直接传「第七十六条」这种带序数词的写法
    text = re.sub(r"^第", "", text)
    text = re.sub(r"条$", "", text)
    if not text:
        return None
    if text.isdigit():
        return int(text)

    total = 0        # 已结算的大单位部分
    section = 0      # 当前「百/千」段内累计
    number = 0       # 当前个位数字
    seen_digit = False
    for ch in text:
        if ch in _CN_DIGIT:
            number = _CN_DIGIT[ch]
            seen_digit = True
        elif ch == "万":
            total += (section + number) * 10000
            section = number = 0
            seen_digit = False
        elif ch in ("十", "百", "千"):
            unit = _CN_UNIT[ch]
            # 「第一千零七十九」里的十前面是 0，此时应取 1（十 = 1×10）
            section += (number if number else 1) * unit
            number = 0
            seen_digit = False
        else:
            return None
    if not seen_digit and not section and not total:
        return None
    return total + section + number or None


def _int_to_cn(value: int) -> str:
    """整数转中文条号，用于与库内 `article` 字段比对。"""

    digits = "零一二三四五六七八九"
    if value == 0:
        return "零"
    if value < 10:
        return digits[value]
    if value < 20:
        return "十" + (digits[value % 10] if value % 10 else "")
    if value < 100:
        return digits[value // 10] + "十" + (digits[value % 10] if value % 10 else "")
    if value < 1000:
        head = f"{value // 100}百"
        rest = value % 100
        if rest == 0:
            return head
        if rest < 10:
            return head + "零" + digits[rest]
        return head + cn_to_int_str(rest)
    if value < 10000:
        head = f"{value // 1000}千"
        rest = value % 1000
        if rest == 0:
            return head
        if rest < 100:
            return head + "零" + cn_to_int_str(rest)
        return head + cn_to_int_str(rest)
    return str(value)


def cn_to_int_str(value: int) -> str:
    if value < 10:
        return "零一二三四五六七八九"[value]
    if value < 20:
        return "十" + ("零一二三四五六七八九"[value % 10] if value % 10 else "")
    if value < 100:
        return "零一二三四五六七八九"[value // 10] + "十" + (
            "零一二三四五六七八九"[value % 10] if value % 10 else ""
        )
    if value < 1000:
        tail = value % 100
        if tail == 0:
            return ""
        if tail < 10:
            return "零" + "零一二三四五六七八九"[tail]
        return cn_to_int_str(tail)
    return ""


@dataclass
class ScannedCitation:
    law_name: str
    article_raw: str
    article_num: int | None
    grade: str
    matched_provision_id: str = ""
    matched_article: str = ""
    source_url: str = ""
    timeliness: str = ""
    effectiveness: str = ""
    context: str = ""
    note: str = ""

    @property
    def label(self) -> str:
        return f"{self.law_name} {self.article_raw}"

    @property
    def grade_label(self) -> str:
        return GRADE_LABEL.get(self.grade, self.grade)


def normalize_law_name(name: str) -> str:
    name = name.strip("《》 ")
    if name in LAW_ALIASES:
        return LAW_ALIASES[name]
    return name


def extract_citations(text: str) -> list[tuple[str, str, int | None]]:
    """从自由文本里抽出所有「法名 + 条号」。返回 [(法名, 原始条号, 整数条号)]。"""

    found: list[tuple[str, str, int | None]] = []
    seen: set[tuple[str, int | None]] = set()
    for m in _CITE.finditer(text or ""):
        law = (m.group("bracket") or m.group("plain") or "").strip("《》 \t")
        if m.group("bracket"):
            law = law.strip()
        else:
            # 无书名号：贪婪匹配可能吞掉前文与连接词
            # 「……，另民法典」→「另」→「民法典」
            cut = _NAME_STOP.search(law)
            if cut:
                law = law[cut.end() :]
            while True:
                stripped = _CONNECTIVE.sub("", law, count=1)
                if stripped == law:
                    break
                law = stripped
        law = law.strip()
        if not law or _PRONOUN.match(law):
            continue
        raw = m.group("num")
        num = cn_to_int(raw)
        # 去重按「归一化后的法名 + 条号」，否则「民法典」与「中华人民共和国民法典」
        # 会被当成两条，而它们其实指同一部法。
        key = (normalize_law_name(law), num)
        if key in seen:
            continue
        seen.add(key)
        found.append((law, raw, num))
    return found


def scan_text(
    text: str,
    law_store,
    context: str = "",
    limit: int = 20,
) -> list[ScannedCitation]:
    """扫描一段自由文本里的法条引用，逐条给出三态判定。"""

    results: list[ScannedCitation] = []
    provisions = getattr(law_store, "provisions", []) or []

    by_law: dict[str, list] = {}
    for item in provisions:
        by_law.setdefault(item.law_name, []).append(item)

    for law_raw, article_raw, num in extract_citations(text)[:limit]:
        law = normalize_law_name(law_raw)
        candidates = by_law.get(law, [])
        cited = ScannedCitation(
            law_name=law,
            article_raw=f"第{article_raw}条",
            article_num=num,
            grade=GRADE_NOT_IN_LIB,
            context=context,
        )
        if not candidates:
            cited.note = (
                f"内置法条库（共 {len(provisions)} 条）中没有《{law}》。"
                "系统无法验证这条引用是否属实，请人工核对国家法律法规数据库。"
            )
            results.append(cited)
            continue

        hit = None
        if num is not None:
            for item in candidates:
                got = cn_to_int(_strip_tiao(item.article))
                if got == num:
                    hit = item
                    break
        if hit is None:
            cited.grade = GRADE_MISMATCH
            have = "、".join(item.article for item in candidates[:6])
            cited.note = (
                f"《{law}》在内置库中，但库内没有「{cited.article_raw}」这一条"
                f"（库内该法有：{have}）。可能是修正前条号或记忆有误，请人工核对。"
            )
            results.append(cited)
            continue

        cited.matched_provision_id = hit.provision_id
        cited.matched_article = hit.article
        cited.source_url = hit.source_url or ""
        cited.timeliness = getattr(hit, "timeliness", "") or ""
        cited.effectiveness = getattr(hit, "effectiveness", "") or ""
        if hit.verified and hit.timeliness == "现行有效":
            cited.grade = GRADE_AUTHORITATIVE
            cited.note = f"法律名称和条号在内置已核验条文中存在；尚未核对模型引文和适用观点。来源：{hit.source_url or '内置法条库'}"
        else:
            cited.grade = GRADE_UNVERIFIED
            cited.note = f"该条文尚未完成内容或有效性核验（{hit.timeliness}），不得作为结论依据。"
        results.append(cited)
    return results


def _strip_tiao(article: str) -> str:
    return re.sub(r"^第|条$", "", (article or "").strip())


def summarize(scanned: list[ScannedCitation]) -> dict:
    counts: dict[str, int] = {}
    for item in scanned:
        counts[item.grade] = counts.get(item.grade, 0) + 1
    return {
        "total": len(scanned),
        "counts": counts,
        "unverifiable": sum(
            1 for item in scanned
            if item.grade in (GRADE_NOT_IN_LIB, GRADE_MISMATCH)
        ),
    }
