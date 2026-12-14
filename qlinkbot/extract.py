"""从消息文本中提取视频目标（Bilibili / Douyin）。

规则：
- 一条消息中存在多个结果时，只取文本位置最靠前的第一个；
- B 站支持完整视频链接、b23.tv 短链接、bili2233.cn 短链接
  （协议头可省略，省略或写 http 时均按 https 请求）、BV 号、AV 号；
  完整链接允许站内语言前缀（如 /zh-Hans/video/BV.../、/en/video/av.../），
  B 站会按分享端语言把该段插到路径里；
- 抖音支持完整视频链接（douyin.com/video/<数字ID>）、
  v.douyin.com 短链接；图集（note）、直播、用户/合集页不识别；
- 直播、番剧等非视频内容不识别。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import aiohttp

from .sessionconfig import PLATFORM_BILIBILI, PLATFORM_DOUYIN
from .ytdlp_common import _USER_AGENT

log = logging.getLogger(__name__)

_BVID = r"BV[0-9A-Za-z]{10}"

# 语言前缀（如 zh-Hans / zh-Hant / en / pt）。按形状匹配而非枚举语种：
# 新语种上线无需改代码，且后面还要求紧跟 video/<合法 ID>，不会放宽判定。
_LOCALE_SEG = r"[A-Za-z]{2,4}(?:-[A-Za-z]{2,4})?"

# 文本抽取用：允许语言前缀，使聊天里直接粘贴的语言前缀链接仍按
# “完整链接”（优先级高于裸 BV/AV）参与“位置最靠前”的挑选。
FULL_LINK_RE = re.compile(
    rf"https?://(?:www\.|m\.)?bilibili\.com/"
    rf"(?:{_LOCALE_SEG}/)?video/({_BVID}|av\d+)\b",
    re.IGNORECASE,
)
SHORT_LINK_RE = re.compile(r"https?://b23\.tv/[0-9A-Za-z]+", re.IGNORECASE)
# bili2233.cn 短链：协议头可选（http://、https://、裸域名均可，裸发场景多见于
# 评论区复制），www. 可选。前置负向后顾排除紧邻在域名前的字母/数字/点/下划线/
# 连字符/斜杠/冒号：没有它，evilbili2233.cn/xxx、x.bili2233.cn/xxx、
# ftp://bili2233.cn/xxx、example.com/bili2233.cn/xxx 会匹配到子串而误放行。
# 捕获组1=短码；http / 裸域名在 extract_target 里统一重建为 https 裸域名。
# www 只作识别不作请求主机：实测 www.bili2233.cn 的 DNS 间歇解析失败（curl
# 与 aiohttp 均复现），而裸域名同一短码同一 302 终点稳定可用。
BILI2233_SHORT_LINK_RE = re.compile(
    r"(?<![0-9A-Za-z._\-/:])"
    r"(?:https?://)?"
    r"(?:www\.)?bili2233\.cn/([0-9A-Za-z]+)",
    re.IGNORECASE,
)
BV_ID_RE = re.compile(rf"\b({_BVID})\b")
AV_ID_RE = re.compile(r"\bav(\d{1,15})\b", re.IGNORECASE)

# 主站域名白名单：整值匹配（urlparse 的 hostname 已剥离端口），
# 因此 evilbilibili.com 之类不会因后缀相同而通过。
_BILI_HOSTS = frozenset({"bilibili.com", "www.bilibili.com", "m.bilibili.com"})

# 单个路径段须是完整合法视频 ID，避免把 /video/foo 这类 404 路径当成视频
_VIDEO_ID_SEG_RE = re.compile(rf"(?:{_BVID}|av\d{{1,15}})$", re.IGNORECASE)


def video_id_from_url(url: str) -> str | None:
    """从 B 站视频页 URL 取视频 ID；非视频页面返回 None。

    只接受两种路径形状：<video>/<id> 与 <locale>/<video>/<id>，
    其余（bangumi/play、opus、read、live、space 子域、首页等）一律 None。
    查询串不参与判断（?p=1 等分享参数不影响）。
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if (parsed.hostname or "").lower() not in _BILI_HOSTS:
        return None
    segments = [s for s in parsed.path.split("/") if s]
    if len(segments) == 2:
        head = segments
    elif len(segments) == 3 and re.fullmatch(_LOCALE_SEG, segments[0]):
        head = segments[1:]
    else:
        return None
    if head[0].lower() != "video":
        return None
    return head[1] if _VIDEO_ID_SEG_RE.match(head[1]) else None


# 抖音：仅普通视频页；note（图集）、live、user 等页面不识别
DOUYIN_FULL_LINK_RE = re.compile(
    r"https?://(?:www\.|m\.)?douyin\.com/video/(\d+)\b",
    re.IGNORECASE,
)
DOUYIN_SHORT_LINK_RE = re.compile(
    r"https?://v\.douyin\.com/[0-9A-Za-z_-]+", re.IGNORECASE)

# 优先级：链接类 > 裸 BV > 裸 AV（抖音只有链接类）
_PRIORITY_FULL = 0
_PRIORITY_SHORT = 1
_PRIORITY_BV = 2
_PRIORITY_AV = 3

_EXPAND_TIMEOUT = 10


@dataclass(frozen=True)
class Target:
    """一个待解析的视频目标。"""
    kind: str          # "bvid" | "aid" | "aweme" | "url"
    value: str         # 对应的标识或待展开的短链
    platform: str = PLATFORM_BILIBILI

    @property
    def cache_key(self) -> str:
        return f"{self.platform}:{self.kind}:{self.value.lower()}"

    @property
    def resolve_url(self) -> str:
        if self.kind == "bvid":
            return f"https://www.bilibili.com/video/{self.value}/"
        if self.kind == "aid":
            return f"https://www.bilibili.com/video/{self.value}/"
        if self.kind == "aweme":
            return f"https://www.douyin.com/video/{self.value}"
        return self.value


def extract_target(content: str) -> Target | None:
    candidates: list[tuple[int, int, Target]] = []

    for m in FULL_LINK_RE.finditer(content):
        ident = m.group(1)
        if ident.lower().startswith("bv"):
            target = Target("bvid", ident, PLATFORM_BILIBILI)
        else:
            target = Target("aid", ident.lower(), PLATFORM_BILIBILI)
        candidates.append((m.start(), _PRIORITY_FULL, target))

    for m in SHORT_LINK_RE.finditer(content):
        candidates.append(
            (m.start(), _PRIORITY_SHORT,
             Target("url", m.group(0), PLATFORM_BILIBILI)))

    for m in BILI2233_SHORT_LINK_RE.finditer(content):
        # 统一重建为 https 裸域名绝对 URL：bare / http / www 输入都按 https
        # 请求，aiohttp 不接受无 scheme 的相对形式。短码大小写敏感，原样保留。
        url = f"https://bili2233.cn/{m.group(1)}"
        candidates.append(
            (m.start(), _PRIORITY_SHORT,
             Target("url", url, PLATFORM_BILIBILI)))

    for m in BV_ID_RE.finditer(content):
        candidates.append((m.start(), _PRIORITY_BV,
                           Target("bvid", m.group(1), PLATFORM_BILIBILI)))

    for m in AV_ID_RE.finditer(content):
        # 与链接内 av 号位置重叠时，按优先级排序后自然由链接候选胜出
        candidates.append((m.start(), _PRIORITY_AV,
                           Target("aid", f"av{m.group(1)}",
                                  PLATFORM_BILIBILI)))

    for m in DOUYIN_FULL_LINK_RE.finditer(content):
        candidates.append(
            (m.start(), _PRIORITY_FULL,
             Target("aweme", m.group(1), PLATFORM_DOUYIN)))

    for m in DOUYIN_SHORT_LINK_RE.finditer(content):
        candidates.append(
            (m.start(), _PRIORITY_SHORT,
             Target("url", m.group(0), PLATFORM_DOUYIN)))

    if not candidates:
        return None
    candidates.sort(key=lambda c: (c[0], c[1]))
    return candidates[0][2]


async def expand_short_link(session: aiohttp.ClientSession,
                            url: str) -> str | None:
    """展开 b23.tv / bili2233.cn / v.douyin.com 短链，返回最终 URL。

    Location 头可能是相对路径（如 /video/BVxxx/?...），手动逐跳拼接会
    丢域名；交给 aiohttp 自动跟随重定向，resp.url 即绝对化的最终地址。
    B 站会在最终地址里插入语言前缀（/zh-Hans/video/...），是否视频页
    由调用方用 video_id_from_url 结构化判定。
    """
    try:
        async with session.get(url,
                               allow_redirects=True,
                               max_redirects=5,
                               timeout=aiohttp.ClientTimeout(total=_EXPAND_TIMEOUT),
                               headers={"User-Agent": _USER_AGENT}) as resp:
            resp.release()
            return str(resp.url)
    except (aiohttp.ClientError, TimeoutError) as e:
        log.warning("展开短链 %s 失败: %s", url, e)
        return None


async def normalize_target(session: aiohttp.ClientSession,
                           target: Target) -> Target | None:
    """把短链展开并归一化为 bvid/aid/aweme；非视频页面返回 None。"""
    resolved = target
    if target.kind == "url":
        final_url = await expand_short_link(session, target.value)
        if final_url is None:
            return None
        # 结构化判定视频页（含多语言前缀），而非用文本抽取正则去套 URL
        vid = video_id_from_url(final_url)
        if vid:
            return (Target("bvid", vid, PLATFORM_BILIBILI)
                    if vid.lower().startswith("bv")
                    else Target("aid", vid.lower(), PLATFORM_BILIBILI))
        dm = DOUYIN_FULL_LINK_RE.search(final_url)
        if dm:
            return Target("aweme", dm.group(1), PLATFORM_DOUYIN)
        log.info("短链 %s 指向非视频页面: %s", target.value, final_url)
        return None
    elif target.kind == "aid":
        pass
    return resolved
