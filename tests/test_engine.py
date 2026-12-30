"""Checks for the Python engine that runs inside the Android app (app/src/main/assets/py).

Run from the HusnexaAndroid folder:
    python -m pip install yt-dlp            (once)
    python tests/test_engine.py             offline checks (fast, no internet; needs ffmpeg on
                                            PATH or in HX_FFMPEG for the conversion checks)
    python tests/test_engine.py --live      also downloads from real Snapchat pages

The offline checks feed made-up format lists to the real yt-dlp format selector, so they
catch changes in yt-dlp's selection rules too. Run them after updating yt-dlp, editing
downloader.py, or before every release.
"""
import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'app', 'src', 'main', 'assets', 'py'))
os.environ.setdefault('HX_DATA_DIR', tempfile.mkdtemp())

import yt_dlp  # noqa: E402
import android_api  # noqa: E402
import download_queue  # noqa: E402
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


    def test_list_cap_uses_the_short_side(self):
        vertical = [tt('v576', 1024, False, -1), tt('v1080', 1920, False, -1), tt('v1440', 2560, False, -1)]
        self.assertEqual(pick(vertical, video_opts('1080p'), 'TikTok'), 'v1080')
        self.assertEqual(pick(YOUTUBE, video_opts('1080p')), '137+140')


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


FFMPEG = os.environ.get('HX_FFMPEG') or shutil.which('ffmpeg')


def make(path, *args):
    subprocess.run([FFMPEG, '-v', 'error', '-y', *args, path], check=True)


@unittest.skipUnless(FFMPEG, 'needs ffmpeg (on PATH or in HX_FFMPEG)')
class Converting(unittest.TestCase):
    """VP9/AV1 files become H.264 + AAC, and a video that can't be converted is still kept."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, 'v.mp4')

    def vp9(self, size='320x240', seconds=2, extra_filter=''):
        make(self.path, '-f', 'lavfi', '-i', f'testsrc2=s=640x480:r=25:d={seconds}', '-f', 'lavfi', '-i',
             f'sine=d={seconds}', '-vf', f'scale={size.replace("x", ":")},format=yuv420p{extra_filter}', '-c:v', 'libvpx-vp9',
             '-deadline', 'realtime', '-cpu-used', '8', '-c:a', 'libopus')

    def test_becomes_h264_aac(self):
        self.vp9()
        self.assertEqual(downloader.make_compatible(self.path, FFMPEG), self.path)
        info = downloader.probe_media(self.path, FFMPEG)
        self.assertEqual((info['vcodec'], info['acodec'], info['width']), ('h264', 'aac', 320))
        self.assertEqual(os.listdir(self.dir), ['v.mp4'])

    def test_odd_sizes(self):
        for size, wanted in (('321x240', (320, 240)), ('320x241', (320, 240)), ('321x241', (320, 240))):
            with self.subTest(size=size):
                self.vp9(size)
                downloader.make_compatible(self.path, FFMPEG)
                info = downloader.probe_media(self.path, FFMPEG)
                self.assertEqual((info['vcodec'], info['width'], info['height']), ('h264', *wanted))

    def test_keeps_subtitles_and_cover(self):
        srt, jpg, plain = (os.path.join(self.dir, n) for n in ('s.srt', 'c.jpg', 'p.mp4'))
        with open(srt, 'w') as f:
            f.write('1\n00:00:00,000 --> 00:00:01,000\nHello\n')
        make(jpg, '-f', 'lavfi', '-i', 'color=red:s=64x64:d=1', '-frames:v', '1')
        self.vp9()
        os.replace(self.path, plain)
        make(self.path, '-i', plain, '-i', srt, '-i', jpg, '-map', '0', '-map', '1', '-map', '2', '-c', 'copy',
             '-c:s', 'mov_text', '-disposition:v:1', 'attached_pic')
        downloader.make_compatible(self.path, FFMPEG)
        info = downloader.probe_media(self.path, FFMPEG)
        self.assertEqual((info['vcodec'], info['subtitles']), ('h264', 1))
        self.assertIsNotNone(info['cover'])

    def test_sound_with_cover_is_left_alone(self):
        jpg = os.path.join(self.dir, 'c.jpg')
        song = os.path.join(self.dir, 'song.m4a')
        make(jpg, '-f', 'lavfi', '-i', 'color=red:s=64x64:d=1', '-frames:v', '1')
        make(song, '-f', 'lavfi', '-i', 'sine=d=1', '-i', jpg, '-map', '0', '-map', '1', '-c:v', 'copy',
             '-disposition:v:0', 'attached_pic')
        self.assertEqual(downloader.make_compatible(song, FFMPEG), song)

    def test_hdr_is_kept(self):
        self.vp9('320x240', 1, ',setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc')
        self.assertTrue(downloader.probe_media(self.path, FFMPEG)['hdr'])
        before = os.path.getsize(self.path)
        with self.assertRaises(downloader.ConversionSkipped):
            downloader.make_compatible(self.path, FFMPEG)
        self.assertEqual(os.path.getsize(self.path), before)

    def test_short_result_is_refused(self):
        self.vp9('320x240', 6)
        short = os.path.join(self.dir, 'short.mp4')
        make(short, '-f', 'lavfi', '-i', 'testsrc2=s=320x240:d=2', '-f', 'lavfi', '-i', 'sine=d=6',
             '-c:v', 'libx264', '-c:a', 'aac')
        info = downloader.probe_media(self.path, FFMPEG)
        self.assertIn('too short', downloader._why_not_converted(self.path, short, FFMPEG, info, False) or '')

    def test_damaged_picture_is_refused(self):
        self.vp9()
        green = os.path.join(self.dir, 'green.mp4')
        make(green, '-f', 'lavfi', '-i', 'color=green:s=320x240:d=2', '-f', 'lavfi', '-i', 'sine=d=2',
             '-c:v', 'libx264', '-c:a', 'aac')
        info = downloader.probe_media(self.path, FFMPEG)
        self.assertEqual(downloader._why_not_converted(self.path, green, FFMPEG, info, True), 'the picture is damaged')


class SilentChild(unittest.TestCase):
    """A converter that prints nothing can still be cancelled, and is stopped when it hangs."""

    CMD = [sys.executable, '-c', 'import time; time.sleep(30)']

    def test_cancel(self):
        cancel = threading.Event()
        threading.Timer(0.5, cancel.set).start()
        start = time.monotonic()
        with self.assertRaises(yt_dlp.utils.DownloadCancelled):
            downloader._run_ffmpeg(self.CMD, 10, None, cancel, 'nothing')
        self.assertLess(time.monotonic() - start, 5)

    def test_hang(self):
        start = time.monotonic()
        ok, _ = downloader._run_ffmpeg(self.CMD, 10, None, None, 'nothing', None, stall_seconds=1)
        self.assertFalse(ok)
        self.assertLess(time.monotonic() - start, 6)


@unittest.skipUnless(FFMPEG, 'needs ffmpeg (on PATH or in HX_FFMPEG)')
class Saving(unittest.TestCase):
    """Real downloads from a small local web server."""

    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp()
        for folder, args in {
            'a': ('color=red:s=320x240:d=1', 'libx264'), 'b': ('testsrc2=s=640x480:d=2', 'libx264'),
            'vp9': ('testsrc2=s=320x240:d=2', 'libvpx-vp9'),
        }.items():
            os.makedirs(os.path.join(cls.root, folder))
            make(os.path.join(cls.root, folder, 'Same title.mp4'), '-f', 'lavfi', '-i', args[0], '-c:v', args[1],
                 '-pix_fmt', 'yuv420p', '-movflags', '+faststart')   # this server can't jump inside a file

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=cls.root))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.old_path, downloader.get_ffmpeg_path = downloader.get_ffmpeg_path, lambda: FFMPEG

    @classmethod
    def tearDownClass(cls):
        downloader.get_ffmpeg_path = cls.old_path
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.root, True)

    def setUp(self):
        self.out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.out, True)

    def url(self, folder):
        return f'http://127.0.0.1:{self.server.server_port}/{folder}/Same%20title.mp4'

    def get(self, folder, **options):
        return downloader.download_media(self.url(folder), 'video', 'best', self.out, compatible=True, **options)

    def test_same_title_gives_two_files(self):
        first, second = self.get('a'), self.get('b')
        self.assertEqual(sorted(os.listdir(self.out)), ['Same title (2).mp4', 'Same title.mp4'])
        self.assertNotEqual(first['file_size'], second['file_size'])
        self.assertEqual(second['file_size'], os.path.getsize(os.path.join(self.root, 'b', 'Same title.mp4')))

    def test_same_request_is_not_downloaded_twice(self):
        self.assertEqual(self.get('a')['file_path'], self.get('a')['file_path'])
        self.assertEqual(len(os.listdir(self.out)), 1)

    def test_failed_conversion_still_saves(self):
        real = downloader._run_ffmpeg
        downloader._run_ffmpeg = lambda *a, **k: (False, 'broken')
        try:
            result = self.get('vp9')
        finally:
            downloader._run_ffmpeg = real
        self.assertTrue(result['success'])
        self.assertTrue(result['note'])
        self.assertTrue(os.path.isfile(result['file_path']))

    def test_cancel_while_converting_leaves_nothing(self):
        cancel = threading.Event()

        def hook(d):
            if d.get('status') == 'finished':   # downloaded, the conversion comes next
                threading.Timer(0.0, cancel.set).start()

        self.assertEqual(self.get('vp9', progress_hook=hook, cancel_event=cancel), {'cancelled': True})
        self.assertEqual(os.listdir(self.out), [])

    def clip(self, **options):
        # Like in the app: FFmpeg isn't on the PATH, only its full path is known.
        path, os.environ['PATH'] = os.environ['PATH'], ''
        self.addCleanup(os.environ.__setitem__, 'PATH', path)
        return self.get('b', **options)

    def test_clip(self):
        seen = []
        result = self.clip(clip_start='0:00.5', clip_end='0:01.5', progress_hook=lambda d: seen.append(d['status']))
        self.assertAlmostEqual(downloader.probe_media(result['file_path'])['duration'], 1.0, delta=0.15)
        self.assertEqual(len(os.listdir(self.out)), 1)
        self.assertIsNone(downloader._clip.job)

    def test_pause_while_cutting(self):
        if not hasattr(downloader.signal, 'SIGSTOP'):
            self.skipTest('Windows cannot pause a process')
        pause = threading.Event()
        threading.Timer(2.5, pause.set).start()
        begin = time.monotonic()
        self.assertTrue(self.clip(clip_start='0:00', clip_end='0:02', pause_event=pause)['success'])
        self.assertGreater(time.monotonic() - begin, 2)

    def test_cancel_while_cutting(self):
        cancel = threading.Event()
        cancel_later = threading.Timer(0.5, cancel.set)
        self.addCleanup(cancel_later.cancel)
        cancel_later.start()
        begin = time.monotonic()
        # Input read at one tenth of real speed: without the cancel this takes 20 seconds.
        slow = downloader._prepare_clip

        def prepare(opts, *args):
            slow(opts, *args)
            opts['external_downloader_args']['ffmpeg_i'] = ['-readrate', '0.1']

        downloader._prepare_clip = prepare
        self.addCleanup(setattr, downloader, '_prepare_clip', slow)
        self.assertEqual(self.clip(clip_start='0:00', clip_end='0:02', cancel_event=cancel), {'cancelled': True})
        self.assertLess(time.monotonic() - begin, 8)
        self.assertEqual(os.listdir(self.out), [])

    def test_stale_conversions_are_removed(self):
        os.makedirs(os.path.join(self.out, 'YouTube'))
        for name in ('x.converting.mp4', os.path.join('YouTube', 'y.converting.mp4'), 'keep.mp4'):
            open(os.path.join(self.out, name), 'w').close()
        downloader.remove_stale_conversions(self.out)
        self.assertEqual(sorted(os.listdir(self.out)), ['YouTube', 'keep.mp4'])
        self.assertEqual(os.listdir(os.path.join(self.out, 'YouTube')), [])

    def test_single_download_is_in_the_history(self):
        api = android_api.AndroidApi(lambda message: None)
        api.download_single(self.url('b'), 'video', 'best', self.out, False,
                            info={'title': 'My video', 'format': '480p MP4', 'thumbnail': 'https://t.invalid/x.jpg'})
        item = api.get_history()[0]
        self.assertEqual((item['title'], item['format'], item['file_exists']), ('My video', '480p MP4', True))


class Queue(unittest.TestCase):
    def test_jobs_run_and_updates_are_grouped(self):
        updates = []
        queue = download_queue.DownloadQueue(lambda job: {'success': True}, updates.append)
        for n in range(60):
            queue.add(f'https://x.invalid/{n}', 'video', '1080p')
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (updates and updates[-1][-1]['status'] == 'done'):
            time.sleep(0.05)
        self.assertEqual({j['status'] for j in updates[-1]}, {'done'})
        self.assertLess(len(updates), 20)


class Messages(unittest.TestCase):
    def test_nothing_from_the_desktop_app(self):
        for kind, message, _ in downloader.ERROR_RULES:
            for word in ('Firefox', 'your browser', 'cookies.txt', 'another folder'):
                with self.subTest(kind=kind, word=word):
                    self.assertNotIn(word, message)
        self.assertNotIn('Firefox', downloader.TRIED_COOKIES_HINT)

    def test_storage_permission(self):
        error = PermissionError(13, 'Permission denied', '/storage/emulated/0/Download/Husnexa/x.part')
        self.assertIn('allow Storage', downloader.friendly_error(error))

    def test_logs_do_not_name_the_video(self):
        text = downloader.scrub('ERROR: [youtube] dQw4w9WgXcQ: failed https://www.youtube.com/watch?v=dQw4w9WgXcQ '
                                '/storage/emulated/0/Download/Husnexa/My secret [ab12].mp4')
        for word in ('dQw4w9WgXcQ', 'secret'):
            self.assertNotIn(word, text)
        self.assertIn('www.youtube.com', text)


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


class SnapchatProfile(unittest.TestCase):
    """Profiles on Snapchat's current pages, whose data comes in pieces of JSON rows."""

    CDN = 'https://cf-st.sc-cdn.net/d/'
    URL = 'https://www.snapchat.com/@someone'

    def _page(self, rows, videos=()):
        text = '\n'.join(f'{key}:{json.dumps(value)}' for key, value in rows.items()) + '\n'
        half = len(text) // 2
        pushes = ''.join(f'<script>self.__next_f.push([1,{json.dumps(part)}])</script>'
                         for part in (text[:half], text[half:]))
        listed = [{'@type': 'ProfilePage', 'mainEntity': {'name': 'Some One'}}]
        listed += [{'@type': 'VideoObject', 'contentUrl': url} for url in videos]
        return ''.join(f'<script type="application/ld+json">{json.dumps(x)}</script>' for x in listed) + pushes

    def _list(self, page):
        ie = hx.HusnexaSnapchatIE(yt_dlp.YoutubeDL({'quiet': True}))
        return ie._profile_page(page, self.URL)['entries']

    def test_story_highlights_and_spotlight(self):
        def snaps(*names):
            return {'kind': 'story', 'title': 'Trip "1"', 'sequence': {'items': [
                {'kind': 'image' if n.startswith('photo') else 'video', 'src': f'{self.CDN}{n}.1322.IRZXSOY?mo=a'}
                for n in names]}}
        spot = {'kind': 'spotlight', 'video': {'videoUrl': self.CDN + 'spotlight00.27.IRZXSOY?mo=a'}}
        again = {'kind': 'spotlight', 'video': {'videoUrl': self.CDN + 'highlight01.27.IRZXSOY?mo=a'}}
        entries = self._list(self._page({
            '1a': [['$', 'x', None, {'entry': {'playback': snaps('livestory01', 'photostory1')}}]],
            '2b': {'items': [
                {'tile': {'href': '/@Someone/spotlight/y'}, 'postedAtMs': '1753625462762', 'playback': spot},
                {'tile': {'contentType': 'story'}, 'playback': snaps('highlight01', 'highlight02')},
                {'tile': {'contentType': 'spotlight'}, 'playback': again},
                {'tile': {'contentType': 'story'}},
                {'tile': {'href': '/@else/spotlight/x'}, 'playback': {'video': {'videoUrl': self.CDN + 'otherperson.27.IRZXSOY'}}},
                {'tile': {'contentType': 'live_story'}, 'playback': '$1a:0:props:entry:playback'}]},
        }))
        self.assertEqual([e['title'] for e in entries], [
            'Some One · Story 1', 'Some One · Spotlight 2', 'Some One · Trip "1" 3', 'Some One · Trip "1" 4'])
        self.assertEqual(entries[1]['timestamp'], 1753625462)

    def test_falls_back_to_the_listed_videos(self):
        entries = self._list(self._page({'1': {}}, [self.CDN + 'listedvideo.27.IRZXSOY?mo=a']))
        self.assertEqual(len(entries), 1)

    def test_refused_link_is_not_called_a_network_problem(self):
        self.assertEqual(downloader.friendly_error(Exception('ERROR: [HusnexaSnapchat] ' + hx.REFUSED)), hx.REFUSED)

    def test_page_comes_from_the_phones_browser(self):
        """The engine asks Android for the page, once, and uses the answer."""
        page = self._page({'1': {}}, [self.CDN + 'listedvideo.27.IRZXSOY?mo=a'])
        asked, status = [], 200

        def android(message):
            if message.get('name') == 'open_page':
                asked.append(message['value']['url'])
                api.page_opened(message['value']['id'], status, self.URL, page)

        self.addCleanup(setattr, downloader, 'append_to_history', downloader.append_to_history)
        self.addCleanup(setattr, hx, 'open_page', hx.open_page)
        self.addCleanup(hx._pages.clear)
        api = android_api.AndroidApi(android)
        ie = hx.HusnexaSnapchatIE(yt_dlp.YoutubeDL({'quiet': True}))
        for _ in range(2):
            self.assertEqual(len(ie._real_extract(self.URL)['entries']), 1)
        self.assertEqual(asked, [self.URL])
        hx._pages.clear()
        status = 403
        with self.assertRaisesRegex(Exception, 'refused'):
            ie._real_extract(self.URL)

    def test_no_videos_says_so(self):
        with self.assertRaisesRegex(Exception, 'no public videos'):
            self._list(self._page({'1': {}}))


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


class QuickLinks(unittest.TestCase):
    """Reading a link once and quickly, with the full way as the safety net."""
    URL = 'https://www.youtube.com/watch?v=abc'

    def setUp(self):
        downloader._recent.clear()
        self.addCleanup(downloader._recent.clear)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.reads, self.downloads = [], []
        self.broken = {}
        test = self

        class FakeYdl(yt_dlp.YoutubeDL):
            def extract_info(self, url, download=True, **kw):
                quick = self.params.get('js_runtimes') == {}
                test.reads.append('quick' if quick else 'full')
                if quick and 'quick' in test.broken:
                    raise yt_dlp.utils.DownloadError(test.broken['quick'])
                info = test.info(quick)
                return test.save(self, info) if download else info

            def process_ie_result(self, info, download=True, **kw):
                test.downloads.append('kept')
                if 'once' in test.broken:
                    raise yt_dlp.utils.DownloadError(test.broken.pop('once'))
                if 'kept' in test.broken:
                    raise yt_dlp.utils.DownloadError(test.broken['kept'])
                return test.save(self, info)

        self.addCleanup(setattr, yt_dlp, 'YoutubeDL', yt_dlp.YoutubeDL)
        self.addCleanup(setattr, downloader, 'find_js_runtimes', downloader.find_js_runtimes)
        yt_dlp.YoutubeDL = FakeYdl
        downloader.find_js_runtimes = lambda: {'quickjs': {}}

    def info(self, quick):
        formats = YOUTUBE if not (quick and self.broken.get('few')) else YOUTUBE[:1]
        return {'id': 'abc', 'title': 'T', 'webpage_url': self.URL, 'extractor': 'youtube',
                'extractor_key': 'Youtube', 'formats': [dict(f) for f in formats]}

    def save(self, ydl, info):
        path = os.path.join(self.dir, 'T.mp4')
        with open(path, 'wb') as f:
            f.write(b'x')
        return dict(info, requested_downloads=[{'filepath': path}])

    def download(self, **kw):
        return downloader.download_media(self.URL, 'video', '1080', self.dir, **kw)

    def test_download_uses_what_analyze_read(self):
        self.assertTrue(downloader.extract_video_info(self.URL)['resolutions'])
        self.assertTrue(self.download()['success'])
        self.assertEqual((self.reads, self.downloads), (['quick'], ['kept']))

    def test_without_analyze_it_is_still_quick(self):
        self.assertTrue(self.download()['success'])
        self.assertEqual((self.reads, self.downloads), (['quick'], ['kept']))

    def test_dead_address_reads_the_link_again(self):
        downloader.extract_video_info(self.URL)
        self.broken['kept'] = 'unable to download video data: HTTP Error 403: Forbidden'
        self.assertTrue(self.download()['success'])
        self.assertEqual(self.reads, ['quick', 'quick', 'full'])   # once more quickly, then the full way
        self.assertEqual(self.downloads, ['kept', 'kept'])

    def test_refused_visitor_id_is_replaced(self):
        downloader._set_visitor_id('old')
        self.addCleanup(downloader._set_visitor_id, None)
        downloader.extract_video_info(self.URL)
        self.broken['once'] = 'unable to download video data: HTTP Error 403: Forbidden'
        self.assertTrue(self.download()['success'])
        self.assertEqual((self.reads, self.downloads), (['quick', 'quick'], ['kept', 'kept']))
        self.assertIsNone(downloader._visitor_id())

    def test_no_internet_is_reported_at_once(self):
        downloader.extract_video_info(self.URL)
        self.broken['kept'] = 'timed out'
        with self.assertRaises(yt_dlp.utils.DownloadError):
            self.download()
        self.assertEqual(self.reads, ['quick'])

    def test_quick_way_refused_or_incomplete(self):
        self.broken['quick'] = 'Sign in to confirm you are not a bot'
        self.assertTrue(downloader.extract_video_info(self.URL)['resolutions'])
        self.assertEqual(self.reads, ['quick', 'full'])
        self.assertTrue(downloader.extract_video_info(self.URL)['resolutions'])
        self.assertEqual(self.reads, ['quick', 'full'])   # the second time nothing is read
        self.reads.clear()
        downloader._recent.clear()
        self.broken = {'few': True}
        self.assertGreater(len(downloader.extract_video_info(self.URL)['resolutions']), 2)
        self.assertEqual(self.reads, ['quick', 'full'])

    def test_sign_in_and_subtitles_use_the_full_way(self):
        self.assertIsNone(downloader._quick_read(self.URL, {'js_runtimes': {'quickjs': {}}}, 'file'))
        downloader.extract_video_info(self.URL)
        self.download(embed_subtitles=True)
        self.assertEqual((self.reads, self.downloads), (['quick', 'full'], []))

    def test_old_details_and_lists_are_not_kept(self):
        downloader.extract_video_info(self.URL)
        self.assertIsNotNone(downloader._recall_link(self.URL, None))
        self.assertIsNone(downloader._recall_link(self.URL, 'file'))
        self.addCleanup(setattr, downloader, 'RECENT_SECONDS', downloader.RECENT_SECONDS)
        downloader.RECENT_SECONDS = -1
        self.assertIsNone(downloader._recall_link(self.URL, None))
        downloader._recent.clear()
        downloader._remember_link('u', None, None, {'entries': []})
        self.assertFalse(downloader._recent)

    def test_kept_visitor_id_is_tried_first_and_dropped_when_refused(self):
        downloader._set_visitor_id('abc')
        self.addCleanup(downloader._set_visitor_id, None)
        self.assertEqual(len(downloader._quick_attempts('YouTube')), 2)
        self.broken['quick'] = 'Sign in to confirm you are not a bot'
        downloader.extract_video_info(self.URL)
        self.assertEqual(self.reads, ['quick', 'quick', 'full'])
        self.assertIsNone(downloader._visitor_id())

    def test_copied_link_is_read_once(self):
        api, reads, answers = android_api.AndroidApi(lambda m: None), [], []
        self.addCleanup(setattr, downloader, 'extract_video_info', downloader.extract_video_info)
        go = threading.Event()

        def slow(url, cookie_browser=None):
            reads.append(url)
            go.wait(5)
            return {'title': 'T'}

        downloader.extract_video_info = slow
        threads = [threading.Thread(target=lambda w=w: answers.append(w(self.URL))) for w in (api.prepare_link, api.analyze_url)]
        for t in threads:
            t.start()
            time.sleep(0.2)
        go.set()
        for t in threads:
            t.join(5)
        self.assertEqual(len(reads), 1)
        self.assertIn({'title': 'T'}, answers)
        self.assertFalse(api.prepare_link('https://my-bank.example/secret')['success'])
        self.assertEqual(len(reads), 1)


class ReadyFiles(unittest.TestCase):
    X = [dict(v('hls-1080', 1080, 'mp4', 'avc1.640032', 1400), protocol='m3u8_native', filesize_approx=20 << 20),
         dict(a('hls-audio', 'mp4', 'aac', 128), protocol='m3u8_native'),
         dict(v('http-720', 720, 'mp4', None, 2176), acodec=None, protocol='https'),
         dict(v('http-1080', 1080, 'mp4', None, 10368), acodec=None, protocol='https')]

    def test_x_takes_the_ready_file_of_the_same_quality(self):
        self.assertEqual(pick(self.X, downloader.video_format_opts('1080', prefer_ready=True)), 'http-1080')
        self.assertEqual(pick(self.X, downloader.video_format_opts('720', prefer_ready=True)), 'http-720')
        self.assertEqual(pick(self.X, downloader.video_format_opts('1080')), 'hls-1080+hls-audio')

    def test_x_streams_are_read_for_sound_and_big_files(self):
        self.addCleanup(setattr, downloader, '_file_size', downloader._file_size)
        ready = {'formats': self.X[2:]}
        downloader._file_size = lambda f: 20 << 20
        self.assertFalse(downloader.needs_streams(ready, 'video', '1080'))
        self.assertTrue(downloader.needs_streams(ready, 'audio', 'mp3'))
        self.assertFalse(downloader.needs_streams({'formats': self.X}, 'audio', 'mp3'))
        downloader._file_size = lambda f: 141 << 20
        self.assertTrue(downloader.needs_streams(ready, 'video', '1080'))
        self.assertFalse(downloader.needs_streams({'formats': self.X}, 'video', '1080'))

    def test_x_menu_shows_every_ready_quality(self):
        files = [{'format_id': f'http-{h}', 'url': f'https://video.twimg.com/{h}.mp4', 'ext': 'mp4', 'height': h,
                  'width': h * 16 // 9, 'protocol': 'https', 'tbr': 10368} for h in (270, 720, 1080)]
        self.addCleanup(downloader._recent.clear)
        downloader._recent[('https://x.com/a/status/1', '', None)] = (time.monotonic(), json.dumps(
            {'id': '1', 'title': 'T', 'duration': 114, 'formats': files}), [])
        got = downloader.extract_video_info('https://x.com/a/status/1')
        self.assertEqual([(r['height'], r['h264'], r['filesize_str']) for r in got['resolutions']],
                         [(1080, True, None), (720, True, None), (270, True, None)])
        self.assertTrue(got['sizes_later'])

    def test_quality_is_never_lowered_for_a_ready_file(self):
        self.assertEqual(pick(self.X[:3], downloader.video_format_opts('best', prefer_ready=True)), 'hls-1080+hls-audio')

    def test_much_bigger_ready_file_is_refused(self):
        import urllib.request
        from unittest import mock
        for size, bigger in ((21 << 20, False), (141 << 20, True)):
            answer = mock.MagicMock()
            answer.__enter__.return_value.headers = {'Content-Length': str(size)}
            with mock.patch.object(urllib.request, 'urlopen', return_value=answer):
                self.assertEqual(downloader.ready_file_is_bigger({'formats': self.X}, '1080'), bigger)

    def test_fast_takes_facebooks_small_file(self):
        fb = [v('dash', 1080, 'mp4', 'vp09.00.40.08', 1872), a('sound', 'm4a', 'mp4a.40.29', 49),
              {'format_id': 'sd', 'url': 'https://x.invalid/sd', 'ext': 'mp4'},
              {'format_id': 'hd', 'url': 'https://x.invalid/hd', 'ext': 'mp4'}]
        self.assertEqual(pick(fb, video_opts('fast'), 'Facebook'), 'sd')
        self.assertEqual(pick(fb, video_opts('1080'), 'Facebook'), 'dash+sound')
        self.assertEqual(pick(fb[:2], video_opts('fast'), 'Facebook'), 'dash+sound')


class VimeoSignIn(unittest.TestCase):
    """yt-dlp needs a signed-in session for Vimeo, and knows one by the cookie the app saves."""

    def test_saved_cookie_counts_as_signed_in(self):
        from yt_dlp.extractor.vimeo import VimeoIE
        path = os.path.join(tempfile.mkdtemp(), 'cookies.txt')
        with open(path, 'w', encoding='utf-8') as f:   # the lines SignIn.kt writes
            f.write('# Netscape HTTP Cookie File\n.vimeo.com\tTRUE\t/\tTRUE\t4102444800\tvimeo\tabc\n')
        for opts, expected in (({}, False), ({'cookiefile': path}, True)):
            with yt_dlp.YoutubeDL({'quiet': True, **opts}) as ydl:
                self.assertEqual(VimeoIE(ydl)._is_logged_in, expected)

    def test_signed_out_message_points_to_sign_in(self):
        error = Exception('ERROR: [vimeo] 1: The web client only works when logged-in. Use --cookies for the login')
        self.assertEqual(downloader.classify_error(error), 'login')


class ThreadsPosts(unittest.TestCase):
    VIDEO = {'video_versions': [{'url': 'https://cdn.example/a.mp4'}, {'url': 'https://cdn.example/a.mp4'}],
             'original_width': 1080, 'original_height': 1920}

    def read(self, post, final='https://www.threads.com/@someone/post/CODE1?x=1'):
        page = '<script type="application/json">' + json.dumps({'data': [post]}) + '</script>'
        ydl = yt_dlp.YoutubeDL({'quiet': True, 'no_warnings': True})
        ie = hx.HusnexaThreadsIE(ydl)
        reply = type('Reply', (), {'url': final})()
        ie._download_webpage_handle = lambda *a, **k: (page, reply)
        return ie.extract('https://www.threads.com/share/abc')

    def message(self, *args):
        with self.assertRaises(Exception) as caught:
            self.read(*args)
        return downloader.friendly_error(Exception(f'ERROR: {caught.exception}'))

    def test_links(self):
        for url in ('https://www.threads.com/share/abc', 'https://threads.net/@a.b/post/C-1_x?xmt=1',
                    'https://www.threads.net/t/C1'):
            self.assertEqual(downloader.detect_platform(url), 'Threads')
            self.assertEqual(hx.pick_ie_key(url), 'HusnexaThreads')
            self.assertTrue(hx.HusnexaThreadsIE.suitable(url), url)
        self.assertIsNone(hx.pick_ie_key('https://notthreads.com/t/C1'))

    def test_one_video(self):
        info = self.read({'code': 'CODE1', 'media_type': 2, 'user': {'username': 'someone'},
                          'caption': {'text': 'A  sample\nclip'}, **self.VIDEO})
        self.assertEqual((info['title'], info['uploader']), ('A sample clip', 'someone'))
        self.assertEqual([f['url'] for f in info['formats']], ['https://cdn.example/a.mp4'])

    def test_real_sizes_and_the_full_quality(self):
        """The ready file's own size is shown, not the original's, and the original is offered too."""
        def part(kind, codec, extra):
            return (f'<AdaptationSet contentType="{kind}"><Representation id="{kind}1" mimeType="{kind}/mp4" '
                    f'codecs="{codec}" bandwidth="900000" {extra}><BaseURL>https://cdn.example/{kind}.mp4</BaseURL>'
                    '<SegmentBase indexRange="1-2"><Initialization range="0-1"/></SegmentBase>'
                    '</Representation></AdaptationSet>')
        manifest = ('<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT5S"><Period>'
                    + part('video', 'avc1.640028', 'width="1080" height="1920"') + part('audio', 'mp4a.40.2', '')
                    + '</Period></MPD>')
        video = dict(self.VIDEO, video_versions=[{'url': 'https://cdn.example/a.mp4', 'width': 720, 'height': 1280}])
        info = self.read({'code': 'CODE1', 'media_type': 2, 'video_dash_manifest': manifest, **video})
        self.assertEqual(sorted(f.get('height') or 0 for f in info['formats']), [0, 1280, 1920])
        for broken in ('', 'not xml', None):
            info = self.read({'code': 'CODE1', 'media_type': 2, 'video_dash_manifest': broken, **video})
            self.assertEqual([f['height'] for f in info['formats']], [1280])

    def test_several_and_quoted_videos(self):
        photo = {'image_versions2': {}}
        info = self.read({'code': 'CODE1', 'media_type': 8, 'carousel_media': [self.VIDEO, photo, self.VIDEO]})
        self.assertEqual([e['id'] for e in info['entries']], ['CODE1-1', 'CODE1-2'])
        for kind in ('quoted_post', 'reposted_post'):
            post = {'code': 'CODE1', 'media_type': 19, 'text_post_app_info': {'share_info': {kind: self.VIDEO}}}
            self.assertTrue(self.read(post)['formats'])

    def test_clear_messages(self):
        self.assertEqual(self.message({'code': 'CODE1', 'media_type': 19}), 'This Threads post has no video.')
        gone = 'This Threads post could not be read. It may be private or deleted.'
        self.assertEqual(self.message({'code': 'OTHER', 'media_type': 2, **self.VIDEO}), gone)
        self.assertEqual(self.message({}, 'https://www.threads.com/login'), gone)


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
