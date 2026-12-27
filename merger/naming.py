"""集号识别、剧名归组与成片/规整命名规划。

纯文件名与文本处理，不依赖 FFmpeg、进程或 Tkinter；可被内核与界面直接调用。
"""

import functools
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from merger.utils import ILLEGAL_NAME_CHARS, natural_cmp

# 各种「集号」写法，按优先级排列。每条都要能取出 base / num 两个组，
# 另加可选的 season（S01）、tag（第 / EP）、suffix（集 / 话）三组标记词。
# 标记词只用来识别，不进剧名——最终产物统一是「剧名xx-xx」。
# 已经合并过的区间文件：「剧名1-13.mp4」表示它本身包含第 1～13 集。
# 这类文件必须和普通单集归到同一部剧，否则会被误判成「不需要合并的单文件」。
_EPISODE_RANGE_RES = (
    # 第1-13集 / 第1~13话 —— 标记词「第」「集」不算剧名
    re.compile(
        r"^(?P<base>.*?)(?P<tag>第)\s*(?P<start>\d{1,4})\s*[-~—至到]\s*"
        r"(?P<end>\d{1,4})\s*(?P<suffix>[集话期部章回卷])$"
    ),
    # 剧名1-13 / 剧名1~13 / 剧名1至13
    re.compile(r"^(?P<base>.*?)(?P<start>\d{1,4})\s*[-~—至到]\s*(?P<end>\d{1,4})$"),
)

_EPISODE_RES = (
    # 第03集 / 第 3 话 —— 「第」是标记词，不算剧名的一部分
    re.compile(r"^(?P<base>.*?)(?P<tag>第)\s*(?P<num>\d{1,4})\s*(?P<suffix>[集话期部章回卷])"),
    # 01集 / 12话 —— 数字后面直接跟中文集数词
    re.compile(r"^(?P<base>.*?)(?P<num>\d{1,4})\s*(?P<suffix>[集话期部章回卷])"),
    # S01E03 —— 季号算进剧名，只吃掉 E03
    re.compile(r"^(?P<base>.*?)(?P<season>[sS]\d{1,3})[eE](?P<num>\d{1,4})(?![0-9])"),
    # [05] / （05） —— 括号里的数字
    re.compile(r"^(?P<base>.*?)[\[［(（【]\s*(?P<num>\d{1,4})\s*[\]］)）】]"),
    # 剧名.EP05 / 剧名 - EP05 —— 必须有分隔符，免得把 "Episode" 里的 e 误判
    re.compile(r"^(?P<base>.*?)(?P<sep>[\s_.\-]+)(?P<tag>[eE][pP]|[eE])(?P<num>\d{1,4})(?![0-9])"),
    # EP05 —— 标记就在开头
    re.compile(r"^(?P<tag>[eE][pP]|[eE])(?P<num>\d{1,4})(?![0-9])"),
    # 结尾裸数字：剧名05 / 剧名-05 / 剧名_5
    re.compile(r"^(?P<base>.*?)(?P<num>\d{1,4})$"),
)


def _clean_base(text: str) -> str:
    """去掉基名两端的空白和分隔符。"""
    return text.strip(" \t_.-·、，")


@dataclass
class EpisodeInfo:
    """一个文件名的集号解析结果。

    base   剧名（不含集号，也不含「第 / EP」这类标记词）
    number 集号；文件里没写集号时为 None
    season 季号，如 ``S01``，算进剧名
    tag    集号前的标记词，如 ``第`` / ``EP``
    suffix 集号后的标记词，如 ``集`` / ``话``
    """

    base: str
    number: Optional[int] = None
    number_end: Optional[int] = None  # 「剧名1-13」的区间终点，普通集号为 None
    season: str = ""
    tag: str = ""
    suffix: str = ""

    @property
    def series_base(self) -> str:
        """剧名 + 季号：归组和命名都以它为准。"""
        return _clean_base(self.base + self.season)


def parse_episode_number(stem: str) -> EpisodeInfo:
    """Split a file stem into its show name and episode number.

    Recognised spellings, in priority order:

    * ``第03集``      -> base ``剧名``, number 3, tag ``第``, suffix ``集``
    * ``01集``        -> base ``剧名``, number 1, suffix ``集``
    * ``Show.S01E03`` -> base ``Show.``, season ``S01``, number 3
    * ``剧名[05]``    -> base ``剧名``, number 5
    * ``Movie.EP07``  -> base ``Movie``, tag ``EP``, number 7
    * ``剧名05``      -> base ``剧名``, number 5
    * ``剧名1-13``    -> base ``剧名``, number 1, number_end 13

    A stem without any episode number yields the whole name as the base, so
    ``小姨你好香.mp4`` still matches its sibling ``小姨你好香10.mp4``.
    """
    text = stem.strip()
    # 区间名优先：「剧名1-13」不能被当成「剧名1 + 集号13」
    for pattern in _EPISODE_RANGE_RES:
        match = pattern.match(text)
        if not match:
            continue
        try:
            start = int(match.group("start"))
            end = int(match.group("end"))
        except ValueError:
            continue
        if start > end:
            start, end = end, start
        groups = match.groupdict()
        return EpisodeInfo(
            base=groups.get("base") or "",
            number=start,
            number_end=end,
            tag=groups.get("tag") or "",
            suffix=groups.get("suffix") or "",
        )
    for pattern in _EPISODE_RES:
        match = pattern.match(text)
        if not match:
            continue
        raw = match.group("num")
        try:
            number = int(raw)
        except ValueError:
            continue
        groups = match.groupdict()
        return EpisodeInfo(
            # base 保持原样，分隔符要等和季号拼起来之后再一起清理，
            # 否则 "Show." + "S01" 会被砍成 "ShowS01"。
            base=groups.get("base") or "",
            number=number,
            season=groups.get("season") or "",
            tag=groups.get("tag") or "",
            suffix=groups.get("suffix") or "",
        )
    return EpisodeInfo(base=_clean_base(text))


def build_series_parts(paths: list[str], fallback_base: str = "") -> tuple[str, str]:
    """把一批素材拆成「剧名」和「集数范围」两段。

    返回 ``(剧名, 范围串)``；无法归为一部剧时剧名返回 ""，范围串为空。
    规则与 :func:`build_series_name` 完全一致，列表与分组共用同一套集号解析。
    """
    if not paths:
        return "", ""
    parsed = [parse_episode_number(Path(path).stem) for path in paths]

    if len(parsed) == 1:
        info = parsed[0]
        if info.number is None:
            return Path(paths[0]).stem, ""
        rng = str(info.number) if info.number_end is None else f"{info.number}-{info.number_end}"
        return Path(paths[0]).stem, rng

    bases = {info.series_base for info in parsed}
    if len(bases) != 1:
        return "", ""  # 不是同一部作品
    base = bases.pop()
    if not base:
        base = _clean_base(fallback_base)
        if not base:
            return "", ""

    used: set[int] = set()
    numbers: list[int] = [0] * len(parsed)
    ends: list[Optional[int]] = [None] * len(parsed)
    for index, info in enumerate(parsed):
        if info.number is not None:
            numbers[index] = info.number
            last = info.number_end if info.number_end is not None else info.number
            ends[index] = last
            used.update(range(info.number, last + 1))
    # 没有集号的文件按名称顺序补号，落到还没被占用的最小集号上
    missing = [i for i, info in enumerate(parsed) if info.number is None]
    missing.sort(
        key=functools.cmp_to_key(
            lambda a, b: natural_cmp(Path(paths[a]).name, Path(paths[b]).name)
        )
    )
    cursor = 1
    for index in missing:
        while cursor in used:
            cursor += 1
        used.add(cursor)
        numbers[index] = cursor
        cursor += 1

    low = min(numbers)
    high = max([n for n in ends if n is not None] or numbers)
    return base, f"{low}-{high}"


def build_series_name(paths: list[str], fallback_base: str = "") -> str:
    """Build the file stem for a merged batch, e.g. ``剧名1-20``.

    The name comes from the sources themselves: the shared show name with the
    episode number replaced by a range.  Marker words such as ``第`` / ``EP``
    / ``集`` are stripped, so the result is always plain ``剧名xx-xx`` no matter
    how the episodes were spelled.  Episode numbers are read from the file
    names; files without a number are counted in name order onto the lowest
    free number, which makes ``小姨你好香.mp4`` + ``小姨你好香10.mp4`` come out
    as ``小姨你好香1-10``.  Files that already contain a range count as every
    episode inside it: ``剧名1-6.mp4`` + ``剧名7.mp4`` -> ``剧名1-7``.

    Returns "" when the sources are not one series (their names differ), so the
    caller can fall back to its own naming rule.
    """
    base, rng = build_series_parts(paths, fallback_base)
    if not base:
        return ""
    if len(paths) == 1:
        return base
    if base[-1:].isdigit():
        return f"{base} {rng}"
    return f"{base}{rng}"


def render_name_template(template: str, ctx: dict[str, object]) -> str:
    """按模板渲染成片文件名（不含扩展名）。

    支持占位符：``{name}`` 剧名、``{range}`` 集数范围、``{index}`` 批次序号、
    ``{date}`` 日期、``{suffix}`` 自定义后缀。占位符缺值时相应片段留空，
    残留的连接符与非法文件名字符一并清掉；渲染结果为空串时由调用方回退。
    """
    text = template or ""
    for key, val in (ctx or {}).items():
        text = text.replace("{" + key + "}", str(val or ""))
    text = re.sub(r"\{\w+\}", "", text)  # 未识别的占位符整段移除
    text = ILLEGAL_NAME_CHARS.sub("", text)
    return text.strip(" _-.")


def scan_name_candidates(paths: list[str]) -> list[dict]:
    """批量命名预检：标注候选成片文件名的重名与非法字符。

    入参为候选完整路径列表，返回与之一一对应的结果项：

    ``path`` 原始候选路径；``stem`` 文件名（不含扩展名）；``duplicate`` 规范化后
    （去扩展名、不区分大小写）与列表中另一候选重名；``illegal`` 原始文件名含
    非法文件名字符。只做静态标注，不触发去重后缀，便于出片前先暴露冲突。
    """
    results: list[dict] = []
    seen: dict[str, int] = {}
    for p in paths:
        stem = Path(p).stem
        key = stem.lower()
        seen[key] = seen.get(key, 0) + 1
        results.append({
            "path": p,
            "stem": stem,
            "duplicate": False,
            "illegal": bool(ILLEGAL_NAME_CHARS.search(stem)),
        })
    for item in results:
        if seen[item["stem"].lower()] > 1:
            item["duplicate"] = True
    return results


def plan_regularize_names(paths: list[str]) -> list[dict]:
    """批量规整素材文件名（P1-2）：把集号写法统一成「剧名 + 两位集号」。

    只做静态规划、不碰硬盘。返回与 ``paths`` 一一对应的计划项：

    ``path`` 原路径；``old_name / old_stem`` 原名；``new_name / new_stem`` 规划名；
    ``status`` 取值：``keep`` 无需改动、``rename`` 可规整、``conflict`` 目标被占用、
    ``illegal`` 规整后含非法字符或为空；``reason`` 给人看的说明。

    规则：
    - 识别不到集号、区间命名（如 1-13）、提不出剧名的，保持原名；
    - 统一去掉「第 / EP / 集」等标记词，集号补零到两位（>99 不补零）；
    - 带季号（S01）的保留季号，集号用 E 衔接；
    - 目标名在本批内重复、或磁盘上已存在另一个同名文件，标为 conflict。
    """
    results: list[dict] = []
    for p in paths:
        src = Path(p)
        info = parse_episode_number(src.stem)
        item: dict[str, object] = {
            "path": p, "old_name": src.name, "old_stem": src.stem,
            "new_stem": src.stem, "new_name": src.name,
            "status": "keep", "reason": "",
        }
        if info.number is None:
            item["reason"] = "未识别到集号，保持原名"
            results.append(item)
            continue
        if info.number_end is not None:
            item["reason"] = "区间命名，保持原名"
            results.append(item)
            continue
        base = info.series_base
        if not base:
            item["reason"] = "无法提取剧名，保持原名"
            results.append(item)
            continue
        num = info.number
        pad = f"{num:02d}" if num <= 99 else str(num)
        new_stem = f"{base}E{pad}" if info.season else f"{base}{pad}"
        new_stem = ILLEGAL_NAME_CHARS.sub("", new_stem).strip(" _-.")
        if not new_stem:
            item["status"] = "illegal"
            item["reason"] = "规整后名称为空"
            results.append(item)
            continue
        if ILLEGAL_NAME_CHARS.search(new_stem):
            item["status"] = "illegal"
            item["reason"] = "名称含非法字符"
            results.append(item)
            continue
        item["new_stem"] = new_stem
        item["new_name"] = new_stem + src.suffix
        if new_stem == src.stem:
            item["reason"] = "命名已规范"
            results.append(item)
            continue
        item["status"] = "rename"
        results.append(item)

    # 批内目标名重复（忽略大小写）
    seen: dict[str, int] = {}
    for item in results:
        if item["status"] == "rename":
            key = str(item["new_stem"]).lower()
            seen[key] = seen.get(key, 0) + 1
    for item in results:
        if item["status"] != "rename":
            continue
        key = str(item["new_stem"]).lower()
        target = Path(str(item["path"])).with_name(str(item["new_name"]))
        if seen[key] > 1:
            item["status"] = "conflict"
            item["reason"] = "规整后与其他素材重名"
        elif target.exists() and target.resolve() != Path(str(item["path"])).resolve():
            item["status"] = "conflict"
            item["reason"] = "目标文件已存在"
    return results
