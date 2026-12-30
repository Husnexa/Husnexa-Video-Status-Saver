import os
import sys
import re
import json
import time
import shutil
import signal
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
    ('Threads', ('threads.com', 'threads.net')),
)

COOKIE_BROWSERS = ('chrome', 'edge', 'brave', 'firefox', 'opera', 'chromium', 'vivaldi')

# Error kinds that a signed-in session can fix
COOKIE_KINDS = ('bot', 'age', 'members', 'private', 'login')

TRIED_COOKIES_HINT = (
    "The app tried your saved sign-in and it didn't work. "
    "Sign in again under Settings → Sign-in."
)

# (kind, message for the user, lowercase text that identifies it), checked in order
ERROR_RULES = (
    ('cookies', "Couldn't use the saved sign-in. Sign in again under Settings → Sign-in.",
     ('could not copy chrome cookie', 'failed to decrypt', 'cookies database', 'failed to load cookies')),
    ('bot', "This site is blocking your internet connection as a 'bot' for now. Switch between Wi-Fi and "
            "mobile data and try again, or sign in under Settings → Sign-in.",
     ('not a bot',)),
    ('age', "This video is age-restricted. Sign in to an adult account under Settings → Sign-in and try again.",
     ('confirm your age', 'age-restricted', 'age restricted', 'inappropriate for some users')),
    ('members', "This video is only for channel members or subscribers.",
     ('members-only', 'members only', 'join this channel', 'subscriber-only', 'subscribers only')),
    ('private', "This video is private. Sign in under Settings → Sign-in with an account that can see it.",
     ('private video', 'video is private', 'content is private', 'account is private')),
    ('geo', "This video isn't available in your country.",
     ('available in your country', 'not available from your location', 'geo restriction', 'geo-restrict',
      'blocked it in your country')),
    ('rate', "This site is limiting requests right now. Wait a few minutes and try again.",
     ('too many requests', 'http error 429')),
    ('login', "This site needs you to be signed in. Sign in under Settings → Sign-in and try again.",
     ('sign in to', 'log in to', 'login required', 'you must log in', 'please log in', 'requires authentication',
      'use --cookies')),
    ('unavailable', "This video is unavailable. It may have been removed.",
     ('video unavailable', 'video is unavailable', 'has been removed', 'no longer available', 'does not exist', 'http error 404')),
    ('unsupported', "This link isn't supported. Check that it points to a video or audio page.",
     ('unsupported url',)),
    ('format', "That quality isn't available for this video. Choose another one.",
     ('requested format is not available',)),
    ('disk', "There isn't enough free space on the phone. Delete some files and try again.",
     ('no space left', 'not enough space', 'errno 28')),
    ('permission', "Husnexa isn't allowed to save files. In the phone's Settings → Apps → Husnexa Saver → "
                   "Permissions, allow Storage and try again.",
     ('permission denied', 'errno 13', 'operation not permitted')),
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
    text = re.sub(r'^(ERROR:\s*)?(\[Husnexa(Snapchat|Threads)\]\s*([\w-]+: )?)?', '', str(error).strip())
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

MAX_LOG_BYTES = 256 * 1024


def scrub(message):
    """Removes what would show which video someone downloaded: links, video ids and file names."""
    text = re.sub(r'(https?://[^\s/?#"\'<>]+)[^\s"\'<>]*', r'\1/…', str(message))
    text = re.sub(r'(\[[\w:+-]+\]) [^\s:]+:', r'\1 …:', text)
    return re.sub(r'(?:/storage|/sdcard|/data)/[^\n]*?\.(?:mp4|mkv|webm|m4a|mp3|wav|part|jpg|png|vtt)\b', '<file>', text)


def log_error(message):
    """Appends a diagnostic line to app.log in the app data folder (never raises)."""
    message = scrub(message)
    try:
        import updater
        appdata = updater.get_local_appdata_dir()
        os.makedirs(appdata, exist_ok=True)
        log = os.path.join(appdata, "app.log")
        if os.path.isfile(log) and os.path.getsize(log) > MAX_LOG_BYTES:
            os.replace(log, log + ".old")
        with open(log, "a", encoding="utf-8") as f:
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

def append_to_history(title, platform, media_type, quality, file_path, url=None, duration=None,
                      thumbnail="", container="mp4", format_label=None):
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

        fsize = (format_bytes(os.path.getsize(file_path)) or '').lstrip('~') if os.path.isfile(file_path) else ""
        if media_type == 'audio':
            fmt_label = str(quality)
        else:
            size = str(quality).rstrip('p')
            fmt_label = f"{size + 'p' if size.isdigit() else 'Best'} {str(container).upper()}"
        item = {
            "id": str(int(time.time() * 1000)),
            "title": title or os.path.basename(file_path),
            "platform": platform or "Video",
            "url": url or "",
            "file_path": file_path,
            "format": format_label or fmt_label,
            "duration": duration or "--",
            "thumbnail": thumbnail or "",
            "size": fsize or "",
            "ts": int(time.time() * 1000),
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

# ---- reading a link quickly, and only once
#
# yt-dlp normally solves YouTube's player puzzle in JavaScript, which takes a phone 7 seconds or
# more. Without a JavaScript runtime yt-dlp uses its own clients that need no puzzle and give the
# same qualities, so that is tried first; anything unusual is read again the full way.
# YouTube's visitor id and X's guest token are kept too, so a link needs one request, not three.
#
# What "Analyze" read is kept for a while, so "Download" starts at once instead of reading the
# link again. The addresses in it expire: when one no longer works, the link is read afresh.
RECENT_SECONDS = 30 * 60
RECENT_MAX = 8
_recent = {}
_recent_lock = threading.Lock()


def _recent_key(url, cookie_source):
    return url, cookie_source or '', getattr(_net, 'family', None)


def _remember_link(url, cookie_source, ydl, info):
    """Keeps what was read from a link with one video. Lists are always read again."""
    if not info or 'entries' in info or info.get('is_live'):
        return
    try:
        entry = (time.monotonic(), json.dumps(ydl.sanitize_info(info, remove_private_keys=True)), list(ydl.cookiejar))
    except (TypeError, ValueError):
        return
    with _recent_lock:
        for address in {url, info.get('webpage_url') or url}:
            key = _recent_key(address, cookie_source)
            _recent.pop(key, None)
            _recent[key] = entry
        while len(_recent) > RECENT_MAX * 2:
            del _recent[next(iter(_recent))]


def _recall_link(url, cookie_source):
    """(info, cookies) read from this link a moment ago, or None."""
    with _recent_lock:
        entry = _recent.get(_recent_key(url, cookie_source))
    if not entry or time.monotonic() - entry[0] > RECENT_SECONDS:
        return None
    return json.loads(entry[1]), entry[2]


def _forget_link(url, cookie_source):
    with _recent_lock:
        _recent.pop(_recent_key(url, cookie_source), None)


VISITOR_DAYS = 1
GUEST_TOKEN_SECONDS = 45 * 60
BIG_READY_FILE = 40 * 1024 * 1024
_quick = threading.local()
_guest_token = [None, 0.0]
_visitor = {}


def _visitor_file():
    import updater
    return os.path.join(updater.get_local_appdata_dir(), 'visitor.json')


def _visitor_id():
    if not _visitor:
        try:
            with open(_visitor_file(), 'r', encoding='utf-8') as f:
                saved = json.load(f)
            _visitor.update(id=str(saved['id']), at=float(saved['at']))
        except (OSError, ValueError, KeyError, TypeError):
            _visitor.update(id=None, at=0.0)
    fresh = 0 <= time.time() - _visitor['at'] < VISITOR_DAYS * 86400
    return _visitor['id'] if fresh else None


def _set_visitor_id(value):
    _visitor.update(id=value, at=time.time() if value else 0.0)
    try:
        with open(_visitor_file(), 'w', encoding='utf-8') as f:
            json.dump(_visitor, f)
    except OSError:
        pass


def _prepare_quick_extractors():
    """Lets quick reads reuse the ids and leave out X's streaming lists. Other reads are untouched."""
    from yt_dlp.extractor.twitter import TwitterBaseIE
    from yt_dlp.extractor.youtube import YoutubeIE
    if getattr(YoutubeIE, '_hx_quick', False):
        return
    read_visitor = YoutubeIE._extract_visitor_data
    read_players = YoutubeIE._extract_player_responses
    fetch_token = TwitterBaseIE._fetch_guest_token
    read_variant = TwitterBaseIE._extract_variant_formats

    def visitor(self, *args):
        value = read_visitor(self, *args)
        if value and getattr(_quick, 'site', None) == 'YouTube':
            _quick.visitor = value
        return value

    def players(self, *args, **kwargs):
        answer = read_players(self, *args, **kwargs)
        # Without the web page yt-dlp doesn't fill in the channel's name, but it is in here.
        if getattr(_quick, 'site', None) == 'YouTube':
            try:
                _quick.author = next((p['videoDetails']['author'] for p in answer[0]
                                      if (p.get('videoDetails') or {}).get('author')), None)
            except (TypeError, KeyError, AttributeError, IndexError):
                pass
        return answer

    def token(self, *args, **kwargs):
        if getattr(_quick, 'site', None) != 'X (Twitter)':
            return fetch_token(self, *args, **kwargs)
        if not _guest_token[0] or time.monotonic() - _guest_token[1] > GUEST_TOKEN_SECONDS:
            _guest_token[:] = fetch_token(self, *args, **kwargs), time.monotonic()
        return _guest_token[0]

    def variant(self, item, *args, **kwargs):
        # Broadcasts have only a streaming list and don't come through here, so they keep it.
        if (getattr(_quick, 'site', None) == 'X (Twitter)' and not _quick.streams
                and '.m3u8' in str(item.get('url'))):
            return [], {}
        return read_variant(self, item, *args, **kwargs)

    YoutubeIE._extract_visitor_data = visitor
    YoutubeIE._extract_player_responses = players
    TwitterBaseIE._fetch_guest_token = token
    TwitterBaseIE._extract_variant_formats = variant
    YoutubeIE._hx_quick = True


def _quick_attempts(site):
    """yt-dlp options for each quick way to read a link, quickest first."""
    if site == 'X (Twitter)':
        return [{}, {}]   # the ready files, then the streaming lists some posts only have
    if site != 'YouTube':
        return []
    ways = [{'youtube': {'skip': ['hls', 'dash']}}]
    visitor = _visitor_id()
    if visitor:
        ways.insert(0, {'youtube': {'skip': ['hls', 'dash'], 'visitor_data': [visitor],
                                    'player_skip': ['webpage', 'configs', 'js', 'initial_data']}})
    return ways


def _enough(site, info):
    if site == 'X (Twitter)':
        return True   # without a ready file yt-dlp reports an error instead
    return 'entries' not in info and len({
        f.get('height') for f in info.get('formats') or []
        if f.get('height') and f.get('vcodec') != 'none' and f.get('acodec') == 'none'}) >= 2


def _quick_read(url, ydl_opts, cookie_source, streams=False):
    """Reads a YouTube or X link in one or two requests. None when the full way is needed.

    streams=True also reads X's streaming lists (separate picture and sound).
    """
    site = detect_platform(url)
    if cookie_source or site not in ('YouTube', 'X (Twitter)'):
        return None
    if site == 'YouTube' and not ydl_opts.get('js_runtimes'):
        return None
    try:
        _prepare_quick_extractors()
    except Exception as e:   # a newer yt-dlp may name these parts differently
        log_error(f"quick reading is not available: {type(e).__name__}")
        return None
    for number, extra in list(enumerate(_quick_attempts(site)))[1 if streams else 0:]:
        _quick.site, _quick.visitor, _quick.author, _quick.streams = site, None, None, number > 0
        opts = {**ydl_opts, 'js_runtimes': {}, 'skip_download': True,
                'extractor_args': {**(ydl_opts.get('extractor_args') or {}), **extra}}
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
                if info and _enough(site, info):
                    if _quick.visitor and 'visitor_data' not in extra.get('youtube', {}):
                        _set_visitor_id(_quick.visitor)
                    if _quick.author and not info.get('channel'):
                        info['channel'] = info['uploader'] = _quick.author
                    _remember_link(url, cookie_source, ydl, info)
                    return info
        except yt_dlp.utils.DownloadCancelled:
            raise
        except Exception as e:
            if classify_error(e) == 'network' or 'no video could be found' in str(e).lower():
                raise
            log_error(f"quick reading didn't work ({classify_error(e)}), trying another way")
        finally:
            _quick.site = None
        if number:
            _guest_token[0] = None
        if 'visitor_data' in extra.get('youtube', {}):
            _set_visitor_id(None)
    return None


def _file_size(fmt):
    """The size of a ready-made file, asked from the site, or 0."""
    try:
        import urllib.request
        request = urllib.request.Request(fmt['url'], method='HEAD', headers=fmt.get('http_headers') or {})
        with urllib.request.urlopen(request, timeout=4) as answer:
            return int(answer.headers.get('Content-Length') or 0)
    except Exception:
        return 0


def link_sizes(url, cookie_source=None):
    """{height: "~12 MB"} for the ready files of a link that was just read."""
    recent = _recall_link(url, cookie_source)
    files = {f['height']: f for f in (recent[0].get('formats') or []) if _is_ready_file(f)} if recent else {}
    if not files:
        return {}
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(min(6, len(files))) as pool:
        sizes = dict(zip(files, pool.map(_file_size, files.values())))
    return {str(height): format_bytes(size) for height, size in sizes.items() if size}


def _is_ready_file(fmt):
    """One of X's ready-made MP4s. They are H.264, though yt-dlp doesn't know it."""
    return bool(fmt.get('height')) and not fmt.get('vcodec') and fmt.get('protocol') == 'https' \
        and fmt.get('ext') == 'mp4' and 'twimg.com/' in str(fmt.get('url'))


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

    recent = _recall_link(url, cookie_browser)
    info = recent[0] if recent else _quick_read(url, ydl_opts, cookie_browser)
    with husnexa_extractors.register(yt_dlp.YoutubeDL(ydl_opts)) as ydl:
        if info is None:
            info = husnexa_extractors.extract(ydl, url, download=False)
            _remember_link(url, cookie_browser, ydl, info)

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
        sizes_later = False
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
            if height and (vcodec != 'none' or _is_ready_file(f)):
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
                
                if _is_ready_file(f):
                    # Its stated bitrate is the peak, so a size worked out from it is far too big.
                    h264_heights.add(height)
                    fsize_str = None
                    sizes_later = True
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
        # Facebook's good qualities must all be converted, but it also has a small ready file.
        fast = platform == 'Facebook' and bool(resolutions) and not h264_heights and any(
            f.get('format_id') == FAST_FORMAT for f in formats)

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
            'duration_seconds': int(info.get('duration') or 0),
            'thumbnail': info.get('thumbnail'),
            'resolutions': resolutions,
            'fast': fast,
            # The page asks for the sizes after showing the video (link_sizes).
            'sizes_later': sizes_later and not any(r['filesize_str'] for r in resolutions),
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
FAST_QUALITY = 'fast'   # the "Fast" button: a small file that needs no converting
FAST_FORMAT = 'sd'


def platform_folder_name(url, platform=None):
    """A safe folder name for a site, e.g. 'YouTube', 'X (Twitter)' -> 'X', 'Online Video' -> 'Other'."""
    name = (platform if isinstance(platform, str) and platform else detect_platform(url)).split(' (')[0]
    name = re.sub(r'[\\/:*?"<>|]+', '', name).strip()
    return 'Other' if not name or name in ('Online Video', 'Video', 'Multi-Platform') else name


def _short_side(fmt):
    return min(fmt.get('height') or 0, fmt.get('width') or fmt.get('height') or 0)


def _ready_and_parts(info, quality_option):
    """X's ready files and its separate pictures, of the height that would be downloaded."""
    q = str(quality_option)
    formats = [f for f in info.get('formats') or [] if f.get('height') and f.get('vcodec') != 'none']
    if q.isdigit():
        formats = [f for f in formats if f['height'] <= int(q)]
    elif q.endswith('p') and q[:-1].isdigit():
        formats = [f for f in formats if _short_side(f) <= int(q[:-1])]
    top = max((f['height'] for f in formats), default=0)
    ready = [f for f in formats if f['height'] == top and f.get('protocol') == 'https']
    parts = [f for f in formats if f['height'] == top and str(f.get('protocol')).startswith('m3u8')]
    return ready, parts


def needs_streams(info, media_type, quality_option):
    """True when an X link read without its streaming lists has to be read with them.

    Sound alone is a much smaller download from there, and a big ready file is only taken
    after comparing it with them.
    """
    if any(str(f.get('protocol')).startswith('m3u8') for f in info.get('formats') or []):
        return False
    if media_type == 'audio':
        return True
    ready, _ = _ready_and_parts(info, quality_option)
    return bool(ready) and _file_size(ready[-1]) > BIG_READY_FILE


def ready_file_is_bigger(info, quality_option):
    """True when X's ready-made file is much bigger than its separate picture and sound."""
    ready, parts = _ready_and_parts(info, quality_option)
    estimate = max((f.get('filesize_approx') or 0 for f in parts), default=0)
    if not ready or not estimate:
        return False
    return _file_size(ready[-1]) > estimate * 1.4 + 2 * 1024 * 1024


def video_format_opts(quality_option, container='mp4', prefer_ready=False):
    """yt-dlp options that deliver the chosen resolution in full, as an MP4 (or MKV).

    Resolution decides first: 'best' takes the highest the site has; a number takes the
    highest at or below it. Earlier versions asked for MP4 streams only, so a 2K or 4K
    choice quietly became 1080p whenever the high resolutions were only offered as WebM.
    Now any codec is accepted and merged into an MP4 without re-encoding. Between streams
    of the same resolution, H.264 + AAC is preferred because every phone plays it.
    prefer_ready takes a ready-made file before separate picture and sound of the same height.
    """
    # Sort by height (what the quality menu shows), not yt-dlp's 'res', which is the smaller
    # side and so treats a vertical 1080x1920 TikTok as "1080" rather than "1920".
    # A list of mixed videos is capped by the smaller side instead ("1080p" = res:1080), because
    # there the user picked a name from a menu, not the height of one known video.
    q = str(quality_option)
    if q.isdigit():
        height = f'height:{int(q)}'
    elif q.endswith('p') and q[:-1].isdigit():
        height = f'res:{int(q[:-1])}'
    else:
        height = 'height'
    if q == FAST_QUALITY:
        return {
            'format': f'{FAST_FORMAT}/bv*+ba/b',
            'format_sort': ['res:480', 'vcodec:h264', 'acodec:aac', 'ext:mp4:m4a'],
            'merge_output_format': container if container in VIDEO_CONTAINERS else 'mp4',
        }
    return {
        'format': 'bv*+ba/b',
        'format_sort': [height] + (['proto'] if prefer_ready else []) + ['vcodec:h264', 'acodec:aac', 'ext:mp4:m4a'],
        'merge_output_format': container if container in VIDEO_CONTAINERS else 'mp4',
    }


# ---- "plays everywhere" MP4: H.264 video + AAC audio
#
# Sites often send their best quality as VP9 or AV1 (Facebook, YouTube 2K/4K). In an MP4 most
# phone galleries show such a file as "unknown format" and WhatsApp refuses to send it. With
# compatible=True a finished video that is not already H.264 + AAC/MP3 is converted, keeping
# the resolution the user chose. When a video can't be converted, the file the site sent is
# kept: a finished download is never thrown away or reported as failed because of this step.
PLAYABLE_VIDEO_CODECS = ('h264',)
PLAYABLE_AUDIO_CODECS = ('aac', 'mp3')
HDR_TRANSFERS = ('smpte2084', 'arib-std-b67')

_children = set()          # FFmpeg conversions running right now


class ConversionSkipped(Exception):
    """The video was left as the site sent it. The message is ready to show to the user."""


def kill_children():
    """Stops running conversions; called when the engine is told to stop."""
    for proc in list(_children):
        try:
            proc.kill()
        except Exception:
            pass


def probe_media(path, ffmpeg=None):
    """What ffmpeg -i says about a file. 'video' is the real video stream, not a cover picture."""
    import subprocess
    info = {'vcodec': None, 'acodec': None, 'duration': 0.0, 'width': 0, 'height': 0, 'fps': 30.0,
            'hdr': False, 'video': None, 'cover': None, 'subtitles': 0}
    try:
        out = subprocess.run([ffmpeg or get_ffmpeg_path(), '-hide_banner', '-nostdin', '-i', path],
                             capture_output=True, encoding='utf-8', errors='replace', timeout=60).stderr
    except Exception as e:
        log_error(f"could not read the finished file: {type(e).__name__}")
        return info
    d = re.search(r'^\s*Duration: (\d+):(\d+):([\d.]+)', out, re.M)
    if d:
        info['duration'] = int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3))
    videos = 0
    for kind, codec, rest in re.findall(r'^\s*Stream #\S+.*?: (Video|Audio|Subtitle): (\w+)(.*)$', out, re.M):
        if kind == 'Video':
            index, videos = videos, videos + 1
            if '(attached pic)' in rest:
                info['cover'] = index if info['cover'] is None else info['cover']
            elif info['video'] is None:
                info.update(video=index, vcodec=codec.lower(), hdr=any(t in rest for t in HDR_TRANSFERS))
                size = re.search(r'\b(\d{2,5})x(\d{2,5})\b', rest)
                if size:
                    info.update(width=int(size.group(1)), height=int(size.group(2)))
                fps = re.search(r'([\d.]+) fps', rest)
                if fps and float(fps.group(1)) > 0:
                    info['fps'] = float(fps.group(1))
        elif kind == 'Audio' and info['acodec'] is None:
            info['acodec'] = codec.lower()
        elif kind == 'Subtitle':
            info['subtitles'] += 1
    return info


def probe_codecs(path, ffmpeg=None):
    """(video codec, audio codec, duration in seconds) of a media file."""
    info = probe_media(path, ffmpeg)
    return info['vcodec'], info['acodec'], info['duration']


def _run_ffmpeg(cmd, duration, progress_hook, cancel_event, tmp, pause_event=None, stall_seconds=60):
    """Runs one ffmpeg conversion with progress. Returns (ok, last stderr lines).

    Cancel and pause are checked five times a second, whether or not ffmpeg prints anything,
    and a conversion that makes no progress for stall_seconds is stopped.
    """
    import subprocess
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            encoding='utf-8', errors='replace')
    _children.add(proc)
    err_tail = []
    position = [0]

    def read_err():
        for line in proc.stderr:
            err_tail.append(line)
            del err_tail[:-60]

    def read_out():
        for line in proc.stdout:
            if line.startswith('out_time_us='):
                try:
                    position[0] = max(position[0], int(line.split('=', 1)[1]))
                except ValueError:
                    pass   # "N/A" before the first frame

    readers = [threading.Thread(target=f, daemon=True) for f in (read_err, read_out)]
    for t in readers:
        t.start()

    def signal_child(name):
        if hasattr(signal, name):
            try:
                proc.send_signal(getattr(signal, name))
            except OSError:
                pass

    shown, seen, idle, paused, before = 0.0, 0, 0.0, False, time.monotonic()
    try:
        while True:
            try:
                proc.wait(0.2)
                break
            except subprocess.TimeoutExpired:
                pass
            if cancel_event and cancel_event.is_set():
                raise yt_dlp.utils.DownloadCancelled("Download cancelled by user")
            want_pause = bool(pause_event) and not pause_event.is_set()
            if want_pause != paused:
                paused = want_pause
                signal_child('SIGSTOP' if paused else 'SIGCONT')
            # A sleeping phone must not look like a stuck conversion, so one step counts 1 s at most.
            now = time.monotonic()
            step, before = min(now - before, 1.0), now
            if position[0] != seen:
                seen, idle = position[0], 0.0
            elif not paused:
                idle += step
            done = seen / 1e6 / duration if duration > 0 else 0
            if progress_hook and duration > 0 and not paused:
                pct = min(99.0, done * 100)
                if pct - shown >= 1:
                    shown = pct
                    progress_hook({'status': 'converting', 'percent': pct})
            # Near the end ffmpeg rewrites the whole file once (faststart) without reporting it.
            if idle > (stall_seconds if done < 0.97 else max(stall_seconds, 600)):
                proc.kill()
                proc.wait()
                return False, f"stopped: no progress for {int(idle)}s\n" + ''.join(err_tail)[-2000:]
    except BaseException:
        proc.kill()
        try:
            proc.wait(5)
        except Exception:
            pass
        _remove_quietly(tmp)
        raise
    finally:
        _children.discard(proc)
        for t in readers:
            t.join(2)
        if not any(t.is_alive() for t in readers):
            proc.stdout.close()
            proc.stderr.close()
    ok = proc.returncode == 0 and os.path.isfile(tmp) and os.path.getsize(tmp) > 0
    return ok, ''.join(err_tail)[-2500:]


def _remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _video_seconds(path, ffmpeg, stream, cancel_event=None):
    """How long the video stream itself really is (a truncated one can hide behind full audio)."""
    import subprocess
    try:
        out = subprocess.run([ffmpeg, '-hide_banner', '-nostdin', '-loglevel', 'error', '-i', path,
                              '-map', f'0:v:{stream}', '-c', 'copy', '-progress', 'pipe:1', '-nostats',
                              '-f', 'null', '-'], capture_output=True, encoding='utf-8', errors='replace',
                             timeout=300).stdout
        times = re.findall(r'^out_time_us=(\d+)', out, re.M)
        return int(times[-1]) / 1e6 if times else 0.0
    except Exception:
        return 0.0


def _looks_the_same(original, converted, ffmpeg, stream, seconds):
    """Compares a few frames, so a phone chip that writes a green or garbled picture is caught."""
    import subprocess
    at = f'{max(0.0, seconds / 2):.2f}'
    try:
        err = subprocess.run([ffmpeg, '-hide_banner', '-nostdin', '-ss', at, '-i', original, '-ss', at, '-i', converted,
                              '-filter_complex', f'[0:v:{stream}]scale=160:90,format=yuv420p[a];'
                              '[1:v:0]scale=160:90,format=yuv420p[b];[a][b]ssim',
                              '-frames:v', '8', '-an', '-f', 'null', '-'],
                             capture_output=True, encoding='utf-8', errors='replace', timeout=120).stderr
    except Exception:
        return True
    score = re.search(r'SSIM.*All:([\d.]+)', err)
    return not score or float(score.group(1)) >= 0.6


def _why_not_converted(path, tmp, ffmpeg, info, by_chip):
    """Checks a converted file. Returns a reason when it must not replace the original."""
    result = probe_media(tmp, ffmpeg)
    if result['vcodec'] not in PLAYABLE_VIDEO_CODECS:
        return 'the result is not H.264'
    if info['acodec'] and not result['acodec']:
        return 'the sound is missing'
    wanted = _video_seconds(path, ffmpeg, info['video'])
    got = _video_seconds(tmp, ffmpeg, result['video'])
    if wanted and got < wanted * 0.97 - 1:
        return f'the result is too short ({got:.0f}s of {wanted:.0f}s)'
    if by_chip and not _looks_the_same(path, tmp, ffmpeg, info['video'], got):
        return 'the picture is damaged'
    return None


def make_compatible(path, ffmpeg=None, progress_hook=None, cancel_event=None, pause_event=None):
    """Converts path in place to an MP4 with H.264 video and AAC audio, if it is not one already.

    Speed matters on phones, so the video is first encoded on the phone's own video chip
    (MediaCodec, many times faster than software). If that chip is missing, stalls or writes a
    bad file, the software encoder (libx264, superfast) takes over. Subtitles and cover art are
    kept. Returns the path of the playable file. Raises DownloadCancelled when cancelled and
    ConversionSkipped when the original was kept (it is still there, untouched).
    """
    ffmpeg = ffmpeg or get_ffmpeg_path()
    info = probe_media(path, ffmpeg)
    if info['video'] is None:
        return path   # sound only (perhaps with a cover picture): nothing to convert
    video_ok = info['vcodec'] in PLAYABLE_VIDEO_CODECS
    audio_ok = info['acodec'] is None or info['acodec'] in PLAYABLE_AUDIO_CODECS
    base, ext = os.path.splitext(path)
    if video_ok and audio_ok and ext.lower() == '.mp4':
        return path
    if info['hdr'] and not video_ok:
        # Turning HDR into normal video needs tone mapping; without it the colours look washed out.
        raise ConversionSkipped("Saved in HDR, as the site sent it. Some apps can't play it.")
    try:
        room = shutil.disk_usage(os.path.dirname(os.path.abspath(path))).free
        if room < os.path.getsize(path) * 2 + 50 * 1048576:
            raise ConversionSkipped("Saved as the site sent it: there wasn't enough free space to convert it. "
                                    "Some apps can't play it.")
    except OSError:
        pass

    tmp = base + '.converting.mp4'
    head = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-y', '-i', path,
            '-map', f"0:v:{info['video']}", '-map', '0:a:0?']
    extras = []
    if info['cover'] is not None:
        extras += ['-map', f"0:v:{info['cover']}", '-c:v:1', 'copy', '-disposition:v:1', 'attached_pic']
    if info['subtitles']:
        extras += ['-map', '0:s?', '-c:s', 'mov_text']
    tail = (['-c:a', 'copy'] if audio_ok else ['-c:a', 'aac', '-b:a', '160k'])
    tail += ['-movflags', '+faststart', '-progress', 'pipe:1', '-nostats', tmp]

    if video_ok:
        ways = [('copy', ['-c:v:0', 'copy'], 120)]
    else:
        w, h, fps = info['width'], info['height'], info['fps']
        # H.264 needs an even width and height.
        even = [] if w and h and not (w % 2 or h % 2) else ['-filter:v:0', 'scale=trunc(iw/2)*2:trunc(ih/2)*2']
        # Bitrate for the hardware encoder (it has no quality setting): about what the site
        # used for this size, with a floor so small videos stay sharp.
        kbps = max(1500, min(20000, int(w * h * max(fps, 24) * 0.08 / 1000))) if w and h else 6000
        ways = [
            ('phone chip', even + ['-c:v:0', 'h264_mediacodec', '-ndk_codec', '1', '-pix_fmt:v:0', 'nv12',
                                   '-b:v:0', f'{kbps}k', '-g:v:0', str(int(round(fps)) * 2)], 45),
            ('software', even + ['-c:v:0', 'libx264', '-preset', 'superfast', '-crf', '23',
                                 '-pix_fmt:v:0', 'yuv420p', '-profile:v:0', 'high'], 240),
        ]
    attempts = [(name, video + extras, stall) for name, video, stall in ways]
    if extras:   # rather lose an odd subtitle track or cover than the whole conversion
        name, video, stall = ways[-1]
        attempts.append((name + ', without subtitles and cover', video, stall))

    started = time.monotonic()
    for name, options, stall in attempts:
        log_error(f"converting {info['vcodec']}/{info['acodec']} {info['width']}x{info['height']} "
                  f"{info['duration']:.0f}s to H.264/AAC with {name}")
        ok, err = _run_ffmpeg(head + options + tail, info['duration'], progress_hook, cancel_event, tmp,
                              pause_event, stall)
        problem = _why_not_converted(path, tmp, ffmpeg, info, name == 'phone chip') if ok else (err.strip() or 'failed')
        if cancel_event and cancel_event.is_set():
            _remove_quietly(tmp)
            raise yt_dlp.utils.DownloadCancelled("Download cancelled by user")
        if not problem:
            log_error(f"conversion done with {name} in {time.monotonic() - started:.0f}s")
            break
        _remove_quietly(tmp)
        problem = problem.replace(path, '<file>').replace(tmp, '<file>')
        log_error(f"{name} could not convert: {problem[-1200:]}")
    else:
        raise ConversionSkipped("Saved as the site sent it: this video couldn't be converted. Some apps can't play it.")

    final = base + '.mp4'
    os.replace(tmp, final)
    if os.path.abspath(final) != os.path.abspath(path):
        _remove_quietly(path)
    return final


# ---- file names
#
# While a video downloads its name carries a tag that belongs to this exact request (link,
# quality, clip, options): "Title [3f9a0c12].mp4". Two videos with the same title can so never
# be mistaken for each other, and an interrupted download still resumes. When it is finished
# the file gets its plain name, "Title.mp4", or "Title (2).mp4" when that one is taken.

def request_tag(*parts):
    import hashlib
    return hashlib.sha256('\n'.join(str(p) for p in parts).encode('utf-8', 'replace')).hexdigest()[:10]


def _give_final_name(path, tag):
    """Renames "Title [tag].mp4" to the first free plain name. Returns the new path."""
    folder, name = os.path.split(path)
    stem, ext = os.path.splitext(name)
    stem = stem.replace(f' [{tag}]', '').strip() or 'Video'
    for n in range(1, 1000):
        target = os.path.join(folder, f"{stem}{f' ({n})' if n > 1 else ''}{ext}")
        if os.path.exists(target):
            continue
        try:
            os.rename(path, target)
            return target
        except OSError:
            continue   # a name Android refuses, e.g. a file left by an earlier install
    return path


def _saved_file(tag, remember=None):
    """The file an identical request already saved, if it is still there (see remember)."""
    import updater
    store = os.path.join(updater.get_local_appdata_dir(), 'saved.json')
    try:
        with open(store, 'r', encoding='utf-8') as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    try:
        if remember:
            saved.pop(tag, None)
            saved[tag] = [remember, os.path.getsize(remember)]
            with open(store + '.tmp', 'w', encoding='utf-8') as f:
                json.dump(dict(list(saved.items())[-300:]), f)
            os.replace(store + '.tmp', store)
            return remember
        path, size = saved.get(tag) or (None, 0)
        return path if path and os.path.getsize(path) == size else None
    except (OSError, ValueError, TypeError):
        return None


def _remove_request_files(folder, tag):
    """Removes everything a cancelled request left in its folder (parts, streams, thumbnails)."""
    import glob
    for path in glob.glob(os.path.join(glob.escape(folder), f'*[[]{tag}]*')):
        _remove_quietly(path)


def remove_stale_conversions(folder):
    """Deletes half-converted files left when the app was killed. Call before any download starts."""
    import glob
    root = glob.escape(folder)
    for pattern in ('*.converting.mp4', os.path.join('*', '*.converting.mp4')):
        for path in glob.glob(os.path.join(root, pattern)):
            _remove_quietly(path)


# ---- cutting a clip
#
# yt-dlp cuts clips by running FFmpeg on the video's address and waits for it without looking at
# anything else. The watcher below adds what is missing: progress, pause, cancel, and an end when stuck.
CLIP_STALL_SECONDS = 90
_clip = threading.local()


def _watch_clip(proc, job):
    seen, idle, paused, before = 0, 0.0, False, time.monotonic()
    try:
        while proc.poll() is None:
            time.sleep(0.25)
            if job['cancel'] and job['cancel'].is_set():
                proc.kill()
                return
            want_pause = bool(job['pause']) and not job['pause'].is_set()
            if want_pause != paused and hasattr(signal, 'SIGSTOP'):
                paused = want_pause
                proc.send_signal(signal.SIGSTOP if paused else signal.SIGCONT)
            position = 0
            try:
                with open(job['file'], 'r', encoding='utf-8', errors='replace') as f:
                    found = re.findall(r'out_time_us=(\d+)', f.read())
                position = int(found[-1]) if found else 0
            except OSError:
                pass
            now = time.monotonic()
            step, before = min(now - before, 1.0), now
            if position != seen:
                seen, idle = position, 0.0
                if job['hook'] and job['seconds']:
                    job['hook']({'status': 'cutting', 'percent': min(99.0, seen / 1e4 / job['seconds'])})
            elif not paused:
                idle += step
            if idle > CLIP_STALL_SECONDS:
                log_error(f"cutting the clip stopped: no progress for {int(idle)}s")
                proc.kill()
                return
    except OSError:
        pass   # it ended in the meantime
    finally:
        _children.discard(proc)


def _prepare_clip(ydl_opts, ffmpeg_exe, seconds, hook, cancel_event, pause_event):
    """Lets yt-dlp find FFmpeg for clips, and has that FFmpeg watched while it runs."""
    import updater
    from yt_dlp.downloader import external
    from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
    # The part of yt-dlp that cuts clips doesn't look at the 'ffmpeg_location' option, only here.
    FFmpegPostProcessor._ffmpeg_location.set(ffmpeg_exe)
    if not getattr(external.Popen, '_hx_clip', False):
        class WatchedPopen(external.Popen):
            _hx_clip = True

            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                job = getattr(_clip, 'job', None)
                if job:
                    _children.add(self)
                    threading.Thread(target=_watch_clip, args=(self, job), daemon=True).start()

        external.Popen = WatchedPopen
    path = os.path.join(updater.get_local_appdata_dir(), f'clip-{threading.get_ident()}.progress')
    ydl_opts['external_downloader_args'] = {'ffmpeg_o': ['-progress', path]}
    _clip.job = {'file': path, 'seconds': seconds, 'hook': hook, 'cancel': cancel_event, 'pause': pause_event}


def _finish_clip():
    job, _clip.job = getattr(_clip, 'job', None), None
    if job:
        _remove_quietly(job['file'])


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
    tag = request_tag(url, media_type, quality_option, container, clip_start or '', clip_end or '',
                      bool(embed_subtitles), bool(embed_metadata), bool(compatible), output_path)
    already = _saved_file(tag)
    if already:
        return {"success": True, "file_path": os.path.abspath(already), "file_size": os.path.getsize(already),
                "title": re.sub(r' \(\d+\)$', '', os.path.splitext(os.path.basename(already))[0])}
    outtmpl = os.path.join(output_path, f'%(title).150B [{tag}].%(ext)s')
    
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
        _prepare_clip(ydl_opts, ffmpeg_exe, e_val - s_val if end_sec is not None else 0,
                      progress_hook, cancel_event, pause_event)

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

    def internal_hook(d):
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

    # Subtitles are only complete when the link is read the full way.
    recent = None
    if not embed_subtitles:
        recent = _recall_link(url, cookie_browser)
        plain_opts = {k: v for k, v in ydl_opts.items() if k != 'postprocessors'}
        if not recent and _quick_read(url, plain_opts, cookie_browser):
            recent = _recall_link(url, cookie_browser)
        if (recent and not cookie_browser and detect_platform(url) == 'X (Twitter)'
                and needs_streams(recent[0], media_type, quality_option)):
            if _quick_read(url, plain_opts, cookie_browser, streams=True):
                recent = _recall_link(url, cookie_browser)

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
        # X offers each quality as one ready H.264 file too: nothing to join afterwards.
        prefer_ready = detect_platform(url) == 'X (Twitter)' and not (
            recent and ready_file_is_bigger(recent[0], quality_option))
        ydl_opts.update(video_format_opts(quality_option, container, prefer_ready))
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
    note = None

    try:
        with husnexa_extractors.register(yt_dlp.YoutubeDL(ydl_opts)) as ydl:
            info = None
            retried = False
            while recent and info is None:
                try:
                    for cookie in recent[1]:
                        ydl.cookiejar.set_cookie(cookie)
                    info = ydl.process_ie_result(recent[0], download=True)
                except yt_dlp.utils.DownloadCancelled:
                    raise
                except Exception as e:
                    _forget_link(url, cookie_browser)
                    if (cancel_event and cancel_event.is_set()) or classify_error(e) in ('network', 'disk', 'permission'):
                        raise
                    log_error(f"the kept link details no longer work ({classify_error(e)}), reading the link again")
                    downloaded_files.clear()
                    postprocessed_files.clear()
                    recent = None
                    if not retried:
                        # YouTube sometimes refuses files asked for with a kept visitor id: get a new one.
                        retried = True
                        _set_visitor_id(None)
                        if _quick_read(url, plain_opts, cookie_browser):
                            recent = _recall_link(url, cookie_browser)
            if info is None:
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
            try:
                final_file = make_compatible(final_file, ffmpeg_exe, progress_hook, cancel_event, pause_event)
            except ConversionSkipped as e:
                note = str(e)
            except (OSError, ValueError) as e:
                log_error(f"conversion stopped: {type(e).__name__}")
                note = "Saved as the site sent it: this video couldn't be converted. Some apps can't play it."

        if cancel_event and cancel_event.is_set():
            raise yt_dlp.utils.DownloadCancelled("Download cancelled by user")
        if final_file:
            final_file = _give_final_name(final_file, tag)
            if not note:
                _saved_file(tag, remember=os.path.abspath(final_file))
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
            "title": (info or {}).get('title'),
            "note": note,
        }
    except yt_dlp.utils.DownloadCancelled:
        _remove_request_files(output_path, tag)
        return {"cancelled": True}
    except Exception:
        if cancel_event and cancel_event.is_set():
            _remove_request_files(output_path, tag)
            return {"cancelled": True}
        raise
    finally:
        _finish_clip()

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
                    duration=item.get('duration'),
                    container=container,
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
