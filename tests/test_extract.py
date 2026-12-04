"""extract 测试：带语言前缀的 B 站视频链接判定与短链归一化。

b23.tv 展开后 B 站会插入语言段（如 /zh-Hans/video/BV.../），旧实现用
"bilibili.com/video/<id>" 形状的正则去套最终地址，会把真实视频页误判为
非视频页面。这里覆盖正例（仍识别为视频）与反例（仍然拒绝）。
"""

import unittest

from qlinkbot.extract import (
    Target,
    extract_target,
    normalize_target,
    video_id_from_url,
)
from qlinkbot.sessionconfig import PLATFORM_BILIBILI, PLATFORM_DOUYIN

# 线上实际返回的最终地址（b23.tv/LS4oo3L 的 301 终点），用作回归样本
_REAL_SHORT_LINK_FINAL = (
    "https://www.bilibili.com/zh-Hans/video/BV1CfjF6DEJ8/?"
    "buvid=XUBB6B1B237BCFE59B418EF9F1D6ABA7636AD"
    "&from_spmid=main.my-history.0.0&is_story_h5=false"
    "&mid=V7KBZyO3w97Vkzj56Ndy%2Bw%3D%3D&p=1&plat_id=116"
    "&share_from=ugc&share_medium=android_i&share_plat=android"
    "&share_session_id=5c03bdb7-eae0-4308-9db9-c10a499f40d7"
    "&share_source=COPY&share_tag=s_i"
    "&spmid=united.player-video-detail.0.0&timestamp=1796394396"
    "&unique_k=LS4oo3L&up_id=15883143"
)


class VideoIdFromUrlTest(unittest.TestCase):
    """video_id_from_url：只认 <video>/<id> 与 <locale>/<video>/<id>。"""

    def test_locale_prefixed_video_pages(self):
        cases = {
            _REAL_SHORT_LINK_FINAL: "BV1CfjF6DEJ8",
            "https://www.bilibili.com/zh-Hans/video/BV1CfjF6DEJ8": "BV1CfjF6DEJ8",
            "https://www.bilibili.com/zh-Hant/video/BV1CfjF6DEJ8/": "BV1CfjF6DEJ8",
            "https://www.bilibili.com/en/video/BV1CfjF6DEJ8": "BV1CfjF6DEJ8",
            "https://www.bilibili.com/ja/video/BV1CfjF6DEJ8/": "BV1CfjF6DEJ8",
            "https://www.bilibili.com/zh-Hans/video/av170001": "av170001",
            "https://www.bilibili.com/en/video/av170001/": "av170001",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(video_id_from_url(url), expected)

    def test_plain_video_pages_still_match(self):
        cases = {
            "https://www.bilibili.com/video/BV1CfjF6DEJ8/": "BV1CfjF6DEJ8",
            "https://www.bilibili.com/video/BV1CfjF6DEJ8?spm_id_from=333": "BV1CfjF6DEJ8",
            "https://bilibili.com/video/av170001": "av170001",
            "https://m.bilibili.com/video/BV1CfjF6DEJ8": "BV1CfjF6DEJ8",
            "https://www.bilibili.com/video/BV1CfjF6DEJ8/?p=2#reply": "BV1CfjF6DEJ8",
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(video_id_from_url(url), expected)

    def test_non_video_pages_rejected(self):
        cases = [
            "https://www.bilibili.com/zh-Hans/bangumi/play/ep123456",
            "https://www.bilibili.com/bangumi/play/ep123456",
            "https://www.bilibili.com/zh-Hans/opus/123456789",
            "https://www.bilibili.com/read/cv123456",
            "https://www.bilibili.com/live/1234",
            "https://live.bilibili.com/1234",
            "https://space.bilibili.com/123456",
            "https://www.bilibili.com/",
            "https://www.bilibili.com/zh-Hans/",
            "https://www.bilibili.com/zh-Hans/account/history",
            "https://www.bilibili.com/festival/abc?bvid=BV1CfjF6DEJ8",
            "https://www.bilibili.com/video/BV1CfjF6DE",
            "https://www.bilibili.com/zh-Hans/video/BV1CfjF6DE",
            "https://www.bilibili.com/zh-Hans/video/170001",
            "https://b23.tv/LS4oo3L",
            "https://www.douyin.com/video/1234567890123456789",
        ]
        for url in cases:
            with self.subTest(url=url):
                self.assertIsNone(video_id_from_url(url))

    def test_foreign_domains_rejected(self):
        for url in (
            "http://example.com/zh-Hans/video/BV1CfjF6DEJ8",
            "https://evilbilibili.com/video/BV1CfjF6DEJ8",
            "https://bilibili.com.evil.com/video/BV1CfjF6DEJ8",
            "https://www.bilibili.com@evil.com/video/BV1CfjF6DEJ8",
        ):
            with self.subTest(url=url):
                self.assertIsNone(video_id_from_url(url))

    def test_free_form_id_segment_rejected(self):
        # 语言段位置放过但 ID 不完整：交给 yt-dlp 只会报错，提前拒绝
        self.assertIsNone(video_id_from_url(
            "https://www.bilibili.com/zh-Hans/video/foo"))
        self.assertIsNone(video_id_from_url(
            "https://www.bilibili.com/zh-Hans/video/BV1CfjF6DEJ8/extra"))


class ExtractLocaleLinkTest(unittest.TestCase):
    """消息文本抽取：语言前缀链接按“完整链接”参与位置排序。"""

    def test_locale_link_extracted_as_bvid(self):
        t = extract_target(
            f"看这个 {_REAL_SHORT_LINK_FINAL} 很好笑")
        self.assertEqual(t, Target("bvid", "BV1CfjF6DEJ8", PLATFORM_BILIBILI))

    def test_locale_av_link(self):
        t = extract_target("https://www.bilibili.com/en/video/av170001")
        self.assertEqual(t, Target("aid", "av170001", PLATFORM_BILIBILI))

    def test_earliest_position_across_platforms(self):
        t = extract_target(
            "https://www.bilibili.com/zh-Hans/video/BV1CfjF6DEJ8 先 "
            "https://www.douyin.com/video/1234567890123456789")
        self.assertEqual(t.platform, PLATFORM_BILIBILI)
        t = extract_target(
            "https://www.douyin.com/video/1234567890123456789 先 "
            "https://www.bilibili.com/zh-Hans/video/BV1CfjF6DEJ8")
        self.assertEqual(t.platform, PLATFORM_DOUYIN)

    def test_bangumi_link_not_extracted(self):
        self.assertIsNone(extract_target(
            "https://www.bilibili.com/zh-Hans/bangumi/play/ep123456"))


class _FakeRedirectResponse:
    """模拟 aiohttp 跟随重定向后的响应（只需 url / release / 上下文）。"""

    def __init__(self, url: str):
        self.url = url

    def release(self) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    """把短链映射到最终 URL 的 aiohttp.ClientSession 桩。"""

    def __init__(self, mapping: dict):
        self._mapping = mapping
        self.requested: list[str] = []

    def get(self, url, **kwargs):
        self.requested.append(url)
        return _FakeRedirectResponse(self._mapping[url])


class NormalizeTargetTest(unittest.IsolatedAsyncioTestCase):
    """normalize_target：短链展开后的视频页判定与回归。"""

    async def test_reported_short_link_normalized(self):
        session = _FakeSession({"https://b23.tv/LS4oo3L": _REAL_SHORT_LINK_FINAL})
        target = await normalize_target(
            session, Target("url", "https://b23.tv/LS4oo3L", PLATFORM_BILIBILI))
        self.assertEqual(target, Target("bvid", "BV1CfjF6DEJ8", PLATFORM_BILIBILI))
        self.assertEqual(target.resolve_url,
                         "https://www.bilibili.com/video/BV1CfjF6DEJ8/")

    async def test_locale_av_link(self):
        session = _FakeSession({
            "https://b23.tv/avShort":
                "https://www.bilibili.com/zh-Hans/video/av170001?p=1",
        })
        target = await normalize_target(
            session, Target("url", "https://b23.tv/avShort", PLATFORM_BILIBILI))
        self.assertEqual(target, Target("aid", "av170001", PLATFORM_BILIBILI))

    async def test_non_video_redirects_rejected(self):
        finals = [
            "https://www.bilibili.com/zh-Hans/bangumi/play/ep123456",
            "https://www.bilibili.com/zh-Hans/opus/123456789",
            "https://www.bilibili.com/zh-Hans/",
            "https://space.bilibili.com/123456",
            "https://live.bilibili.com/1234",
        ]
        for i, final in enumerate(finals):
            short = f"https://b23.tv/nov{i}"
            with self.subTest(final=final):
                session = _FakeSession({short: final})
                self.assertIsNone(await normalize_target(
                    session, Target("url", short, PLATFORM_BILIBILI)))

    async def test_douyin_short_link_unaffected(self):
        session = _FakeSession({
            "https://v.douyin.com/abc123XYZ/":
                "https://www.douyin.com/video/1234567890123456789",
        })
        target = await normalize_target(
            session, Target("url", "https://v.douyin.com/abc123XYZ/",
                            PLATFORM_DOUYIN))
        self.assertEqual(
            target, Target("aweme", "1234567890123456789", PLATFORM_DOUYIN))

    async def test_douyin_note_page_rejected(self):
        session = _FakeSession({
            "https://v.douyin.com/note123/":
                "https://www.douyin.com/note/1234567890123456789",
        })
        self.assertIsNone(await normalize_target(
            session, Target("url", "https://v.douyin.com/note123/",
                            PLATFORM_DOUYIN)))

    async def test_bvid_target_passthrough_unchanged(self):
        session = _FakeSession({})
        target = Target("bvid", "BV1CfjF6DEJ8", PLATFORM_BILIBILI)
        self.assertEqual(await normalize_target(session, target), target)
        self.assertEqual(session.requested, [])


if __name__ == "__main__":
    unittest.main()
