"""Site support that yt-dlp lacks or has broken, added to every YoutubeDL the app creates.

Snapchat: yt-dlp's own SnapchatSpotlight extractor stopped working when Snapchat moved its
pages off __NEXT_DATA__, and it never handled profile/story links or the newer
snapchat.com/@user/spotlight/<id> and snapchat.com/t/<code> share links.

Watermark: Snapchat's CDN keeps several renditions of each video, named <id>.<n>.IRZXSOY.
Spotlight pages link the ".27" rendition, a "SpotlightSharing" copy with the Snapchat logo
and @username burned in. The ".1034" rendition of the same video has no watermark (story and
highlight snaps use ".1322", also clean). So ".27" links are swapped for ".1034", checked
first, and the shared copy is only used when no clean one exists.

Threads: yt-dlp has no support for it. The post's page carries its video addresses.
"""
import json
import re
import time
from urllib.parse import urlparse

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.networking import HEADRequest
from yt_dlp.utils import ExtractorError, int_or_none, traverse_obj, url_or_none

# Renditions with the Snapchat logo + username burned in, and the clean one to use instead.
WATERMARKED_RENDITIONS = ('27',)
CLEAN_RENDITION = '1034'
_RENDITION_RE = re.compile(r'\.(\d+)\.IRZXSOY$')


def snapchat_rendition(url):
    m = _RENDITION_RE.search(urlparse(url).path)
    return m.group(1) if m else None


def clean_rendition_url(url):
    """The no-watermark rendition of a Snapchat media URL, or None if url is already clean."""
    if snapchat_rendition(url) not in WATERMARKED_RENDITIONS:
        return None
    base = url.split('?')[0]
    return _RENDITION_RE.sub(f'.{CLEAN_RENDITION}.IRZXSOY', base)

SNAPCHAT_HOST_RE = re.compile(r'(^|\.)snapchat\.com$')
# Snapchat's media CDN; its file names end in odd "extensions" like .IRZXSOY.
SNAPCHAT_CDN_RE = re.compile(r'(^|\.)sc-cdn\.net$')


# Snapchat serves its pages to browsers only, and not to very old ones (HTTP 403).
REFUSED = ("Snapchat refused to open this link on this phone. This is not a problem with your internet. "
           "Update “Android System WebView” in the Play Store, then try again.")


# Set by the Android app: opens a page in the phone's own browser and returns
# (HTTP status, final address, HTML), or None when that is not possible.
open_page = None
_PAGE_KEPT_S = 600
_pages = {}


def _browser_page(url):
    """The page as the phone's browser shows it. Kept for a while: a download follows its analysis."""
    if not open_page:
        return None
    now = time.monotonic()
    for old in [key for key, (when, _) in list(_pages.items()) if now - when > _PAGE_KEPT_S]:
        _pages.pop(old, None)
    if url not in _pages:
        page = open_page(url)
        if not page or page[0] != 200:
            return page
        _pages[url] = (now, page)
    return _pages[url][1]


def is_snapchat(url):
    return bool(SNAPCHAT_HOST_RE.search((urlparse(url).hostname or '').lower()))


def is_snapchat_media(url):
    return bool(SNAPCHAT_CDN_RE.search((urlparse(url).hostname or '').lower()))


def is_snapchat_profile(url):
    """A profile/story link (several snaps) rather than one Spotlight video."""
    if not is_snapchat(url):
        return False
    path = urlparse(url).path.lower()
    return '/spotlight/' not in path and bool(re.match(r'^/(@[^/]+|add/[^/]+)/?$', path))


class HusnexaSnapchatIE(InfoExtractor):
    IE_NAME = 'HusnexaSnapchat'
    IE_DESC = 'Snapchat Spotlight, stories and highlights (no watermark)'
    _VALID_URL = r'https?://(?:[a-z0-9-]+\.)*(?:snapchat\.com|sc-cdn\.net)/.+'

    def _real_extract(self, url):
        # A video file from a profile list: download it as an MP4 directly.
        if is_snapchat_media(url):
            video_id = self._generic_id(url)
            return {
                'id': video_id,
                'title': 'Snapchat video',
                'webpage_url': url,
                'formats': self._media_formats(url, video_id),
            }

        page = _browser_page(url)
        if page:
            status, final_url, webpage = page
        else:
            webpage, urlh = self._download_webpage_handle(
                url, 'snapchat', 'Downloading Snapchat page', expected_status=403)
            status, final_url = urlh.status, urlh.url
        if status == 403:
            raise ExtractorError(REFUSED, expected=True)
        path = urlparse(final_url).path

        # One Spotlight video: /spotlight/<id> or /@user/spotlight/<id>
        if '/spotlight/' in path:
            return self._spotlight(webpage, final_url)

        # A profile: its public story, saved highlights and Spotlight videos.
        data = self._search_nextjs_data(webpage, 'snapchat', fatal=False) or {}
        props = traverse_obj(data, ('props', 'pageProps')) or {}
        if props:
            return self._profile(props, final_url)
        if is_snapchat_profile(final_url):
            return self._profile_page(webpage, final_url)

        # Anything else with a single video on it (e.g. a story snap page).
        return self._spotlight(webpage, final_url)

    # ---------------------------------------------------------------- one video

    def _spotlight(self, webpage, url):
        video = None
        for raw in re.findall(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', webpage, re.S):
            try:
                ld = json.loads(raw)
            except ValueError:
                continue
            for item in ld if isinstance(ld, list) else [ld]:
                if isinstance(item, dict) and item.get('@type') == 'VideoObject' and url_or_none(item.get('contentUrl')):
                    video = item
                    break
            if video:
                break

        media_url = url_or_none(video and video.get('contentUrl')) or url_or_none(
            self._html_search_meta(('og:video:secure_url', 'og:video'), webpage, default=None))
        if not media_url:
            raise ExtractorError('This Snapchat link has no public video. It may be private or deleted.', expected=True)

        video = video or {}
        video_id = self._match_spotlight_id(url) or self._generic_id(media_url)
        creator = traverse_obj(video, ('creator', 'alternateName'), ('creator', 'name'))
        title = (video.get('name') or video.get('description') or self._og_search_title(webpage, default=None)
                 or (f'{creator} on Snapchat' if creator else 'Snapchat video'))
        return {
            'id': video_id,
            'title': title.strip(),
            'description': video.get('description'),
            'uploader': creator,
            'uploader_id': creator,
            'thumbnail': url_or_none(traverse_obj(video, ('thumbnailUrl', {str}), ('thumbnailUrl', 0)))
                         or self._og_search_thumbnail(webpage, default=None),
            'duration': self._iso_duration(video.get('duration')),
            'view_count': int_or_none(traverse_obj(video, ('interactionStatistic', 0, 'userInteractionCount'))),
            'webpage_url': url,
            'formats': self._media_formats(media_url, video_id,
                                           int_or_none(video.get('width')), int_or_none(video.get('height'))),
        }

    def _media_formats(self, media_url, video_id, width=None, height=None):
        """The clean rendition when the given one is the watermarked share copy and a clean one exists."""
        clean = clean_rendition_url(media_url)
        if clean:
            resp = self._request_webpage(HEADRequest(clean), video_id, 'Checking for a copy without watermark',
                                         fatal=False, errnote=False)
            if resp and 'video' in (resp.headers.get('Content-Type') or ''):
                # The clean rendition is smaller than the page says (480x854 vs 540x960), so
                # leave the size unknown rather than show a wrong one.
                return [{'format_id': 'clean', 'url': clean, 'ext': 'mp4', 'vcodec': 'h264', 'acodec': 'aac',
                         'format_note': 'original, no watermark'}]
            self.report_warning('No watermark-free copy of this Snapchat video exists; downloading the shared one')
        return [{
            'format_id': 'shared' if clean else 'original',
            'url': media_url, 'ext': 'mp4', 'vcodec': 'h264', 'acodec': 'aac',
            'width': width, 'height': height,
            'format_note': 'Snapchat share copy, watermarked' if clean else 'original, no watermark',
        }]

    @staticmethod
    def _match_spotlight_id(url):
        m = re.search(r'/spotlight/([\w-]+)', url)
        return m.group(1) if m else None

    @staticmethod
    def _generic_id(media_url):
        m = re.search(r'/([A-Za-z0-9_-]{10,})', urlparse(media_url).path)
        return m.group(1) if m else 'snap'

    @staticmethod
    def _iso_duration(value):
        m = re.match(r'^P(?:T)?(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?$', str(value or ''))
        if not m:
            return None
        h, mnt, s = m.groups()
        return int(h or 0) * 3600 + int(mnt or 0) * 60 + float(s or 0)

    # ---------------------------------------------------------------- profile

    @staticmethod
    def _page_rows(webpage):
        """The data in a page: rows of JSON, sent in pieces through self.__next_f.push([1,"..."])."""
        text = ''
        for piece in re.findall(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', webpage):
            try:
                text += json.loads(piece)
            except ValueError:
                continue
        rows, decoder = {}, json.JSONDecoder()
        for m in re.finditer(r'^([0-9a-f]+):(?=[\[{])', text, re.M):
            try:
                rows[m.group(1)] = decoder.raw_decode(text, m.end())[0]
            except ValueError:
                continue
        return rows

    @staticmethod
    def _follow(rows, value):
        """A value that points at another place in the page, like "$22:0:props:entry:playback"."""
        if not (isinstance(value, str) and re.match(r'^\$[0-9a-f]+(:|$)', value)):
            return value
        row, *path = value[1:].split(':')
        found = rows.get(row)
        for key in path:
            if isinstance(found, list):
                # A React element is ["$", type, key, props].
                index = 3 if key == 'props' else int_or_none(key)
                found = found[index] if index is not None and index < len(found) else None
            else:
                found = found.get(key) if isinstance(found, dict) else None
        return found

    def _profile_page(self, webpage, url):
        """A profile on Snapchat's current pages, which have no __NEXT_DATA__."""
        username = urlparse(url).path.strip('/').split('/')[-1].lstrip('@')
        display = username
        listed = []
        for raw in re.findall(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', webpage, re.S):
            try:
                ld = json.loads(raw)
            except ValueError:
                continue
            for item in ld if isinstance(ld, list) else [ld]:
                if not isinstance(item, dict):
                    continue
                if item.get('@type') == 'ProfilePage':
                    display = traverse_obj(item, ('mainEntity', 'name', {str})) or display
                elif item.get('@type') == 'VideoObject':
                    listed.append(('Spotlight', item.get('contentUrl'), None, None))

        rows = self._page_rows(webpage)
        snaps = []

        def walk(node):
            if isinstance(node, list):
                for child in node:
                    walk(child)
                return
            if not isinstance(node, dict):
                return
            tile = self._follow(rows, node.get('tile'))
            playback = self._follow(rows, node.get('playback'))
            if isinstance(tile, dict) and isinstance(playback, dict):
                # The page also shows videos of other people.
                owner = re.match(r'/@([^/]+)', str(tile.get('href') or ''))
                if owner and owner.group(1).lower() != username.lower():
                    return
                when = int_or_none(node.get('postedAtMs'), 1000)
                video = self._follow(rows, playback.get('video'))
                if isinstance(video, dict):
                    snaps.append(('Spotlight', video.get('videoUrl'), video.get('posterUrl'), when))
                group = 'Story' if tile.get('contentType') == 'live_story' else str(playback.get('title') or 'Highlight')
                sequence = self._follow(rows, playback.get('sequence'))
                items = self._follow(rows, sequence.get('items')) if isinstance(sequence, dict) else None
                for item in items if isinstance(items, list) else []:
                    item = self._follow(rows, item)
                    if isinstance(item, dict) and item.get('kind') == 'video':
                        snaps.append((group, item.get('src'), item.get('posterSrc'), when))
                return
            for child in node.values():
                walk(child)

        for row in rows.values():
            walk(row)
        # The story first: it is gone after 24 hours.
        snaps.sort(key=lambda snap: snap[0] != 'Story')
        return self._profile_result(username, display, snaps or listed)

    def _profile(self, props, url):
        username = (traverse_obj(props, ('userProfile', 'publicProfileInfo', 'username'),
                                 ('userProfile', 'userInfo', 'username'), get_all=False)
                    or urlparse(url).path.strip('/').lstrip('@').split('/')[-1])
        display = traverse_obj(props, ('userProfile', 'publicProfileInfo', 'title'),
                               ('userProfile', 'userInfo', 'displayName'), get_all=False) or username

        groups = []
        story = traverse_obj(props, ('story', 'snapList')) or []
        if story:
            groups.append(('Story', story))
        for i, hl in enumerate(props.get('curatedHighlights') or []):
            name = traverse_obj(hl, ('storyTitle', 'value'), 'storyTitle', get_all=False)
            groups.append((name if isinstance(name, str) and name else f'Highlight {i + 1}', hl.get('snapList') or []))
        for hl in props.get('spotlightHighlights') or []:
            groups.append(('Spotlight', hl.get('snapList') or []))

        snaps = [(
            group, traverse_obj(snap, ('snapUrls', 'mediaUrl')),
            traverse_obj(snap, ('snapUrls', 'mediaPreviewUrl', 'value')),
            int_or_none(traverse_obj(snap, ('timestampInSec', 'value'))),
        ) for group, items in groups for snap in items if snap.get('snapMediaType') == 1]  # 1 = video, 0 = photo
        return self._profile_result(username, display, snaps)

    def _profile_result(self, username, display, snaps):
        """The playlist for (group, video link, picture link, time) of each video, each video once."""
        entries, seen = [], set()
        for group, media_url, picture, when in snaps:
            media_url = url_or_none(media_url)
            video_id = media_url and self._generic_id(media_url)
            if not media_url or video_id in seen:
                continue
            seen.add(video_id)
            entries.append({
                'id': f'{username}-{video_id}',
                'title': f'{display} · {group} {len(entries) + 1}',
                'url': media_url,
                'ext': 'mp4',
                'thumbnail': url_or_none(picture),
                'timestamp': when,
                'uploader': display,
                'format_note': 'original, no watermark',
            })
        if not entries:
            raise ExtractorError(
                f'{display} has no public videos on Snapchat right now. Stories disappear after 24 hours.',
                expected=True)
        return self.playlist_result(entries, username, f'{display} on Snapchat')


def is_threads(url):
    host = (urlparse(url).hostname or '').lower()
    return host in ('threads.com', 'threads.net', 'www.threads.com', 'www.threads.net')


class HusnexaThreadsIE(InfoExtractor):
    IE_NAME = 'HusnexaThreads'
    IE_DESC = 'Videos in public Threads posts'
    _VALID_URL = r'https?://(?:www\.)?threads\.(?:com|net)/(?:share|t|@[^/?#]+/post)/(?P<id>[\w-]+)'

    def _real_extract(self, url):
        webpage, urlh = self._download_webpage_handle(url, self._match_id(url), 'Downloading Threads page')
        # A share link leads to the post's own address, which carries its code.
        code = self._search_regex(r'/(?:post|t)/([\w-]+)', urlh.url, 'post code', default=None)
        post = code and self._find_post(webpage, code)
        if not post:
            raise ExtractorError('This Threads post could not be read. It may be private or deleted.', expected=True)

        app = post.get('text_post_app_info') or {}
        # A post without its own video may show one it links, quotes or reposts.
        for source in (post, app.get('linked_inline_media'), traverse_obj(app, ('share_info', 'quoted_post')),
                       traverse_obj(app, ('share_info', 'reposted_post'))):
            videos = [item for item in (source or {}).get('carousel_media') or [source or {}]
                      if item.get('video_versions')]
            if videos:
                break
        else:
            raise ExtractorError('This Threads post has no video.', expected=True)

        user = traverse_obj(post, ('user', 'username'))
        caption = ' '.join((traverse_obj(post, ('caption', 'text')) or '').split())
        title = caption[:80] or f'Threads video by {user or "unknown"}'
        entries = []
        for number, item in enumerate(videos, 1):
            formats = {}
            for version in item['video_versions']:
                address = url_or_none(version.get('url'))
                if address and address not in formats:
                    formats[address] = {
                        'format_id': str(len(formats)),
                        'url': address,
                        'ext': 'mp4',
                        'width': int_or_none(version.get('width') or item.get('original_width')),
                        'height': int_or_none(version.get('height') or item.get('original_height')),
                    }
            formats = list(formats.values())
            # The ready file is often smaller than the original; the full sizes come as picture and sound apart.
            manifest = item.get('video_dash_manifest') and self._parse_xml(
                item['video_dash_manifest'], code, fatal=False)
            if manifest is not None and len(manifest):
                formats.extend(self._parse_mpd_formats(manifest, mpd_id='dash'))
            entries.append({
                'id': f'{code}-{number}' if len(videos) > 1 else code,
                'title': f'{title} ({number})' if len(videos) > 1 else title,
                'uploader': user,
                'channel': user,
                'timestamp': post.get('taken_at'),
                'thumbnail': url_or_none(traverse_obj(item, ('image_versions2', 'candidates', 0, 'url'))),
                'webpage_url': urlh.url.split('?')[0],
                'formats': formats,
            })
        if len(entries) == 1:
            return entries[0]
        return self.playlist_result(entries, code, title)

    def _find_post(self, webpage, code):
        def walk(node):
            if isinstance(node, dict):
                if node.get('code') == code and 'media_type' in node:
                    return node
                node = node.values()
            elif not isinstance(node, list):
                return None
            return next(filter(None, map(walk, node)), None)

        for raw in re.findall(r'<script type="application/json"[^>]*>(.*?)</script>', webpage, re.S):
            if code in raw:
                try:
                    post = walk(json.loads(raw))
                except ValueError:
                    continue
                if post:
                    return post
        return None


EXTRACTORS = (HusnexaSnapchatIE, HusnexaThreadsIE)


def pick_ie_key(url):
    """The extractor key to force for url, or None to let yt-dlp choose."""
    if is_threads(url):
        return HusnexaThreadsIE.ie_key()
    return HusnexaSnapchatIE.ie_key() if is_snapchat(url) or is_snapchat_media(url) else None


def register(ydl):
    for ie in EXTRACTORS:
        if ie.ie_key() not in ydl._ies:
            ydl.add_info_extractor(ie())
    return ydl


def extract(ydl, url, download):
    """ydl.extract_info with our extractors first and yt-dlp's own as the fallback.

    Sites change their pages. When ours breaks, yt-dlp's extractor (which updates itself)
    may already handle the new page, and the other way round, so neither change takes the
    feature down on its own.
    """
    ie_key = pick_ie_key(url)
    if not ie_key:
        return ydl.extract_info(url, download=download)
    try:
        return ydl.extract_info(url, download=download, ie_key=ie_key)
    except Exception as ours:
        if is_snapchat_media(url):
            raise
        try:
            return ydl.extract_info(url, download=download)
        except Exception:
            raise ours from None
