"""Site support that yt-dlp lacks or has broken, added to every YoutubeDL the app creates.

Snapchat: yt-dlp's own SnapchatSpotlight extractor stopped working when Snapchat moved its
pages off __NEXT_DATA__, and it never handled profile/story links or the newer
snapchat.com/@user/spotlight/<id> and snapchat.com/t/<code> share links.

Watermark: Snapchat's CDN keeps several renditions of each video, named <id>.<n>.IRZXSOY.
Spotlight pages link the ".27" rendition, a "SpotlightSharing" copy with the Snapchat logo
and @username burned in. The ".1034" rendition of the same video has no watermark (story and
highlight snaps use ".1322", also clean). So ".27" links are swapped for ".1034", checked
first, and the shared copy is only used when no clean one exists.
"""
import json
import re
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

        webpage, urlh = self._download_webpage_handle(url, 'snapchat', 'Downloading Snapchat page')
        final_url = urlh.url
        path = urlparse(final_url).path

        # One Spotlight video: /spotlight/<id> or /@user/spotlight/<id>
        if '/spotlight/' in path:
            return self._spotlight(webpage, final_url)

        # A profile: its public story, saved highlights and Spotlight videos.
        data = self._search_nextjs_data(webpage, 'snapchat', fatal=False) or {}
        props = traverse_obj(data, ('props', 'pageProps')) or {}
        if props:
            return self._profile(props, final_url)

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

        entries, seen = [], set()
        for group, snaps in groups:
            for snap in snaps:
                if snap.get('snapMediaType') != 1:  # 1 = video, 0 = photo
                    continue
                media_url = url_or_none(traverse_obj(snap, ('snapUrls', 'mediaUrl')))
                if not media_url or media_url in seen:
                    continue
                seen.add(media_url)
                n = len(entries) + 1
                entries.append({
                    'id': f'{username}-{self._generic_id(media_url)}',
                    'title': f'{display} · {group} {n}',
                    'url': media_url,
                    'ext': 'mp4',
                    'thumbnail': url_or_none(traverse_obj(snap, ('snapUrls', 'mediaPreviewUrl', 'value'))),
                    'timestamp': int_or_none(traverse_obj(snap, ('timestampInSec', 'value'))),
                    'uploader': display,
                    'format_note': 'original, no watermark',
                })
        if not entries:
            raise ExtractorError(
                f'{display} has no public videos on Snapchat right now. Stories disappear after 24 hours.',
                expected=True)
        return self.playlist_result(entries, username, f'{display} on Snapchat')


EXTRACTORS = (HusnexaSnapchatIE,)


def pick_ie_key(url):
    """The extractor key to force for url, or None to let yt-dlp choose."""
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
