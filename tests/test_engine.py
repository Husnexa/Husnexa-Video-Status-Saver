"""Checks for the Python engine that runs inside the Android app (app/src/main/assets/py).

Run from the HusnexaAndroid folder:
    python -m pip install yt-dlp            (once)
    python tests/test_engine.py             offline checks (fast, no internet)
    python tests/test_engine.py --live      also downloads from real Snapchat pages

The offline checks feed made-up format lists to the real yt-dlp format selector, so they
catch changes in yt-dlp's selection rules too. Run them after updating yt-dlp, editing
downloader.py, or before every release.
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'app', 'src', 'main', 'assets', 'py'))
os.environ.setdefault('HX_DATA_DIR', tempfile.mkdtemp())

import yt_dlp  # noqa: E402
import downloader  # noqa: E402
import husnexa_extractors as hx  # noqa: E402

LIVE = '--live' in sys.argv
if LIVE:
    sys.argv.remove('--live')


def pick(formats, opts, extractor='Youtube'):
    """Format id(s) yt-dlp picks for these formats with these options."""
    ydl = yt_dlp.YoutubeDL(dict(opts, quiet=True, no_warnings=True, simulate=True))
    info = ydl.process_ie_result({
        'id': 'x', 'title': 't', 'extractor': extractor, 'extractor_key': extractor,
        'webpage_url': 'https://example.com/v', 'formats': [dict(f) for f in formats],
    }, download=False)
    return '+'.join(f['format_id'] for f in (info.get('requested_formats') or [info]))


def video_opts(quality, container='mp4'):
    opts = downloader.video_format_opts(quality, container)
    opts['format'] = downloader.without_watermark(opts['format'])
    return opts


def v(fid, h, ext, vcodec, tbr, w=None):
    return {'format_id': fid, 'url': f'https://x.invalid/{fid}', 'ext': ext, 'height': h,
            'width': w or h * 16 // 9, 'vcodec': vcodec, 'acodec': 'none', 'tbr': tbr}


def a(fid, ext, acodec, abr):
    return {'format_id': fid, 'url': f'https://x.invalid/{fid}', 'ext': ext, 'vcodec': 'none',
            'acodec': acodec, 'abr': abr, 'tbr': abr}


def tt(fid, h, watermark, pref):
    return {'format_id': fid, 'url': f'https://x.invalid/{fid}', 'ext': 'mp4', 'height': h, 'width': h * 9 // 16,
            'vcodec': 'h264', 'acodec': 'aac', 'preference': pref, 'tbr': h * 2,
            'format_note': 'Download video, watermarked' if watermark else None}


YOUTUBE = [
    v('571', 4320, 'mp4', 'av01.0.16M.08', 40000), v('313', 2160, 'webm', 'vp9', 18000),
    v('271', 1440, 'webm', 'vp9', 9000), v('137', 1080, 'mp4', 'avc1.640028', 4500),
    v('248', 1080, 'webm', 'vp9', 3000), v('399', 1080, 'mp4', 'av01.0.08M.08', 2500),
    v('136', 720, 'mp4', 'avc1.4d401f', 2500), a('140', 'm4a', 'mp4a.40.2', 129), a('251', 'webm', 'opus', 140),
]


class Quality(unittest.TestCase):
    """The resolution the user picks is the resolution they get."""

    def test_each_choice_gets_that_height(self):
        cases = {'best': '571', '4320': '571', '2160': '313', '1440': '271', '1080': '137', '720': '136'}
        for quality, video in cases.items():
            with self.subTest(quality=quality):
                self.assertEqual(pick(YOUTUBE, video_opts(quality)), f'{video}+140')

    def test_1080_prefers_h264_for_old_phones(self):
        self.assertTrue(pick(YOUTUBE, video_opts('1080')).startswith('137'))

    def test_vertical_video_uses_height(self):
        vertical = [tt('play-720', 1280, False, -1), tt('play-1080', 1920, False, -1)]
        self.assertEqual(pick(vertical, video_opts('1280'), 'TikTok'), 'play-720')

    def test_mkv_container(self):
        self.assertEqual(downloader.video_format_opts('best', 'mkv')['merge_output_format'], 'mkv')
        self.assertEqual(downloader.video_format_opts('best', 'avi')['merge_output_format'], 'mp4')


class Watermark(unittest.TestCase):
    """A clean copy always wins over a watermarked one (TikTok/Douyin)."""

    CASES = {
        'normal': [tt('download', 1080, True, -2), tt('play-720', 720, False, -1), tt('play-1080', 1080, False, -1)],
        'clean only smaller': [tt('download', 1080, True, -2), tt('play-576', 576, False, -1)],
        'same rank, watermarked bigger': [tt('download', 1080, True, -1), tt('play-720', 720, False, -1)],
    }

    def test_never_watermarked_when_clean_exists(self):
        for name, formats in self.CASES.items():
            for quality in ('best', '1080', '720'):
                with self.subTest(case=name, quality=quality):
                    self.assertNotEqual(pick(formats, video_opts(quality), 'TikTok'), 'download')

    def test_watermarked_only_still_downloads(self):
        self.assertEqual(pick([tt('download', 720, True, -2)], video_opts('best'), 'TikTok'), 'download')


class Folders(unittest.TestCase):
    def test_platform_folder_names(self):
        self.assertEqual(downloader.platform_folder_name('https://www.youtube.com/watch?v=x'), 'YouTube')
        self.assertEqual(downloader.platform_folder_name('https://x.com/a/status/1'), 'X')
        self.assertEqual(downloader.platform_folder_name('https://cdn.example/v.mp4'), 'Other')
        self.assertEqual(downloader.platform_folder_name('https://cf-st.sc-cdn.net/d/a', 'Snapchat'), 'Snapchat')


class SnapchatLinks(unittest.TestCase):
    def test_link_kinds(self):
        self.assertTrue(hx.is_snapchat_profile('https://www.snapchat.com/@mrbeast'))
        self.assertTrue(hx.is_snapchat_profile('https://www.snapchat.com/add/someone'))
        self.assertFalse(hx.is_snapchat_profile('https://www.snapchat.com/@a/spotlight/W7_x'))
        self.assertTrue(downloader.is_playlist_url('https://www.snapchat.com/@mrbeast'))
        self.assertEqual(hx.pick_ie_key('https://www.snapchat.com/t/abc'), 'HusnexaSnapchat')
        self.assertEqual(hx.pick_ie_key('https://cf-st.sc-cdn.net/d/abc.27.IRZXSOY'), 'HusnexaSnapchat')
        self.assertIsNone(hx.pick_ie_key('https://www.youtube.com/watch?v=x'))

    def test_watermarked_rendition_is_swapped(self):
        shared = 'https://bolt-gcdn.sc-cdn.net/y/QkiriG8D2AFACkzg56EVn.27.IRZXSOY?mo=abc&uc=46'
        self.assertEqual(hx.clean_rendition_url(shared),
                         'https://bolt-gcdn.sc-cdn.net/y/QkiriG8D2AFACkzg56EVn.1034.IRZXSOY')
        self.assertIsNone(hx.clean_rendition_url('https://cf-st.sc-cdn.net/d/abc.1034.IRZXSOY?mo=x'))
        self.assertIsNone(hx.clean_rendition_url('https://cf-st.sc-cdn.net/d/abc.1322.IRZXSOY?mo=x'))


@unittest.skipUnless(LIVE, 'needs --live (internet)')
class SnapchatLive(unittest.TestCase):
    SPOTLIGHT = 'https://www.snapchat.com/spotlight/W7_EDlXWTBiXAEEniNoMPwAAYYWtidGhudGZpAX1TKn0JAX1TKnXJAAAAAA'
    PROFILE = 'https://www.snapchat.com/@mrbeast'

    def test_spotlight_analyze(self):
        info = downloader.extract_video_info(self.SPOTLIGHT)
        self.assertEqual(info['platform'], 'Snapchat')
        self.assertTrue(info['title'])

    def test_profile_lists_videos(self):
        info = downloader.extract_bulk_or_playlist_info(self.PROFILE)
        self.assertEqual(info['type'], 'playlist')
        self.assertGreater(info['count'], 0)

    def _picked(self, url):
        ydl = hx.register(yt_dlp.YoutubeDL({'quiet': True, 'no_warnings': True}))
        return hx.extract(ydl, url, download=False)

    def test_trending_spotlight_uses_clean_copy(self):
        """Spotlight pages link the watermarked '.27' share copy; the app must take '.1034'."""
        info = self._picked('https://www.snapchat.com/spotlight')
        self.assertIn('.1034.IRZXSOY', info['url'])
        self.assertNotIn('mo=', info['url'])

    def test_profile_spotlight_items_use_clean_copy(self):
        info = downloader.extract_bulk_or_playlist_info(self.PROFILE)
        shared = [i for i in info['items'] if hx.snapchat_rendition(i['url']) in hx.WATERMARKED_RENDITIONS]
        if not shared:
            self.skipTest('this profile has no Spotlight share copies right now')
        self.assertIn('.1034.IRZXSOY', self._picked(shared[0]['url'])['url'])


@unittest.skipUnless(LIVE, 'needs --live (internet)')
class NetworkFallback(unittest.TestCase):
    """On connections whose IPv4 address YouTube flags as a bot, the IPv6 retry should still work.
    Only meaningful on a network that has IPv6 and a flagged IPv4 (skips otherwise)."""

    URL = 'https://www.youtube.com/watch?v=jNQXAC9IVRw'

    def test_bot_check_retries_over_ipv6(self):
        with downloader.ip_family(4):
            try:
                downloader.extract_video_info(self.URL)
                self.skipTest('IPv4 is not flagged on this connection')
            except Exception as e:
                if downloader.classify_error(e) != 'bot':
                    self.skipTest(f'IPv4 failed differently: {e}')
            downloader._ipv6_hosts.clear()
            info = downloader.with_cookie_fallback(
                self.URL, lambda source: downloader.extract_video_info(self.URL, cookie_browser=source), None, False)
        self.assertEqual(info['title'], 'Me at the zoo')
        self.assertIn('www.youtube.com', downloader._ipv6_hosts)


if __name__ == '__main__':
    unittest.main(verbosity=2)
