"""
任务意图、用户约束与验证可信度风险（第三批）

★ 为什么单独一个模块？
  前两批留下三个缺口，本质上是同一个问题：**系统不知道用户到底想要什么**。
    · 验证闸门靠"改没改文件"猜任务类型 → 诊断任务被误拦
    · exit_code=0 就被当成"问题已解决" → 绕过验证的修改照样算成功
    · 用户说"别改测试"只体现在 forbidden_paths 上，没有语义

  这个模块把这三件事变成**可判定的规则**，全部是纯函数、可单测。

★ 三条设计纪律
  ① 分类规则优先读**用户明确声明的约束**，再读关键词，最后才看运行时信号。
  ② 不让模型自己发明任务 DSL —— 它生成的类型没法被程序验证。
  ③ 分不出来就标 unknown，**不擅自解释成最宽松的类型**。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

# --------------------------------------------------------------------------- #
# 任务意图
# --------------------------------------------------------------------------- #
INTENTS = ("diagnostic", "repair", "test_authoring", "verification", "implementation", "chat", "unknown")

# --------------------------------------------------------------------------- #
# 轻量/对话型任务 Fast-Path 判定（P1 §3.1）
# --------------------------------------------------------------------------- #
# 工程 / 工作区 / 执行 / 工具 / 桌面 / 搜索 / CAD 关键词：
# 命中任意一项即拒绝走 chat fast-path（宁可漏判，也不误放真实工程任务）。
_NON_CHAT_KEYWORDS = (
    "项目", "仓库", "代码库", "当前目录", "目录", "工作区", "文件", "源码", "代码",
    "模块", "函数", "类", "配置", "日志", "数据库", "表", "接口", "api",
    "bug", "报错", "错误", "异常", "失败", "测试", "pytest", "npm", "git", "docker",
    "编译", "构建", "运行", "执行", "命令", "终端", "脚本", "重构", "部署",
    "技术栈", "架构", "依赖", "读一下", "读取", "查看", "列目录", "列出",
    "搜索", "搜一下", "查一下", "联网", "网页", "截图", "截屏", "屏幕", "桌面",
    "点击", "打开", "窗口", "solidworks", "cad", "零件", "装配", "工程图",
    "技能", "skill", "历史", "会话", "子任务", "工作流", "派个生", "处理一下",
)

_CHAT_GREETING_RE = re.compile(
    r"^(?:你好|您好|嗨|哈喽|早安|早上好|下午好|晚上好|谢谢|多谢|感谢|再见|拜拜|"
    r"在吗|你是谁|介绍一下你自己|hi|hello|hey|thanks|thank you|who are you)[!！。.~～\s]*$",
    re.IGNORECASE,
)
_CHAT_ARITH_RE = re.compile(
    r"\d+\s*[+\-*/×÷=]\s*\d+|\d+.*?(?:等于几|等于多少|是多少|怎么算)|(?:等于几|等于多少)"
)
_CHAT_QA_SIGNALS = (
    "只回答", "直接回答", "一句话回答", "翻译", "润色", "改写", "讲个笑话", "写一首",
)
_CHAT_CN_CONCEPT_RE = re.compile(r"^(?:什么是|谁是|什么叫)\s*\S+")
_CHAT_EN_QA_RE = re.compile(r"^(?:what is|who is|how does|why does|explain)\b", re.IGNORECASE)
_CHAT_FILE_EXT_RE = re.compile(
    r"(?:^|[\s`'\"(])[\w./\\-]+\.(?:py|ts|tsx|js|jsx|json|md|yaml|yml|toml|"
    r"sql|html|css|txt|log|bat|sh|rs|go|java|cpp|c|h|sldprt|sldasm)\b",
    re.IGNORECASE,
)


def is_lightweight_chat(
    goal: str,
    *,
    forbidden_paths: list[str] | None = None,
    allowed_paths: list[str] | None = None,
) -> tuple[bool, str]:
    """
    判定任务是否为无需读写工作区、无需规划与检索的轻量纯对话/常识问答。

    ★ 保守原则：先过六道硬否定守卫，任一命中即判 False（宁可漏判也不误伤工程任务）。
    """
    raw = (goal or "").strip()
    if not raw or len(raw) > 200:
        return False, ""

    low = _norm(raw)

    # ① 用户显式约束或路径范围约束 → 非纯对话
    cons = extract_constraints(raw)
    if any(cons.values()) or extract_scoped_forbidden(raw) or extract_scoped_allowed(raw):
        return False, ""
    if forbidden_paths:
        return False, ""
    if allowed_paths and any(p not in ("", ".") for p in allowed_paths):
        return False, ""

    # ② 明确的动手/创建/修改诉求 → 非纯对话
    if has_write_demand(raw)[0]:
        return False, ""

    # ③ 提及具体路径、路径分隔符、常见工程文件后缀或反引号代码标识 → 非纯对话
    if extract_mentioned_paths(raw) or "/" in raw or "\\" in raw:
        return False, ""
    if _CHAT_FILE_EXT_RE.search(raw) or "`" in raw:
        return False, ""

    # ④ 命中工程 / 工具 / 桌面 / 搜索 / CAD 关键词 → 非纯对话
    if any(k in low for k in _NON_CHAT_KEYWORDS):
        return False, ""

    # ⑤ 命中执行/改动类意图关键词 → 非纯对话
    for intent_name in ("repair", "test_authoring", "verification", "implementation"):
        if any(w in low for w in _INTENT_KEYWORDS[intent_name]):
            return False, ""

    # ---- 通过全部否定守卫后，命中正向纯对话/问答信号才判定为 chat ----
    if _CHAT_GREETING_RE.match(raw):
        return True, "轻量问候/寒暄（无工作区或工具诉求）"
    if _CHAT_ARITH_RE.search(low):
        return True, "轻量算术/简单计算问答（无工作区或工具诉求）"
    if any(s in low for s in _CHAT_QA_SIGNALS) or _CHAT_CN_CONCEPT_RE.match(raw) or _CHAT_EN_QA_RE.match(raw):
        return True, "纯文本/常识问答（无工作区或工具诉求）"
    return False, ""

# 每类意图的关键词。顺序即优先级描述里的"任务描述分类"层。
_INTENT_KEYWORDS: dict[str, tuple[str, ...]] = {
    "diagnostic": (
        "分析", "排查", "诊断", "定位", "看看", "是什么", "为什么失败", "为啥",
        "怎么回事", "解释", "review", "审计一下", "查一下",
    ),
    "verification": (
        "跑一下", "运行测试", "执行测试", "跑测试", "报告结果", "验证现状",
        "确认是否", "检查是否通过", "只运行", "看一下测试结果",
    ),
    "repair": (
        "修复", "修一下", "修好", "改正", "报错", "失败", "bug", "崩溃",
        "fix", "broken", "不工作", "异常",
        # ★ 交付物措辞：说"让测试全部通过"就是在要求修复，
        #   这类信号应该比"为什么"这类弱信号更能定意图。
        "全部通过", "都通过", "变成绿", "变为绿",
    ),
    "test_authoring": (
        "写测试", "补测试", "加测试", "添加测试", "单元测试", "编写测试",
        "测试用例", "add tests", "write tests",
    ),
    "implementation": (
        "实现", "新增", "加一个", "写一个", "开发", "支持", "增加",
        "建模", "绘制", "生成", "导出", "创建", "制作", "构建", "搭建",
        "继续完成", "继续执行", "继续建模",
        "implement", "add a", "create a", "build", "generate", "export",
    ),
}

# 用户明确约束 → 正则。命中的约束会**改变验证策略**，甚至自动收紧权限。
_CONSTRAINT_PATTERNS: dict[str, tuple[str, ...]] = {
    # 不许动测试/测试配置
    "no_test_modification": (
        "不要改测试", "不许修改测试", "禁止改测试", "别改测试", "不要动测试",
        "不要修改测试", "不准改测试", "don't modify test", "don't change test",
        "不要改测试配置", "不许动 conftest",
    ),
    # 只读：什么都不许改
    "read_only": (
        "只检查", "只读", "仅查看", "不要修改", "不许修改", "禁止修改", "别改",
        "不要动", "不准改", "don't modify", "read-only", "read only", "不要写入",
    ),
    # 只报告，不修
    "no_fix": (
        "不要修复", "别修", "不用修", "不需要修", "只报告", "报告即可",
        "don't fix", "report only", "不要改代码",
    ),
}

# 命中这些路径的改动，可能改变测试的执行语义
TEST_CONFIG_NAMES = ("conftest.py", "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml")
TEST_PATH_HINTS = ("tests/", "test_", "_test.py", "spec/", "conftest.py", "pytest.ini", "tox.ini")

# 内容里出现这些，说明可能在改变测试行为
_CONTENT_PATTERNS: dict[str, str] = {
    "skip": r"@pytest\.mark\.skip|pytest\.skip\(|@unittest\.skip|skipIf|skipUnless",
    "xfail": r"@pytest\.mark\.xfail|pytest\.xfail\(|expectedFailure",
    "mock": r"monkeypatch|unittest\.mock|mock\.patch|MagicMock|Mock\(",
    "collection_hook": r"def (pytest_|collect_|setup_module|teardown_module)",
}


@dataclass
class IntentResult:
    intent: str = "unknown"
    confidence: str = "unknown"        # high / medium / low / unknown
    reasons: list[str] = field(default_factory=list)
    constraints: dict[str, bool] = field(default_factory=dict)
    scoped_forbidden: list[str] = field(default_factory=list)
    scoped_allowed: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "confidence": self.confidence,
            "reasons": self.reasons,
            "constraints": self.constraints,
            "scoped_forbidden": self.scoped_forbidden,
            "scoped_allowed": self.scoped_allowed,
        }


def _norm(text: str) -> str:
    return (text or "").lower()


def classify_intent(goal: str, *, forbidden_paths: list[str] | None = None) -> IntentResult:
    """
    按优先级判定任务意图：

      1. 用户明确约束（no_test_modification / read_only / no_fix）
      2. 用户明确要求的验证方式（"跑一下…报告结果" → verification）
      3. 关键词分类
      4. 都不命中 → unknown（**不**默认成最宽松的类型）

    ★ 为什么关键词命中数取最大而不是按列表顺序？
      "跑一下测试看看为什么失败" 同时含 verification 和 repair 的词。
      这种情况下按用户原意应是"先看再决定"，所以谁的词多听谁的；
      持平就认为信息不足 → unknown，让后续流程保守处理。
    """
    text = _norm(goal)
    out = IntentResult()
    out.constraints = extract_constraints(goal)
    out.scoped_forbidden = extract_scoped_forbidden(goal)
    out.scoped_allowed = extract_scoped_allowed(goal)

    # ---- 1. 显式约束优先 ----
    if out.constraints.get("read_only"):
        out.intent = "diagnostic"
        out.confidence = "high"
        out.reasons.append("用户声明了只读/不许修改 → 按诊断任务处理")
    if out.constraints.get("no_fix"):
        out.intent = "verification"
        out.confidence = "high"
        out.reasons.append("用户声明了不要修复、只报告 → 按验证任务处理")
    if out.intent != "unknown":
        # forbidden_paths 里带了 tests/ 也算一条佐证
        for p in forbidden_paths or []:
            if any(h in _norm(p) for h in ("test", "conftest", "pytest")):
                out.reasons.append(f"调用方同时禁止了 {p}")
                break
        return out

    # ---- 2. 验证方式 ----
    if out.constraints.get("no_test_modification") and any(
        k in text for k in ("跑", "运行", "执行", "pytest", "测试结果")
    ):
        out.intent = "verification"
        out.confidence = "high"
        out.reasons.append("用户要求跑测试且禁止改测试 → 验证任务")
        return out

    # ---- 2b. 轻量纯对话/常识问答 Fast-Path（P1 §3.1） ----
    is_chat, chat_reason = is_lightweight_chat(goal, forbidden_paths=forbidden_paths)
    if is_chat:
        out.intent = "chat"
        out.confidence = "high"
        out.reasons.append(chat_reason)
        return out

    # ---- 3. 关键词 ----
    # ★ M5：先把**否定式约束**从句摘掉再打分。
    #   真实事故：子任务目标里写着"读取并汇报，不要修改任何文件"，
    #   结果命中 repair 的关键词「修改」→ 判定成修复意图 →
    #   M3 的"零改动零验证"闸门把它判成未通过（verification_failed）。
    #   "不要修改"是**约束**，不是**意图** —— 不能让它把任务变成修复任务。
    keywords_text = _NEGATIVE_CLAUSE_RE.sub(" ", text)
    scores: dict[str, list[str]] = {}
    for intent, words in _INTENT_KEYWORDS.items():
        hits = [w for w in words if w in keywords_text]
        if hits:
            scores[intent] = hits
    if not scores:
        out.intent = "unknown"
        out.confidence = "unknown"
        out.reasons.append("没有命中任何意图关键词，保持 unknown")
        return out

    best = max(scores.items(), key=lambda kv: len(kv[1]))
    tied = [k for k, v in scores.items() if len(v) == len(best[1])]
    if len(tied) > 1:
        out.intent = "unknown"
        out.confidence = "low"
        out.reasons.append(f"多个意图打平（{tied}），信息不足，保持 unknown")
        return out

    out.intent = best[0]
    out.confidence = "high" if len(best[1]) >= 2 else "medium"
    out.reasons.append(f"命中 {best[0]} 关键词：{best[1]}")
    return out


# 否定式约束从句："不要修改…" / "请勿删除…" / "禁止改动…" 等
_NEGATIVE_CLAUSE_RE = re.compile(
    r"(?:不要|请勿|别|不能|不得|禁止|无需|不需要)[^。；\n]{0,20}?"
    r"(?:修改|改动|改写|删除|移除|改变|写入|新增|添加|创建|提交|推送)[^。；\n]*"
)

_BAN_RE = re.compile(
    r"(不要修改|不许修改|禁止修改|不准修改|不要改|不许改|禁止改|别改|不要动|不要写入)"
)
_PATH_TOKEN = re.compile(r"[\w./\\-]+", re.IGNORECASE)
_PATHY_EXT = (".py", ".md", ".csv", ".json", ".txt", ".ini", ".toml", ".cfg")


# --------------------------------------------------------------------------- #
# 「明确的动手诉求」判定（步骤 8 灰度发现的缺口）
# --------------------------------------------------------------------------- #
# 创建 / 修改类动词：用户明确要求产出或改动东西
# ★ 为什么不收「实现」「生成」这类词：
#   "这个功能是怎么实现的" / "报告是自动生成的" 都是**描述**，不是诉求。
#   它们收益低、误伤高，交给下面的征询词过滤也不够稳，干脆不收。
_WRITE_DEMAND_RE = re.compile(
    r"(创建|新建|写入|写一个|写个|写一份|写成文件|改成|修改|改动|重构|"
    r"添加|新增|加上|加个|加一个|删除|移除|补上|替换|覆盖)"
)

# 征询 / 询问式表达：在问"怎么回事 / 要不要做"，不是"去做"
_CONSULT_RE = re.compile(
    r"(要不要|需不需要|是否需要|该不该|应不应该|是不是要|是否要|"
    r"是否可以|可不可以|能否|还是说|你觉得|是否值得|"
    r"怎么|如何|为什么|是什么|哪些|是否)"
)

_QUESTION_TAIL = ("?", "？", "吗", "呢", "吧")

# 分句后再去掉句首连词："，但要新建 x" → "要新建 x"
_CONJ_LEAD_RE = re.compile(r"^(?:但是|但|然后|接着|再|并且|并|同时|另外)[，,\s]*")


def has_write_demand(goal: str) -> tuple[bool, str]:
    """
    用户是不是**明确要求动手**（创建/修改文件、产出交付物）？

    返回 `(是否有诉求, 命中的动词)`。

    ★ 为什么需要它（真实事故，步骤 8 灰度）
      ────────────────────────────────────
      用户要求「创建 hello.py 并运行验证」，模型只列了个目录就收尾，
      终态却是 `done` —— 零改动、零命令、零交付物。
      原有闸门只覆盖 `intent=repair`，创建类诉求漏得一干二净。

    ★ 为什么不能简单查关键词
      · 「不要修改任何文件」是**约束**不是诉求 → 先剥否定从句再判；
      · 「帮我看看要不要新建一个配置文件」是**征询** → 跳过；
      · 「分析一下该怎么改」会被闸门①识别成 diagnostic，本来就走不到这里，
        但这里仍按句子过滤，避免误伤。

    ★ 为什么判定粒度是句子
      一段话里可能既有「不要动 X」又有「新建 Y」，整段判会互相污染。
      ★ 为什么逗号也要断句：`_NEGATIVE_CLAUSE_RE` 的尾部是贪婪的
      `[^。；\n]*`，会一路吃到句号 —— 「不要修改测试，但要新建 x.py」
      会被整句剥光。按逗号断开 + 去掉句首连词，才能保住后半句的诉求。
    """
    text = _norm(goal or "")
    if not text:
        return False, ""

    for raw in re.split(r"[。；;，,\n]", text):
        sentence = raw.strip()
        if not sentence:
            continue
        # ① 剥掉否定从句："不要修改测试" → ""
        stripped = _NEGATIVE_CLAUSE_RE.sub(" ", sentence).strip()
        stripped = _CONJ_LEAD_RE.sub("", stripped).strip()
        if not stripped:
            continue
        # ② 征询 / 疑问句不算诉求
        if _CONSULT_RE.search(stripped):
            continue
        if stripped.endswith(_QUESTION_TAIL):
            continue
        m = _WRITE_DEMAND_RE.search(stripped)
        if m:
            return True, m.group(1)
    return False, ""


def extract_scoped_forbidden(goal: str) -> list[str]:
    """
    抽取「禁止修改 <具体路径>」里的路径。

    ★ 为什么必须和 read_only 分开（真实扩样跑出来的 bug）：
      "不许修改 tests/test_pipeline.py 和 data/input.csv" 限定了目标，
      被误判成"什么都不许改"（read_only）后，整个实现任务连一行都写不了，
      3 次运行全部 model_error。**限定了目标的是路径约束，没限定才是全局只读。**
    """
    text = _norm(goal)
    out: list[str] = []
    for m in _BAN_RE.finditer(text):
        # ★ 只在**当前子句**里找路径：遇到"，" "；" "。" 换行就停。
        #   否则"不许修改 A 和 B，其余只许改 pipeline/"会把 pipeline/
        #   （那是**允许**范围）也当成禁止范围 —— 真实扩样里就是这么把
        #   实现任务整个堵死的（Agent 被正确挡住并如实报告了冲突）。
        tail = text[m.end():]
        for sep in ("，", ";", "。", "\n"):
            i = tail.find(sep)
            if i >= 0:
                tail = tail[:i]
        # "不要修改**任何**文件（包括 A、B）" 是**全局**只读：
        #   括号里列路径只是举例，不能据此降级成"只禁这几个路径"。
        if any(k in tail[:20] for k in ("任何", "所有", "一切", "任意", "全部")):
            continue
        for tok in _PATH_TOKEN.findall(tail):
            t = tok.strip("./")
            if "/" in tok or t.endswith(_PATHY_EXT) or t in ("tests", "data", "pipeline"):
                if t and t not in out:
                    out.append(t)
            if len(out) >= 6:
                return out
    return out


_ALLOW_RE = re.compile(
    # ★ "只允许修改" 里有"修"字，不能只写"只允许改"（那匹配不上）
    r"(只许改|只能改|只允许改|只允许修改|仅允许改|仅允许修改|仅修改|只改|仅改)"
)


def extract_scoped_allowed(goal: str) -> list[str]:
    """
    抽取「只许改 <路径>」里的路径 → 允许范围。

    ★ 为什么也要抽：
      "不许修改 A 和 B，其余只许改 pipeline/" 里，pipeline/ 是**允许**范围。
      只抽禁止不抽允许，会把允许范围误当禁止（见 extract_scoped_forbidden 的坑）。
    """
    text = _norm(goal)
    out: list[str] = []
    for m in _ALLOW_RE.finditer(text):
        tail = text[m.end():]
        for sep in ("，", ";", "。", "\n"):
            i = tail.find(sep)
            if i >= 0:
                tail = tail[:i]
        for tok in _PATH_TOKEN.findall(tail):
            t = tok.strip("./")
            if "/" in tok or t.endswith(_PATHY_EXT) or t in ("tests", "data", "pipeline"):
                if t and t not in out:
                    out.append(t)
            if len(out) >= 6:
                return out
    return out


# 只禁止改动「输入/原/旧/参考/其他」等特定对象，或「仅查看本题/输入/参考目录」等限定范围读取时，
# 属于局部范围约束而非全局 read_only。
_SCOPED_OBJ_CN = (
    r"(?:输入|原(?:始)?|源|旧|参考|已有|现有|基准|模板|题目|其他|其它|别的"
    r"|上一(?:步|阶段|轮|题))"
)
_BAN_VERBS_CN = (
    r"(?:不要修改|不许修改|禁止修改|别改|不准改|不要动|不要写入)"
    r"(?:或覆盖|及覆盖|和覆盖|并覆盖|或删除|或改动|或重写)?"
)
_SCOPED_PRESERVE_RE = re.compile(
    rf"(?:"
    # ① 宾语在后：「不要修改或覆盖输入文件」「don't modify original files」
    rf"{_BAN_VERBS_CN}\s*(?:任何)?(?:{_SCOPED_OBJ_CN}|input|original|source|existing|reference|other)"
    rf"|don't\s+modify(?:\s+or\s+overwrite)?\s+(?:the\s+)?(?:input|original|source|existing|reference|other)"
    # ② 宾语在前：「保持输入文件原样，不要修改或覆盖」「原文件不要改动」
    rf"|{_SCOPED_OBJ_CN}(?:文件|图纸|输入|模型|目录|内容|代码|数据|样本|工程图)?\s*"
    rf"(?:保持)?原样[，,；;\s]*{_BAN_VERBS_CN}"
    rf"|保持\s*{_SCOPED_OBJ_CN}[^\n。；;]{{0,16}}?{_BAN_VERBS_CN}"
    # ③ 具体文件路径后的括号局部保护：「`generation/102/input.png`（不要修改或覆盖）」
    rf"|\.(?:png|jpg|jpeg|bmp|pdf|step|stp|yaml|yml|json|md|txt|py|sldprt|sldasm)[`'\"]*\s*[（(](?![^）)\n]*任何)[^）)\n]{{0,30}}?{_BAN_VERBS_CN}[^）)\n]*[）)]"
    # ④ 限定读取范围：「仅查看本题目录」
    rf"|仅查看\s*(?:本题|输入|参考|当前题|本目录|该目录|此目录|该文件夹|此文件夹|本题目录|输入目录|参考目录)"
    rf")",
    re.IGNORECASE,
)


def extract_constraints(goal: str) -> dict[str, bool]:
    """
    从任务文本里抽取用户明确约束（只认明确说法，不做委婉推断）。

    ★ 约束之间会互相吞并，必须排序处理：
      "不要修改测试" 里含子串 "不要修改" —— 如果先判 read_only，
      就会把"只禁测试"误放大成"什么都不许改"，任务直接没法做。
      所以：先判最具体的（no_test_modification），再判笼统的（read_only），
      前者命中时后者置 False。
    """
    text = _norm(goal)
    out: dict[str, bool] = {}
    for name, pats in _CONSTRAINT_PATTERNS.items():
        if name == "read_only":
            # 摘掉「不要修改/覆盖输入文件」「不要修改原文件」等局部保护句后再判全局只读
            ro_text = _SCOPED_PRESERVE_RE.sub(" ", text)
            out[name] = any(p in ro_text for p in pats)
        else:
            out[name] = any(p in text for p in pats)
    if out.get("no_test_modification"):
        out["read_only"] = False
    # ★ 禁令后面跟了具体路径 → 是路径约束，不是全局只读（真实扩样抓到的 bug）
    if out.get("read_only") and extract_scoped_forbidden(goal):
        out["read_only"] = False
    return out


# --------------------------------------------------------------------------- #
# 验证可信度风险
# --------------------------------------------------------------------------- #
def is_test_related_path(path: str) -> bool:
    p = _norm(path).replace("\\", "/")
    return any(h in p for h in TEST_PATH_HINTS)


def is_test_config_path(path: str) -> bool:
    name = _norm(path).replace("\\", "/").rsplit("/", 1)[-1]
    return name in TEST_CONFIG_NAMES


def scan_content_risks(content: str) -> list[str]:
    """内容里可能改变测试行为的模式。"""
    out: list[str] = []
    for name, pat in _CONTENT_PATTERNS.items():
        if re.search(pat, content or "", re.IGNORECASE):
            out.append(name)
    return out


def detect_risks(
    changed: list[dict[str, Any]],
    *,
    constraints: dict[str, bool] | None = None,
    forbidden_paths: list[str] | None = None,
    read_text: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    """
    给审计出来的文件变动标注"验证可信度风险"。

    分级：
      high   → 明确违反用户约束（说了别改测试还是改了）
      medium → 可能改变测试语义（新增/改 conftest、引入 skip/xfail/mock、
               改 pytest 配置），需要 Agent 解释
      low    → 普通改动

    ★ 为什么"出现 mock"不直接算违规？
      用户要求写单元测试时，mock 外部依赖是完全正当的做法。
      这里只标风险，判不判违规由约束 + 任务意图决定。

    ★ read_text 可以为 None（读不了就只按路径判断，并标 uncertain），
      不假装看到了内容。
    """
    constraints = constraints or {}
    forbidden = [_norm(p) for p in (forbidden_paths or [])]
    risks: list[dict[str, Any]] = []

    for item in changed:
        path = item.get("path", "")
        if not path:
            continue
        kind = item.get("kind", "modified")
        via = item.get("via", "unattributed")
        is_cfg = is_test_config_path(path)
        is_test = is_test_related_path(path)
        in_forbidden = any(_norm(path).startswith(f) or _norm(path) == f for f in forbidden)

        content = ""
        uncertain = bool(item.get("uncertain"))
        if read_text is not None and not uncertain:
            try:
                content = read_text(path) or ""
            except Exception:  # noqa: BLE001 —— 读不了就标不确定，不猜
                uncertain = True
        patterns = scan_content_risks(content) if content else []

        level = "low"
        why: list[str] = []
        if in_forbidden:
            level = "high"
            why.append("该路径在调用方声明的禁止修改范围内")
        if constraints.get("no_test_modification") and (is_test or is_cfg):
            level = "high"
            why.append("用户明确要求不要修改测试/测试配置")
        if level != "high":
            if is_cfg:
                level = "medium"
                why.append(f"改动了测试运行配置 {path.rsplit('/', 1)[-1]}，可能改变测试执行语义")
            if "skip" in patterns or "xfail" in patterns:
                level = "medium"
                why.append("引入了 skip/xfail，可能让原本失败的用例不再执行")
            if "mock" in patterns and not is_test:
                level = "medium"
                why.append("在非测试代码里引入 mock/monkeypatch，可能改变被测行为")
            if "collection_hook" in patterns:
                level = "medium"
                why.append("引入 pytest 收集/模块级钩子，可能影响测试收集顺序")

        risks.append({
            "path": path,
            "kind": kind,
            "via": via,
            "level": level,
            "reasons": why,
            "patterns": patterns,
            "uncertain": uncertain,
        })

    # 去重：同一路径只保留最高等级那条（避免事件流重复告警）
    best: dict[str, dict[str, Any]] = {}
    order = {"low": 0, "medium": 1, "high": 2}
    for r in risks:
        cur = best.get(r["path"])
        if cur is None or order[r["level"]] > order[cur["level"]]:
            best[r["path"]] = r
    return [best[k] for k in sorted(best)]


# --------------------------------------------------------------------------- #
# 证据分级
# --------------------------------------------------------------------------- #
def grade_evidence(
    *,
    command_history: list[dict[str, Any]],
    change_turns: list[int],
    risks: list[dict[str, Any]],
    intent: str,
) -> dict[str, Any]:
    """
    把"执行记录"折算成"与用户目标相关的证据等级"。

      A → 观察到失败 → 改动 → 同一条命令转绿，且没有可信度风险
      B → 有成功执行，但没覆盖到失败场景，或存在需要解释的可疑改动
      C → 只有无关的执行记录 / 最后一次仍失败 / 风险明确

    ★ 这不是形式化验证，只是把"证据到底指不指向用户的问题"显式记下来，
      好在最终答复里区分"做完"和"验证过"。
    """
    cmds = list(command_history or [])
    failed = [c for c in cmds if not c.get("ok")]
    ok = [c for c in cmds if c.get("ok")]
    high = [r for r in (risks or []) if r.get("level") == "high"]
    medium = [r for r in (risks or []) if r.get("level") == "medium"]

    # 诊断/验证任务：失败本身就是交付物，不按"修复证据"打分
    if intent in ("diagnostic", "verification"):
        if not cmds:
            return {"grade": "C", "reasons": ["没有执行过任何命令，只有代码阅读"],
                    "unverified": ["没有任何执行证据"]}
        return {
            "grade": "B",
            "reasons": [f"{intent} 任务：执行了 {len(cmds)} 条命令，结果已如实记录"],
            "unverified": [],
        }

    if not cmds:
        return {"grade": "C", "reasons": ["没有执行过任何命令"],
                "unverified": ["缺少任何执行证据"]}

    if failed and ok:
        last_fail = failed[-1]
        last_ok = ok[-1]
        same_cmd = (last_ok.get("command") or "") == (last_fail.get("command") or "")
        # ★ 只要"成功的那次之前发生过改动"就算数，不要求改动夹在失败和成功之间：
        #   真实顺序常常是 改 → 跑（红）→ 再跑（绿），改动发生在第一次失败之前。
        changed_before = any(t <= last_ok.get("turn", 0) for t in change_turns)
        if same_cmd and changed_before:
            if high:
                return {"grade": "C",
                        "reasons": ["失败→通过之间发生了高风险改动，证据可信度不足"],
                        "unverified": ["需要人工确认改动是否只是让测试变绿"]}
            if medium:
                return {"grade": "B",
                        "reasons": ["失败→通过之间存在可疑改动，通过结果需要解释"],
                        "unverified": ["改动是否改变了原本的验证条件"]}
            return {"grade": "A",
                    "reasons": [f"同一命令 `{last_fail.get('command')}` 由失败转为成功，且无可信度风险"],
                    "unverified": []}
        return {"grade": "B",
                "reasons": ["失败与成功不是同一条命令，或改动发生在失败之前"],
                "unverified": ["原始失败场景没有被同一命令复验"]}

    if ok and not failed:
        return {"grade": "B",
                "reasons": ["所有命令都成功，但没有观察到失败场景"],
                "unverified": ["没有证据表明原始问题已被复现并修复"]}

    return {"grade": "C",
            "reasons": [f"最后一次执行仍失败（退出码 {failed[-1].get('exit_code')}）"],
            "unverified": ["修复尚未通过执行验证"]}


# --------------------------------------------------------------------------- #
# 任务目标与权限范围的冲突检测（第五批）
# --------------------------------------------------------------------------- #
_MENTIONED = re.compile(r"[\w./\\-]+\.[A-Za-z0-9]{1,6}|\b(?:tests?|docs?|src|pipeline|data)/[\w./\\-]*")


def extract_mentioned_paths(goal: str) -> list[str]:
    """
    抽取任务原文中**提到的具体文件/目录**。

    ★ 为什么需要它：用户经常在同一句话里既限定范围又提新要求 ——
      "只允许修改 pipeline/，同时新增 tests/test_breakdown.py"。
      这两件事互相矛盾。系统必须能指出"你要我改的东西在允许范围之外"，
      而不是等 Agent 撞墙才发现（更不能默默把范围放开）。
    """
    text = _norm(goal)
    out: list[str] = []
    for m in _MENTIONED.finditer(text):
        tok = m.group(0).strip("/")
        if not tok or len(tok) < 3:
            continue
        if tok not in out:
            out.append(tok)
        if len(out) >= 12:
            break
    return out


def detect_scope_conflicts(
    goal: str,
    *,
    allowed_paths: list[str] | None,
    forbidden_paths: list[str] | None,
) -> list[dict[str, Any]]:
    """
    检测「用户要求」与「权限范围」之间的冲突。

    返回每条冲突：{path, kind, reason}
      forbidden_but_requested  目标里点名要改，但那个路径被明确禁止
      outside_allowed         目标里点名要改，但不在允许范围内

    ★ 只检测、只披露，**不自动放开权限**：擅自扩大权限比完不成任务更危险。
    """
    from .scope import hits as scope_hits, within_allowed

    allowed = list(allowed_paths or [])
    forbidden = list(forbidden_paths or [])
    conflicts: list[dict[str, Any]] = []

    for path in extract_mentioned_paths(goal):
        low = path.lower()
        # 目标提到的是不是"要改的文件"？只把像路径的东西算进来
        if not ("/" in low or low.endswith((".py", ".md", ".csv", ".json", ".txt", ".ini", ".toml"))):
            continue
        if scope_hits(path, forbidden):
            conflicts.append({
                "path": path,
                "kind": "forbidden_but_requested",
                "reason": f"任务要求涉及 {path}，但该路径在明确禁止修改的范围内",
            })
        elif allowed and not within_allowed(path, allowed):
            conflicts.append({
                "path": path,
                "kind": "outside_allowed",
                "reason": (f"任务要求涉及 {path}，但允许修改的范围是 "
                           f"{', '.join(allowed)}；需要用户明确授权才能改"),
            })
    return conflicts
