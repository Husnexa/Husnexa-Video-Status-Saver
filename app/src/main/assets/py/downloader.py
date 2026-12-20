import os
import sys
import re
import json
import time
import shutil
import threading
import contextlib
from datetime import datetime
from urllib.parse import urlparse, parse_qs
import imageio_ffmpeg
import yt_dlp
import husnexa_extractors

# Generic URL regex matching any web video / audio link
URL_REGEX = re.compile(r'https?://[^\s<>"]+')

# (platform label, hostnames matched exactly or as a parent domain)
PLATFORM_HOSTS = (
    ('YouTube', ('youtube.com', 'youtu.be')),
    ('X (Twitter)', ('twitter.com', 'x.com')),
    ('Facebook', ('facebook.com', 'fb.watch', 'fb.com')),
    ('Instagram', ('instagram.com',)),
    ('TikTok', ('tiktok.com',)),
    ('Reddit', ('reddit.com', 'redd.it')),
    ('Twitch', ('twitch.tv',)),
    ('SoundCloud', ('soundcloud.com',)),
    ('Vimeo', ('vimeo.com',)),
    ('Pinterest', ('pinterest.com', 'pin.it')),
    ('Dailymotion', ('dailymotion.com',)),
    ('Snapchat', ('snapchat.com',)),
)

COOKIE_BROWSERS = ('chrome', 'edge', 'brave', 'firefox', 'opera', 'chromium', 'vivaldi')

# Error kinds that a signed-in session can fix
COOKIE_KINDS = ('bot', 'age', 'members', 'private', 'login')

TRIED_COOKIES_HINT = (
    "The app tried your saved sign-ins and they didn't work. "
    "Sign in to the site in Firefox and try again, or import a cookies.txt file."
)

# (kind, message for the user, lowercase text that identifies it), checked in order
ERROR_RULES = (
    ('cookies', "Couldn't read that browser's cookies. Close the browser and try again, or import a cookies.txt file.",
     ('could not copy chrome cookie', 'failed to decrypt', 'cookies database', 'failed to load cookies')),
    ('bot', "This site is blocking your internet connection as a 'bot' for now. Switch between Wi-Fi and "
            "mobile data and try again, or sign in under Settings → Sign-in.",
     ('not a bot',)),
    ('age', "This video is age-restricted. Sign in to an adult account in your browser and try again.",
     ('confirm your age', 'age-restricted', 'age restricted', 'inappropriate for some users')),
    ('members', "This video is only for channel members or subscribers.",
     ('members-only', 'members only', 'join this channel', 'subscriber-only', 'subscribers only')),
    ('private', "This video is private. You need to be signed in to an account that can see it.",
     ('private video', 'video is private', 'content is private', 'account is private')),
    ('geo', "This video isn't available in your country.",
     ('available in your country', 'not available from your location', 'geo restriction', 'geo-restrict',
      'blocked it in your country')),
    ('rate', "This site is limiting requests right now. Wait a few minutes and try again.",
     ('too many requests', 'http error 429')),
    ('login', "This site needs you to be signed in. Sign in to it in your browser and try again.",
     ('sign in to', 'log in to', 'login required', 'you must log in', 'please log in', 'requires authentication',
      'use --cookies')),
    ('unavailable', "This video is unavailable. It may have been removed.",
     ('video unavailable', 'video is unavailable', 'has been removed', 'no longer available', 'does not exist', 'http error 404')),
    ('unsupported', "This link isn't supported. Check that it points to a video or audio page.",
     ('unsupported url',)),
    ('format', "That quality isn't available for this video. Choose another one.",
     ('requested format is not available',)),
    ('disk', "There isn't enough disk space. Free some space or choose another folder.",
     ('no space left', 'not enough space', 'errno 28')),
    ('network', "Couldn't reach the site. Check your internet connection and try again.",
     ('getaddrinfo', 'timed out', 'connection reset', 'connection was reset', 'recv failure', 'connection aborted',
      'network is unreachable', 'unable to download webpage', 'failed to resolve')),
)

# Cookie source that last worked for each site, kept until the app closes
_working_cookie_sources = {}

class FriendlyDownloadError(Exception):
    """A failed download or lookup whose message is ready to show to the user."""

def detect_platform(url):
    """Identify the source platform of a given URL for visual badging."""
    host = (urlparse(url.strip()).hostname or '').lower()
    for name, domains in PLATFORM_HOSTS:
        if any(host == d or host.endswith('.' + d) for d in domains):
            return name
    return 'Online Video'

def get_ffmpeg_path():
    """Locate ffmpeg executable from PyInstaller bundle, imageio-ffmpeg or system path."""
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        bundle_dir = getattr(sys, '_MEIPASS', exe_dir)
        for check_path in [
            bundle_dir,
            exe_dir,
            os.path.join(bundle_dir, 'imageio_ffmpeg', 'binaries'),
            os.path.join(exe_dir, 'imageio_ffmpeg', 'binaries'),
        ]:
            if os.path.isdir(check_path):
                for fname in os.listdir(check_path):
                    if fname.startswith('ffmpeg') and fname.endswith('.exe'):
                        return os.path.join(check_path, fname)
            f = os.path.join(check_path, 'ffmpeg.exe')
            if os.path.exists(f):
                return f

    try:
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return "ffmpeg"

def get_cookie_file():
    """Check if cookies.txt exists in appdata, app dir, or current dir."""
    candidates = []
    try:
        import updater
        candidates.append(os.path.join(updater.get_local_appdata_dir(), 'cookies.txt'))
    except Exception:
        pass
    base = os.environ.get('LOCALAPPDATA', os.path.expanduser('~\\AppData\\Local'))
    candidates.append(os.path.join(base, 'Husnexa', 'cookies.txt'))
    if getattr(sys, 'frozen', False):
        exe_dir = os.path.dirname(sys.executable)
        candidates.append(os.path.join(exe_dir, 'cookies.txt'))
    if '__file__' in globals():
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cookies.txt'))
        
    for path in candidates:
        if os.path.isfile(path) and os.path.getsize(path) > 0:
            return path
    return None

def get_cookie_opts(cookie_source=None):
    """Returns yt-dlp cookie options for a browser name or 'file'; anything else uses no cookies."""
    source = str(cookie_source or '').lower()
    if source in COOKIE_BROWSERS:
        return {'cookiesfrombrowser': (source,)}
    if source == 'file':
        cookie_path = get_cookie_file()
        if cookie_path:
            return {'cookiefile': cookie_path}
    return {}

def find_installed_browsers():
    """Returns the supported browsers that have a profile folder on this PC, in the order to try them."""
    local = os.environ.get('LOCALAPPDATA', '')
    roaming = os.environ.get('APPDATA', '')
    profile_dirs = (
        ('firefox', (roaming, 'Mozilla', 'Firefox', 'Profiles')),
        ('chrome', (local, 'Google', 'Chrome', 'User Data')),
        ('edge', (local, 'Microsoft', 'Edge', 'User Data')),
        ('brave', (local, 'BraveSoftware', 'Brave-Browser', 'User Data')),
        ('opera', (roaming, 'Opera Software', 'Opera Stable')),
        ('vivaldi', (local, 'Vivaldi', 'User Data')),
        ('chromium', (local, 'Chromium', 'User Data')),
    )
    return [name for name, parts in profile_dirs if parts[0] and os.path.isdir(os.path.join(*parts))]

def netscape_cookies(cookies, url):
    """Returns cookies.txt text for the cookies that belong to url's site."""
    host = (urlparse(url).hostname or '').lower()
    lines = ['# Netscape HTTP Cookie File']
    for cookie in cookies:
        domain = str(cookie.get('domain') or '').lower()
        bare = domain.lstrip('.')
        fields = [str(cookie.get(key) or '') for key in ('path', 'name', 'value')]
        if '.' not in bare or not (host == bare or host.endswith('.' + bare)):
            continue
        if not fields[1] or any(c in field for field in fields for c in '\t\r\n'):
            continue
        lines.append('\t'.join((
            domain, 'TRUE' if domain.startswith('.') else 'FALSE', fields[0] or '/',
            'TRUE' if cookie.get('secure') else 'FALSE', str(int(cookie.get('expirationDate') or 0)),
            fields[1], fields[2],
        )))
    return '\n'.join(lines) + '\n' if len(lines) > 1 else None

def cookie_attempts(chosen=None, auto=True, remembered=None, extension=False):
    """
    Lists the cookie sources to try in order. None means no cookies, 'file' means cookies.txt,
    and 'extension' means cookies supplied by the browser extension.
    """
    chosen = str(chosen or '').lower()
    preferred = chosen if chosen in COOKIE_BROWSERS or chosen == 'file' else None
    if not auto:
        return [preferred]
    # Firefox comes before cookies.txt and Chromium browsers because it has no cookie encryption.
    installed = find_installed_browsers()
    firefox = [b for b in installed if b == 'firefox']
    others = [b for b in installed if b != 'firefox']
    cookie_file = ['file'] if get_cookie_file() else []
    order = [remembered] if remembered else []
    order.append(None)
    if extension:
        order.append('extension')
    order += ([preferred] if preferred else []) + firefox + cookie_file + others
    return list(dict.fromkeys(order))

def classify_error(error):
    """Sorts a yt-dlp error into a kind from ERROR_RULES, or 'other'."""
    text = str(error).lower()
    if type(error).__name__ == 'CookieLoadError':
        return 'cookies'
    for kind, _, fragments in ERROR_RULES:
        if any(fragment in text for fragment in fragments):
            return kind
    return 'other'

def friendly_error(error, tried_cookies=False):
    """Turns a yt-dlp error into a message for the user."""
    kind = classify_error(error)
    for rule_kind, message, _ in ERROR_RULES:
        if rule_kind == kind:
            if tried_cookies and kind in COOKIE_KINDS:
                return f"{message.split('. ')[0].rstrip('.')}. {TRIED_COOKIES_HINT}"
            return message
    text = re.sub(r'^ERROR:\s*', '', str(error).strip())
    if not text:
        return "The download failed. Please try again."
    return text[:297] + '...' if len(text) > 300 else text

def cookie_source_label(source):
    labels = {'file': 'cookies.txt', 'extension': 'browser extension'}
    return labels.get(source, str(source).capitalize())

# ---- network: IPv6 fallback for "confirm you're not a bot"
#
# Many internet providers share one IPv4 address between lots of customers, and YouTube often
# blocks such addresses with "Sign in to confirm you're not a bot" while the same connection's
# IPv6 address works fine. When that happens the request is retried over IPv6, and sites that
# needed it keep using IPv6 until the app closes.
_net = threading.local()
_ipv6_hosts = set()


def network_opts():
    """yt-dlp options for the IP family chosen for the current thread (none = system default)."""
    family = getattr(_net, 'family', None)
    if family == 6:
        return {'source_address': '::'}
    if family == 4:
        return {'source_address': '0.0.0.0'}
    return {}


@contextlib.contextmanager
def ip_family(family):
    previous = getattr(_net, 'family', None)
    _net.family = family
    try:
        yield
    finally:
        _net.family = previous


def _run_with_network_retry(action, source, host):
    if host in _ipv6_hosts:
        with ip_family(6):
            return action(source)
    try:
        return action(source)
    except Exception as first:
        if classify_error(first) != 'bot' or getattr(_net, 'family', None) == 6:
            raise
        log_error(f"{host}: bot check over the default network, retrying over IPv6")
        try:
            with ip_family(6):
                result = action(source)
        except Exception as second:
            log_error(f"{host}: IPv6 retry failed too: {second}")
            raise first from None
        _ipv6_hosts.add(host)
        return result


def with_cookie_fallback(url, action, chosen=None, auto=True, on_retry=None, extension=False):
    """
    Runs action(cookie_source), moving to the next source when a site asks for a sign-in.
    Errors that cookies cannot help with stop straight away. Raises FriendlyDownloadError.
    """
    host = (urlparse(url).hostname or '').lower()
    attempts = cookie_attempts(chosen, auto, _working_cookie_sources.get(host), extension)
    failure = None
    tried_cookies = False
    for index, source in enumerate(attempts):
        if index and on_retry:
            on_retry(source)
        tried_cookies = tried_cookies or bool(source)
        try:
            result = _run_with_network_retry(action, source, host)
        except Exception as e:
            log_error(f"{host} [{source or 'no cookies'}] {e}")
            kind = classify_error(e)
            if kind != 'cookies' or failure is None:
                failure = e
            if kind != 'cookies' and kind not in COOKIE_KINDS:
                break
            continue
        if source == 'extension':
            pass  # Extension cookies are per-job, so there is nothing to reuse
        elif source:
            _working_cookie_sources[host] = source
        elif _working_cookie_sources.get(host):
            del _working_cookie_sources[host]
        return result
    raise FriendlyDownloadError(friendly_error(failure, tried_cookies)) from failure

def get_impersonate_args():
    """
    Returns options to impersonate a real Chrome browser TLS fingerprint
    if curl_cffi is available, bypassing Cloudflare anti-bot challenges (e.g. on Pixabay).
    """
    opts = {
        'extractor_args': {
            'generic': {
                'impersonate': ['chrome']
            }
        }
    }
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget
        opts['impersonate'] = ImpersonateTarget('chrome')
    except Exception:
        pass
    return opts

def find_js_runtimes():
    """Locates JavaScript runtimes for yt-dlp's YouTube solver: bundled deno, then installed ones."""
    runtimes = {}
    if getattr(sys, 'frozen', False):
        bundled = os.path.join(sys._MEIPASS, 'deno', 'bin', 'deno.exe')
        if os.path.isfile(bundled):
            runtimes['deno'] = {'path': bundled}
    if 'deno' not in runtimes:
        try:
            import deno
            runtimes['deno'] = {'path': deno.find_deno_bin()}
        except Exception:
            pass
    for name in ('deno', 'node', 'bun'):
        path = shutil.which(name)
        if path and name not in runtimes:
            runtimes[name] = {'path': path}
    return runtimes

def get_js_runtime_opts():
    """Returns yt-dlp options enabling every JavaScript runtime found on this machine."""
    runtimes = find_js_runtimes()
    return {'js_runtimes': runtimes} if runtimes else {}

def get_single_item_opts(url):
    """Keeps a link to one video on that video when it also carries a list=... parameter."""
    return {'noplaylist': True} if 'list' in parse_qs(urlparse(url).query) else {}

def format_bytes(num_bytes):
    """Formats raw byte count into clean human readable string (~XX MB or ~X.X GB)."""
    if not num_bytes or num_bytes <= 0:
        return None
    mb = num_bytes / (1024 * 1024)
    if mb < 1.0:
        return f"~{int(round(num_bytes / 1024))} KB"
    elif mb < 1024.0:
        return f"~{int(round(mb))} MB" if mb >= 10 else f"~{mb:.1f} MB"
    else:
        return f"~{mb / 1024.0:.2f} GB"

def format_duration(seconds):
    if not seconds:
        return "Unknown"
    try:
        seconds = int(seconds)
        mins, secs = divmod(seconds, 60)
        hours, mins = divmod(mins, 60)
        if hours > 0:
            return f"{hours}:{mins:02d}:{secs:02d}"
        return f"{mins}:{secs:02d}"
    except Exception:
        return "Unknown"

def parse_time_to_seconds(t_str):
    """Converts MM:SS, HH:MM:SS, or seconds string into float seconds."""
    if not t_str:
        return None
    s = str(t_str).strip()
    if not s:
        return None
    try:
        parts = s.split(":")
        if len(parts) == 1:
            return float(parts[0])
        elif len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        elif len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    except Exception:
        return None
    return None

def log_error(message):
    """Appends a diagnostic line to app.log in the app data folder (never raises)."""
    try:
        import updater
        appdata = updater.get_local_appdata_dir()
        os.makedirs(appdata, exist_ok=True)
        with open(os.path.join(appdata, "app.log"), "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat(timespec='seconds')}] {message}\n")
    except Exception:
        pass
    try:
        # Also on stderr: on Android this ends up in engine.log and the system log.
        print(f"[husnexa] {message}", file=sys.stderr, flush=True)
    except Exception:
        pass

def save_history(history):
    """Atomically writes history.json (up to 50 items) so a crash never corrupts it."""
    import updater
    appdata = updater.get_local_appdata_dir()
    os.makedirs(appdata, exist_ok=True)
    hfile = os.path.join(appdata, "history.json")
    tmp = hfile + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(history[:50], f, indent=2)
    os.replace(tmp, hfile)

def append_to_history(title, platform, media_type, quality, file_path, url=None, duration=None):
    """Appends completed download entry to history.json (up to 50 items)."""
    if not file_path or not os.path.isfile(file_path):
        return
    try:
        import updater
        appdata = updater.get_local_appdata_dir()
        os.makedirs(appdata, exist_ok=True)
        hfile = os.path.join(appdata, "history.json")
        history = []
        if os.path.isfile(hfile):
            try:
                with open(hfile, "r", encoding="utf-8") as f:
                    history = json.load(f)
            except Exception as e:
                log_error(f"history.json unreadable, starting fresh: {e}")
                history = []

        fsize = format_bytes(os.path.getsize(file_path)) if os.path.isfile(file_path) else ""
        if media_type == 'audio':
            fmt_label = str(quality)
        elif str(quality).isdigit():
            fmt_label = f"{quality}p MP4"
        else:
            fmt_label = "Best MP4"
        item = {
            "id": str(int(time.time() * 1000)),
            "title": title or os.path.basename(file_path),
            "platform": platform or "Video",
            "url": url or "",
            "file_path": file_path,
            "format": fmt_label,
            "duration": duration or "--",
            "thumbnail": "",
            "size": fsize or "",
            "timestamp": datetime.now().strftime("%I:%M %p")
        }
        # Deduplicate existing records by file_path
        history = [h for h in history if h.get("file_path") != file_path]
        history.insert(0, item)
        save_history(history)
    except Exception as e:
        log_error(f"append_to_history failed: {e}")

def is_playlist_url(url):
    """Check if URL points to a playlist or contains a playlist parameter."""
    parsed = urlparse(url)
    path = parsed.path.lower()
    if "/playlist" in path or "/sets/" in path:
        return True
    # A Snapchat profile link holds all of that user's public story/highlight videos.
    if husnexa_extractors.is_snapchat_profile(url):
        return True
    # A watch?v=... link with a list param is a single video; only bare list links are playlists.
    query = parse_qs(parsed.query)
    return "list" in query and "v" not in query

def extract_video_info(url, cookie_browser=None):
    """
    Extracts video details and sorted list of available resolutions
    from YouTube, X/Twitter, Facebook, Instagram, TikTok, Reddit, etc.
    """
    platform = detect_platform(url)
    
    ydl_opts = {
        'skip_download': True,
        'quiet': True,
        'no_warnings': True,
        'extract_flat': False,
        'socket_timeout': 15,
    }
    ydl_opts.update(get_impersonate_args())
    ydl_opts.update(network_opts())
    ydl_opts.update(get_cookie_opts(cookie_browser))
    ydl_opts.update(get_js_runtime_opts())
    ydl_opts.update(get_single_item_opts(url))

    with husnexa_extractors.register(yt_dlp.YoutubeDL(ydl_opts)) as ydl:
        info = husnexa_extractors.extract(ydl, url, download=False)
        
        if 'entries' in info:
            entries = list(info.get('entries', []))
            if not entries:
                raise ValueError("No video entries found in the provided URL.")
            info = entries[0]

        formats = info.get('formats', [])
        # Offer only qualities that exist without a watermark (TikTok/Douyin), when there are any.
        formats = [f for f in formats if not is_watermarked(f)] or formats
        resolution_map = {}
        h264_heights = set()
        duration = info.get('duration') or 0

        # Calculate best audio stream size to add to video-only DASH streams
        best_audio_size = 0
        for f in formats:
            if f.get('vcodec') == 'none' and f.get('acodec') != 'none':
                asize = f.get('filesize') or f.get('filesize_approx') or 0
                if asize > best_audio_size:
                    best_audio_size = asize

        for f in formats:
            height = f.get('height')
            vcodec = f.get('vcodec', 'none')
            # Ensure it has video
            if height and vcodec != 'none':
                fps = f.get('fps') or 30
                
                if height >= 2160:
                    prefix = "4K • "
                elif height >= 1440:
                    prefix = "2K • "
                elif height >= 1080:
                    prefix = "FHD • "
                elif height >= 720:
                    prefix = "HD • "
                else:
                    prefix = ""
                
                label = f"{prefix}{height}p"
                if fps and fps >= 50:
                    label += f" ({int(fps)}fps)"

                # Compute estimated file size
                fsize = f.get('filesize') or f.get('filesize_approx')
                if not fsize and duration and (f.get('tbr') or f.get('vbr')):
                    bitrate = f.get('tbr') or (f.get('vbr', 0) + (f.get('abr') or 128))
                    fsize = int((bitrate * 1000 / 8) * duration)
                elif fsize and f.get('acodec') == 'none' and best_audio_size > 0:
                    fsize += best_audio_size

                fsize_str = format_bytes(fsize) if fsize else None
                
                if str(vcodec).startswith(('avc', 'h264')):
                    h264_heights.add(height)
                if height not in resolution_map or (fps and fps > resolution_map[height]['fps']):
                    resolution_map[height] = {
                        'height': height,
                        'width': f.get('width'),
                        'fps': fps,
                        'label': label,
                        'format_id': f.get('format_id'),
                        'filesize_str': fsize_str
                    }
        
        # Fallback if formats list lacked individual heights but main info has height
        if not resolution_map and info.get('height'):
            h = info['height']
            fsize = info.get('filesize') or info.get('filesize_approx')
            if not fsize and info.get('url'):
                try:
                    import requests
                    head_res = requests.head(
                        info['url'],
                        timeout=(1.5, 2.0),
                        allow_redirects=True,
                        headers={'User-Agent': 'Mozilla/5.0'}
                    )
                    if head_res.status_code == 200 and head_res.headers.get('content-length'):
                        fsize = int(head_res.headers['content-length'])
                except Exception:
                    pass
            resolution_map[h] = {
                'height': h,
                'fps': 30,
                'label': f"{h}p (Source)",
                'format_id': 'best',
                'filesize_str': format_bytes(fsize) if fsize else None
            }

        sorted_heights = sorted(resolution_map.keys(), reverse=True)
        resolutions = [resolution_map[h] for h in sorted_heights]
        # Which qualities already come as H.264 (play everywhere) and which need converting.
        for r in resolutions:
            r['h264'] = r['height'] in h264_heights

        # Estimated audio sizes based on duration
        audio_mp3_size = format_bytes(int(40000 * duration)) if duration else None
        audio_m4a_size = format_bytes(int(16000 * duration)) if duration else None
        audio_wav_size = format_bytes(int(176400 * duration)) if duration else None

        return {
            'id': info.get('id'),
            'platform': platform,
            'title': info.get('title') or f"{platform} Video",
            'channel': info.get('uploader') or info.get('channel') or info.get('creator') or platform,
            'duration': format_duration(info.get('duration')),
            'thumbnail': info.get('thumbnail'),
            'resolutions': resolutions,
            'audio_mp3_size': audio_mp3_size,
            'audio_m4a_size': audio_m4a_size,
            'audio_wav_size': audio_wav_size,
            'webpage_url': info.get('webpage_url', url),
            # Some sites give a video without saying its size (e.g. Snapchat's clean copy), so
            # "no resolutions" must not be read as "audio only".
            # (an unknown codec counts as video; only an explicit 'none' means audio-only)
            'has_video': bool(resolutions) or any(
                f.get('vcodec') != 'none' for f in (formats or [info])),
        }

def extract_bulk_or_playlist_info(raw_text, cookie_browser=None):
    """
    Analyzes raw text containing a playlist link or multiple URLs across all supported platforms.
    """
    found_urls = URL_REGEX.findall(raw_text)
    if not found_urls:
        raise ValueError("No valid URLs found. Please check your links.")

    cookie_opts = get_cookie_opts(cookie_browser)

    # Check if single playlist URL
    if len(found_urls) == 1 and is_playlist_url(found_urls[0]):
        url = found_urls[0]
        platform = detect_platform(url)
        ydl_opts = {
            'extract_flat': 'in_playlist',
            'socket_timeout': 15,
            'quiet': True,
            'no_warnings': True,
            'skip_download': True,
        }
        ydl_opts.update(get_impersonate_args())
        ydl_opts.update(network_opts())
        ydl_opts.update(cookie_opts)

        with husnexa_extractors.register(yt_dlp.YoutubeDL(ydl_opts)) as ydl:
            info = husnexa_extractors.extract(ydl, url, download=False)
            raw_entries = list(info.get('entries', []))
            if not raw_entries:
                raise ValueError("Playlist / Set is empty or unavailable.")

            items = []
            for i, e in enumerate(raw_entries):
                if not e:
                    continue
                v_id = e.get('id')
                v_url = e.get('url') or e.get('webpage_url')
                if not (v_url and v_url.startswith('http')):
                    if platform == 'YouTube' and (v_id or v_url):
                        v_url = f"https://www.youtube.com/watch?v={v_id or v_url}"
                    else:
                        v_url = e.get('webpage_url') or None
                
                if v_url:
                    items.append({
                        'title': e.get('title') or f"{platform} Item {len(items)+1}",
                        'url': v_url,
                        'duration': format_duration(e.get('duration')),
                        'platform': platform
                    })

            return {
                'type': 'playlist',
                'platform': platform,
                'title': info.get('title') or f"{platform} Playlist",
                'count': len(items),
                'items': items
            }

    # Multi-URL bulk list across any platform
    items = []
    seen = set()
    for u in found_urls:
        clean_u = u.split('&list=')[0] if 'watch?v=' in u and '&list=' in u else u
        clean_u = clean_u.rstrip('.,;)')
        if clean_u not in seen:
            seen.add(clean_u)
            plat = detect_platform(clean_u)
            items.append({
                'title': f"Item {len(items) + 1} ({plat})",
                'url': clean_u,
                'duration': "Unknown",
                'platform': plat
            })

    return {
        'type': 'bulk',
        'platform': 'Multi-Platform',
        'title': f"Bulk Queue ({len(items)} items)",
        'count': len(items),
        'items': items
    }

NO_WATERMARK_FILTER = '[format_note!*=?watermark]'


def is_watermarked(fmt):
    """True for formats a site marks as carrying its watermark (yt-dlp notes them 'watermarked')."""
    return 'watermark' in str(fmt.get('format_note') or '').lower()


def without_watermark(selector):
    """Adds the no-watermark filter to every part of a yt-dlp format selector.

    'bestvideo+bestaudio/best' becomes 'bestvideo[..]+bestaudio[..]/best[..]/best'. The plain
    'best' at the end is only reached when a site offers nothing but a watermarked copy, so the
    download still works instead of failing.
    """
    alternatives = []
    for alt in selector.split('/'):
        alternatives.append('+'.join(part + NO_WATERMARK_FILTER for part in alt.split('+')))
    return '/'.join(alternatives) + '/best'


VIDEO_CONTAINERS = ('mp4', 'mkv')


def platform_folder_name(url, platform=None):
    """A safe folder name for a site, e.g. 'YouTube', 'X (Twitter)' -> 'X', 'Online Video' -> 'Other'."""
    name = (platform if isinstance(platform, str) and platform else detect_platform(url)).split(' (')[0]
    name = re.sub(r'[\\/:*?"<>|]+', '', name).strip()
    return 'Other' if not name or name in ('Online Video', 'Video', 'Multi-Platform') else name


def video_format_opts(quality_option, container='mp4'):
    """yt-dlp options that deliver the chosen resolution in full, as an MP4 (or MKV).

    Resolution decides first: 'best' takes the highest the site has; a number takes the
    highest at or below it. Earlier versions asked for MP4 streams only, so a 2K or 4K
    choice quietly became 1080p whenever the high resolutions were only offered as WebM.
    Now any codec is accepted and merged into an MP4 without re-encoding. Between streams
    of the same resolution, H.264 + AAC is preferred because every phone plays it.
    """
    # Sort by height (what the quality menu shows), not yt-dlp's 'res', which is the smaller
    # side and so treats a vertical 1080x1920 TikTok as "1080" rather than "1920".
    q = str(quality_option)
    height = f'height:{int(q)}' if q.isdigit() else 'height'
    return {
        'format': 'bv*+ba/b',
        'format_sort': [height, 'vcodec:h264', 'acodec:aac', 'ext:mp4:m4a'],
        'merge_output_format': container if container in VIDEO_CONTAINERS else 'mp4',
    }


# ---- "plays everywhere" MP4: H.264 video + AAC audio
#
# Sites often send their best quality as VP9 or AV1 (Facebook, YouTube 2K/4K). In an MP4 most
# phone galleries show such a file as "unknown format" and WhatsApp refuses to send it. With
# compatible=True a finished video that is not already H.264 + AAC/MP3 is converted, keeping
# the resolution the user chose.
PLAYABLE_VIDEO_CODECS = ('h264',)
PLAYABLE_AUDIO_CODECS = ('aac', 'mp3')


def probe_codecs(path, ffmpeg=None):
    """(video codec, audio codec, duration in seconds) of a media file, read from ffmpeg -i."""
    import subprocess
    try:
        out = subprocess.run([ffmpeg or get_ffmpeg_path(), '-hide_banner', '-i', path],
                             capture_output=True, text=True, errors='replace', timeout=60).stderr
    except Exception as e:
        log_error(f"probe failed for {path}: {e}")
        return None, None, 0.0
    v = re.search(r'Stream #\S+.*?: Video: (\w+)', out)
    a = re.search(r'Stream #\S+.*?: Audio: (\w+)', out)
    d = re.search(r'Duration: (\d+):(\d+):([\d.]+)', out)
    dur = int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3)) if d else 0.0
    return (v.group(1).lower() if v else None), (a.group(1).lower() if a else None), dur


def needs_compat_convert(path, ffmpeg=None):
    vcodec, acodec, _ = probe_codecs(path, ffmpeg)
    if vcodec is None:
        return False
    return vcodec not in PLAYABLE_VIDEO_CODECS or (acodec is not None and acodec not in PLAYABLE_AUDIO_CODECS)


def _video_size(path, ffmpeg):
    """((width, height), fps) of the first video stream, or ((0, 0), 30.0)."""
    import subprocess
    try:
        out = subprocess.run([ffmpeg, '-hide_banner', '-i', path], capture_output=True, text=True,
                             errors='replace', timeout=60).stderr
    except Exception:
        return (0, 0), 30.0
    m = re.search(r'Video: .*?(\d{2,5})x(\d{2,5})', out)
    f = re.search(r'([\d.]+) fps', out)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0), float(f.group(1)) if f else 30.0


def _run_ffmpeg(cmd, duration, progress_hook, cancel_event, tmp):
    """Runs one ffmpeg conversion with progress. Returns (ok, last stderr lines)."""
    import subprocess
    import threading as _t
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors='replace')
    err_tail = []

    def read_err():
        for line in proc.stderr:
            err_tail.append(line)
            del err_tail[:-60]

    _t.Thread(target=read_err, daemon=True).start()
    last = 0.0
    try:
        for line in proc.stdout:
            if cancel_event and cancel_event.is_set():
                proc.kill()
                raise yt_dlp.utils.DownloadCancelled("Download cancelled by user")
            if line.startswith('out_time_us=') and duration > 0 and progress_hook:
                try:
                    pct = min(99.0, int(line.split('=', 1)[1]) / 1e6 / duration * 100)
                except ValueError:
                    continue
                if pct - last >= 1:
                    last = pct
                    progress_hook({'status': 'converting', 'percent': pct})
        code = proc.wait()
    except BaseException:
        proc.kill()
        _remove_quietly(tmp)
        raise
    return code == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 0, ''.join(err_tail)[-2500:]


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


def make_compatible(path, ffmpeg=None, progress_hook=None, cancel_event=None):
    """Converts path in place to an MP4 with H.264 video and AAC audio, if it is not one already.

    Speed matters on phones, so the video is first encoded on the phone's own video chip
    (MediaCodec, many times faster than software). If that chip is missing or fails, the
    software encoder (libx264, superfast) takes over, so the download always ends with a
    playable file. Returns the path of the playable file. Raises DownloadCancelled when cancelled.
    """
    ffmpeg = ffmpeg or get_ffmpeg_path()
    vcodec, acodec, duration = probe_codecs(path, ffmpeg)
    if vcodec is None:
        return path
    video_ok = vcodec in PLAYABLE_VIDEO_CODECS
    audio_ok = acodec is None or acodec in PLAYABLE_AUDIO_CODECS
    base, ext = os.path.splitext(path)
    if video_ok and audio_ok and ext.lower() == '.mp4':
        return path
    tmp = base + '.converting.mp4'
    head = [ffmpeg, '-hide_banner', '-nostdin', '-y']
    inputs = ['-i', path, '-map', '0:v:0', '-map', '0:a:0?']
    tail = (['-c:a', 'copy'] if audio_ok else ['-c:a', 'aac', '-b:a', '160k'])
    tail += ['-movflags', '+faststart', '-progress', 'pipe:1', '-nostats', tmp]

    if video_ok:
        attempts = [('copy', head + inputs + ['-c:v', 'copy'] + tail)]
    else:
        (w, h), fps = _video_size(path, ffmpeg)
        # Bitrate for the hardware encoder (it has no quality setting): about what the site
        # used for this size, with a floor so small videos stay sharp.
        kbps = max(1500, min(20000, int(w * h * max(fps, 24) * 0.08 / 1000))) if w and h else 6000
        attempts = [
            ('phone chip', head + inputs + [
                '-c:v', 'h264_mediacodec', '-ndk_codec', '1', '-pix_fmt', 'nv12',
                '-b:v', f'{kbps}k', '-g', str(int(round(fps or 30)) * 2)] + tail),
            ('software', head + inputs + [
                '-c:v', 'libx264', '-preset', 'superfast', '-crf', '23', '-pix_fmt', 'yuv420p',
                '-profile:v', 'high', '-level', '4.1'] + tail),
        ]

    errors = []
    for name, cmd in attempts:
        log_error(f"converting to H.264/AAC ({vcodec}/{acodec}) with {name}: {os.path.basename(path)}")
        ok, err = _run_ffmpeg(cmd, duration, progress_hook, cancel_event, tmp)
        if ok and probe_codecs(tmp, ffmpeg)[0] in PLAYABLE_VIDEO_CODECS:
            log_error(f"conversion done with {name}")
            break
        _remove_quietly(tmp)
        errors.append(f"{name}: {err}")
        log_error(f"{name} could not convert, trying the next way: {err[-2500:]}")
    else:
        log_error("conversion failed: " + ' | '.join(errors)[-1500:])
        raise RuntimeError("Couldn't convert the video to a format every phone plays. Please try again.")

    final = base + '.mp4'
    os.replace(tmp, final)
    if os.path.abspath(final) != os.path.abspath(path):
        _remove_quietly(path)
    return final


def download_media(url, media_type, quality_option, output_path, progress_hook=None,
                   turbo_threads=8, cancel_event=None, pause_event=None,
                   clip_start=None, clip_end=None, embed_subtitles=False,
                   embed_metadata=False, cookie_browser=None, cookie_file=None,
                   container='mp4', platform_folder=False, compatible=False):
    """
    Downloads media across any supported site:
    - compatible: for MP4 video, convert to H.264 + AAC when the site sent another codec
    - media_type: 'video' or 'audio'
    - quality_option: height int (e.g. 1080), 'best', or 'MP3'/'M4A'/'WAV' for audio
    - turbo_threads: number of parallel fragment download threads (default 8x)
    - cancel_event: threading.Event to abort download
    - pause_event: threading.Event to pause/resume download
    - clip_start / clip_end: optional trim points (seconds or 'MM:SS')
    - embed_subtitles: embed subtitles (CC) if available
    - embed_metadata: embed metadata & thumbnail artwork
    - cookie_browser: browser name to extract cookies from
    - cookie_file: path to a cookies.txt to use for this download
    - container: 'mp4' or 'mkv' for videos
    - platform_folder: save into a subfolder named after the site (YouTube, TikTok, ...)
    """
    container = container if container in VIDEO_CONTAINERS else 'mp4'
    if platform_folder:
        output_path = os.path.join(output_path, platform_folder_name(url, platform_folder))
        os.makedirs(output_path, exist_ok=True)
    ffmpeg_exe = get_ffmpeg_path()
    outtmpl = os.path.join(output_path, '%(title).150B.%(ext)s')
    
    ydl_opts = {
        'outtmpl': outtmpl,
        'ffmpeg_location': ffmpeg_exe,
        'quiet': True,
        'no_warnings': True,
        'restrictfilenames': False,
        'windowsfilenames': True,
    }
    ydl_opts.update(get_impersonate_args())
    ydl_opts.update(network_opts())
    ydl_opts.update(get_cookie_opts(cookie_browser))
    if cookie_file:
        ydl_opts['cookiefile'] = cookie_file
    ydl_opts.update(get_js_runtime_opts())
    ydl_opts.update(get_single_item_opts(url))

    # Multi-threaded turbo speed acceleration
    if turbo_threads and turbo_threads > 1:
        ydl_opts.update({
            'concurrent_fragment_downloads': turbo_threads,
            'http_chunk_size': 10485760,  # 10 MB chunk size to prevent throttling
            'buffersize': 16384,          # 16 KB socket buffer
        })

    # Optional clip trimmer
    start_sec = parse_time_to_seconds(clip_start) if clip_start else None
    end_sec = parse_time_to_seconds(clip_end) if clip_end else None
    if start_sec is not None or end_sec is not None:
        s_val = start_sec if start_sec is not None else 0
        e_val = end_sec if end_sec is not None else float('inf')
        ydl_opts['download_ranges'] = yt_dlp.utils.download_range_func(None, [(s_val, e_val)])
        ydl_opts['force_keyframes_at_cuts'] = True

    # Subtitles (Closed Captions)
    if embed_subtitles and media_type == 'video':
        ydl_opts['writesubtitles'] = True
        ydl_opts['subtitleslangs'] = ['en', 'orig']
        ydl_opts.setdefault('postprocessors', []).append({
            'key': 'FFmpegEmbedSubtitle',
            'already_have_subtitle': False,
        })

    # Embed Metadata & Thumbnail
    if embed_metadata:
        ydl_opts.setdefault('postprocessors', []).extend([
            {'key': 'FFmpegMetadata', 'add_chapters': True, 'add_infojson': 'if_exists'},
            {'key': 'EmbedThumbnail', 'already_have_thumbnail': False},
        ])
        ydl_opts['writethumbnail'] = True

    downloaded_files = []
    postprocessed_files = []
    partial_files = set()   # every file name seen while downloading, for cleanup on cancel

    def internal_hook(d):
        for key in ('filename', 'tmpfilename'):
            if d.get(key):
                partial_files.add(d[key])
        if d.get('status') == 'finished':
            fn = d.get('filename')
            if fn and fn not in downloaded_files:
                downloaded_files.append(fn)
        if cancel_event and cancel_event.is_set():
            raise yt_dlp.utils.DownloadCancelled("Download cancelled by user")
        if pause_event:
            while not pause_event.is_set():
                if cancel_event and cancel_event.is_set():
                    raise yt_dlp.utils.DownloadCancelled("Download cancelled by user")
                time.sleep(0.15)
        if progress_hook:
            progress_hook(d)

    def pp_hook(d):
        if d.get('status') == 'finished':
            info_dict = d.get('info_dict', {})
            fp = info_dict.get('filepath') or d.get('filepath')
            if fp and fp not in postprocessed_files:
                postprocessed_files.append(fp)

    ydl_opts['progress_hooks'] = [internal_hook]
    ydl_opts['postprocessor_hooks'] = [pp_hook]

    q_upper = str(quality_option).upper()
    if media_type == 'audio':
        if q_upper == 'WAV':
            ydl_opts['format'] = 'bestaudio/best'
            audio_pp = {'key': 'FFmpegExtractAudio', 'preferredcodec': 'wav'}
        elif q_upper == 'M4A':
            ydl_opts['format'] = 'bestaudio[ext=m4a]/bestaudio/best'
            audio_pp = {'key': 'FFmpegExtractAudio', 'preferredcodec': 'm4a'}
        else:  # Default MP3 320 kbps
            ydl_opts['format'] = 'bestaudio/best'
            audio_pp = {'key': 'FFmpegExtractAudio', 'preferredcodec': 'mp3', 'preferredquality': '320'}
        # Audio extraction must run before metadata/thumbnail embedding.
        ydl_opts['postprocessors'] = [audio_pp] + ydl_opts.get('postprocessors', [])
    else:
        ydl_opts.update(video_format_opts(quality_option, container))
        if container == 'mkv':
            # A site that sends one ready file (nothing to merge) still ends up as MKV:
            # the streams are copied into the new container, not re-encoded.
            ydl_opts['postprocessors'] = ([{'key': 'FFmpegVideoRemuxer', 'preferedformat': 'mkv'}]
                                          + ydl_opts.get('postprocessors', []))

    # Never pick a watermarked copy (TikTok/Douyin offer one) while a clean one exists.
    ydl_opts['format'] = without_watermark(ydl_opts['format'])

    audio_ext = 'wav' if q_upper == 'WAV' else ('m4a' if q_upper == 'M4A' else 'mp3')
    final_ext = audio_ext if media_type == 'audio' else container
    final_file = None

    try:
        # Single-pass extract_info with download=True completely eliminates duplicate network requests
        with husnexa_extractors.register(yt_dlp.YoutubeDL(ydl_opts)) as ydl:
            info = husnexa_extractors.extract(ydl, url, download=True)
            if info and 'entries' in info:
                entries = [e for e in (info.get('entries') or []) if e]
                info = entries[0] if entries else info

            # yt-dlp records the true post-processed path here.
            for dl in reversed((info or {}).get('requested_downloads') or []):
                fp = dl.get('filepath')
                if fp and os.path.isfile(fp):
                    final_file = fp
                    break

            if not final_file and info:
                try:
                    candidate = ydl.prepare_filename(info)
                    base, _ = os.path.splitext(candidate)
                    for fp in (candidate, f"{base}.{final_ext}"):
                        if os.path.isfile(fp):
                            final_file = fp
                            break
                except Exception:
                    pass

        # Fallback to hook-tracked files
        if not final_file:
            for fp in reversed(postprocessed_files + downloaded_files):
                base, _ = os.path.splitext(fp)
                for cand in (fp, f"{base}.{final_ext}"):
                    if os.path.isfile(cand):
                        final_file = cand
                        break
                if final_file:
                    break

        if compatible and media_type == 'video' and container == 'mp4' and final_file:
            final_file = make_compatible(final_file, ffmpeg_exe, progress_hook, cancel_event)

        file_size = None
        if final_file:
            try:
                file_size = os.path.getsize(final_file)
            except OSError:
                pass
        return {
            "success": True,
            "file_path": os.path.abspath(final_file) if final_file else None,
            "file_size": file_size,
            "title": (info or {}).get('title')
        }
    except yt_dlp.utils.DownloadCancelled:
        _cleanup_partial_files(partial_files | set(downloaded_files))
        return {"cancelled": True}
    except Exception:
        if cancel_event and cancel_event.is_set():
            _cleanup_partial_files(partial_files | set(downloaded_files))
            return {"cancelled": True}
        raise

# yt-dlp stream files waiting to be merged, e.g. "Title.f401.mp4", "Title.f251-drc.webm", "Title.fhls-720p.mp4"
_FORMAT_PART_RE = re.compile(r"\.f(\d[\w-]*|hls-[\w-]+|dash-[\w-]+)\.[A-Za-z0-9]+$")


def _cleanup_partial_files(files):
    """Removes what a cancelled download leaves behind.

    That is .part/.ytdl files, fragment pieces, and finished single streams
    (like 'Title.f401.mp4') that were waiting to be merged. A finished, merged
    file is never touched.
    """
    import glob
    targets = set()
    for fp in files:
        if not fp:
            continue
        base = fp[:-5] if fp.endswith('.part') else fp
        targets.update({fp, base + '.part', base + '.ytdl', fp + '.ytdl'})
        targets.update(glob.glob(glob.escape(base) + '.part-Frag*'))
        targets.update(glob.glob(glob.escape(fp) + '-Frag*'))
    for path in targets:
        name = os.path.basename(path)
        removable = (name.endswith(('.part', '.ytdl')) or '.part-Frag' in name or '-Frag' in name
                     or _FORMAT_PART_RE.search(name))
        if not removable:
            continue
        try:
            if os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass

def download_bulk_queue(items, media_type, quality_option, output_path,
                        overall_hook=None, item_hook=None, cancel_event=None,
                        pause_event=None, turbo_threads=8, cookie_browser=None,
                        embed_subtitles=False, embed_metadata=False,
                        auto_cookies=True, on_cookie_retry=None,
                        container='mp4', platform_folder=False, compatible=False):
    """
    Sequentially downloads a batch of items from any mix of platforms with optional Turbo acceleration.
    """
    total = len(items)
    successful = 0
    failed = []

    for idx, item in enumerate(items):
        if cancel_event and cancel_event.is_set():
            if overall_hook:
                overall_hook(idx, total, "Download Cancelled by User", "cancelled")
            break

        title = item.get('title', f"Video {idx+1}")
        url = item.get('url')

        if overall_hook:
            overall_hook(idx + 1, total, title, "downloading")

        try:
            res = with_cookie_fallback(
                url,
                lambda source: download_media(
                    url=url,
                    media_type=media_type,
                    quality_option=quality_option,
                    output_path=output_path,
                    progress_hook=item_hook,
                    turbo_threads=turbo_threads,
                    cancel_event=cancel_event,
                    pause_event=pause_event,
                    embed_subtitles=embed_subtitles,
                    embed_metadata=embed_metadata,
                    cookie_browser=source,
                    container=container,
                    compatible=compatible,
                    # The list knows the real site even when the item link is a raw media file.
                    platform_folder=(item.get('platform') or True) if platform_folder else False,
                ),
                cookie_browser, auto_cookies, on_cookie_retry
            )
            if res and res.get('cancelled'):
                if overall_hook:
                    overall_hook(idx, total, "Download Cancelled by User", "cancelled")
                break
            successful += 1
            if overall_hook:
                overall_hook(idx + 1, total, title, "finished")

            # Append completed bulk download to history.json
            fp = res.get('file_path') if res else None
            if fp:
                append_to_history(
                    title=title,
                    platform=item.get('platform', 'Video'),
                    media_type=media_type,
                    quality=quality_option,
                    file_path=fp,
                    url=url,
                    duration=item.get('duration')
                )
        except Exception as e:
            if cancel_event and cancel_event.is_set():
                if overall_hook:
                    overall_hook(idx, total, "Download Cancelled by User", "cancelled")
                break
            failed.append((title, str(e)))
            if overall_hook:
                overall_hook(idx + 1, total, title, "error")

    if overall_hook and not (cancel_event and cancel_event.is_set()):
        overall_hook(total, total, f"Completed: {successful}/{total} successful", "finished")

    return {
        'total': total,
        'successful': successful,
        'failed': failed,
        'cancelled': bool(cancel_event and cancel_event.is_set())
    }
