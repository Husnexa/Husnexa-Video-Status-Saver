"""The Android version of the desktop DownloaderApi (app_glass.py).

It keeps the same method names and return values, so the desktop page (app.js) works
unchanged. Downloads still go through the desktop downloader.py and download_queue.py;
only the Windows-specific pieces are swapped out here:

  - FFmpeg and the QuickJS runtime come from youtubedl-android (paths in env vars)
  - no curl_cffi on Android, so no browser impersonation
  - no desktop browsers to read cookies from; only an imported cookies.txt
  - clipboard, folders, playing files and updates are handled by the Kotlin side
"""
import itertools
import json
import os
import re
import sys
import threading
import time

import updater
import downloader
import download_queue
import husnexa_extractors

ANALYZE_TIMEOUT_SECONDS = 75
ANALYZE_BULK_TIMEOUT_SECONDS = 150
OPEN_PAGE_TIMEOUT_SECONDS = 35


# ---------------------------------------------------------------- Android patches

def _ffmpeg_path():
    return os.environ.get("HX_FFMPEG") or "ffmpeg"


def _js_runtimes():
    qjs = os.environ.get("HX_QJS")
    return {"quickjs": {"path": qjs}} if qjs and os.path.isfile(qjs) else {}


downloader.get_ffmpeg_path = _ffmpeg_path
downloader.find_js_runtimes = _js_runtimes
downloader.get_impersonate_args = lambda: {}
downloader.find_installed_browsers = lambda: []


def engine_info():
    try:
        import yt_dlp.version
        ytdlp_version = yt_dlp.version.__version__
    except Exception:
        ytdlp_version = ""
    return {
        "python": sys.version.split()[0],
        "ytdlp_version": ytdlp_version,
        "ffmpeg": _ffmpeg_path(),
        "js_runtimes": list(_js_runtimes()),
    }


def warm_up():
    try:
        import yt_dlp
        downloader._prepare_quick_extractors()
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
            for name in ("Youtube", "Twitter", "TikTok", "Instagram", "Facebook"):
                ydl.get_info_extractor(name)
    except Exception:
        pass   # only a head start; reading a link loads whatever is missing


class _BusyGate:
    """A lock that tells the Kotlin side when a download starts and ends (for the notification)."""

    def __init__(self, send):
        self._lock = threading.Lock()
        self._send = send

    def acquire(self, blocking=True, timeout=-1):
        got = self._lock.acquire(blocking, timeout)
        if got:
            self._send({"type": "event", "name": "busy", "value": True})
        return got

    def release(self):
        self._lock.release()
        self._send({"type": "event", "name": "busy", "value": False})

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


class AndroidApi:
    def __init__(self, send):
        self._send = send
        self._cancel_event = threading.Event()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._download_gate = _BusyGate(send)
        self._queue = download_queue.DownloadQueue(
            self._run_queue_job, self._push_queue_state, gate=self._download_gate
        )
        try:
            downloader.remove_stale_conversions(self.get_default_download_dir())
        except Exception:
            pass
        self._reading = {}
        self._reading_lock = threading.Lock()
        self._page_calls = {}
        self._page_ids = itertools.count(1)
        husnexa_extractors.open_page = self._open_page
        # Every download records its history in Python, so none is lost when the page
        # is closed meanwhile; tell Android about each new file too.
        original_append = downloader.append_to_history

        def append_and_scan(*args, **kwargs):
            original_append(*args, **kwargs)
            path = kwargs.get("file_path") if "file_path" in kwargs else (args[4] if len(args) > 4 else None)
            self._scan(path)

        downloader.append_to_history = append_and_scan

    # ------------------------------------------------------------ helpers

    def _js(self, code, key=None):
        self._send({"type": "js", "code": code, "key": key})

    def _open_page(self, url):
        """Asks Android to open url in the phone's browser; (status, address, html) or None."""
        call_id, answered, answer = next(self._page_ids), threading.Event(), []
        self._page_calls[call_id] = (answered, answer)
        try:
            self._send({"type": "event", "name": "open_page", "value": {"id": call_id, "url": url}})
            answered.wait(OPEN_PAGE_TIMEOUT_SECONDS)
        finally:
            self._page_calls.pop(call_id, None)
        return tuple(answer) if answer and answer[0] else None

    def page_opened(self, call_id, status, url, html):
        """Android's answer to _open_page."""
        call = self._page_calls.get(call_id)
        if call:
            call[1].extend((status, url, html))
            call[0].set()

    def _scan(self, path):
        if path and os.path.isfile(path):
            self._send({"type": "event", "name": "scan", "value": path})

    # ------------------------------------------------------------ settings

    def get_default_download_dir(self):
        path = os.environ.get("HX_DOWNLOAD_DIR") or os.path.join(updater.get_local_appdata_dir(), "downloads")
        try:
            os.makedirs(path, exist_ok=True)
        except OSError:
            pass
        return path

    def _output_dir(self, wanted=None):
        for path in (wanted, self.get_settings().get("download_dir"), self.get_default_download_dir()):
            if path and os.path.isdir(path) and os.access(path, os.W_OK):
                return path
        return self.get_default_download_dir()

    def get_settings(self):
        sfile = os.path.join(updater.get_local_appdata_dir(), "settings.json")
        defaults = {
            "download_dir": self.get_default_download_dir(),
            "theme": "light",
            "turbo_enabled": True,
            "cookie_browser": "none",
            "auto_cookies": True,
            "embed_metadata": False,
            "embed_subtitles": False,
            "container": "mp4",           # video file type: mp4 or mkv
            "platform_folders": False,    # save into Download/Husnexa/<YouTube|TikTok|...>
            "auto_update_engine": True,   # update yt-dlp on its own when a new version is out
        }
        try:
            with open(sfile, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                defaults.update(data)
        except (OSError, ValueError):
            pass
        return defaults

    def save_settings(self, settings_dict):
        sfile = os.path.join(updater.get_local_appdata_dir(), "settings.json")
        try:
            current = self.get_settings()
            if isinstance(settings_dict, dict):
                current.update(settings_dict)
            with open(sfile, "w", encoding="utf-8") as f:
                json.dump(current, f, indent=2)
            return {"success": True, "settings": current}
        except Exception as e:
            return {"error": str(e)}

    # ------------------------------------------------------------ cookies

    def set_cookie_browser(self, browser_name):
        browser = str(browser_name).lower()
        if browser not in ("none", "file"):
            return {"error": "Sign in under Settings → Sign-in."}
        changes = {"cookie_browser": browser}
        if browser == "none":
            changes["auto_cookies"] = False
        self.save_settings(changes)
        return {"success": True, "cookie_browser": browser}

    def set_auto_cookies(self, enabled):
        self.save_settings({"auto_cookies": bool(enabled)})
        return {"success": True, "auto_cookies": bool(enabled)}

    def check_cookies(self):
        cookie_file = downloader.get_cookie_file()
        if self.get_settings().get("cookie_browser") == "file" and cookie_file:
            return {"active": True, "source": "file", "path": cookie_file, "label": "cookies.txt Active"}
        return {"active": False, "source": "none", "label": "Disabled"}

    def _file_opts(self, settings=None):
        """Container and folder options for downloader.download_media, from the saved settings."""
        s = settings or self.get_settings()
        container = str(s.get("container") or "mp4").lower()
        container = container if container in downloader.VIDEO_CONTAINERS else "mp4"
        return {
            "container": container,
            # Every MP4 is made playable everywhere: a VP9/AV1 video is converted to H.264 + AAC
            # so phone galleries show it and WhatsApp sends it. MKV keeps the original streams.
            "compatible": container == "mp4",
            "platform_folder": bool(s.get("platform_folders")),
        }

    def _cookie_args(self, cookie_browser=None):
        settings = self.get_settings()
        return cookie_browser or settings.get("cookie_browser"), bool(settings.get("auto_cookies", True))

    def _push_cookie_retry(self, source):
        label = downloader.cookie_source_label(source)
        message = json.dumps(f"Sign-in needed. Trying {label} cookies...")
        self._js(f"window.update_progress(0, '', '', '', '', {message});", key="progress")

    # ------------------------------------------------------------ analysis

    @staticmethod
    def _with_deadline(work, url, seconds=ANALYZE_TIMEOUT_SECONDS):
        box = {}

        def run():
            try:
                box["result"] = work()
            except Exception as e:
                box["result"] = {"error": str(e)}

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(seconds)
        if thread.is_alive():
            downloader.log_error(f"analysis timed out after {seconds}s: {downloader.detect_platform(url)}")
            return {"error": "This is taking too long. Check your internet connection and try again."}
        return box.get("result", {"error": "Analysis failed."})

    def analyze_url(self, url="", cookie_browser=None):
        if not url or not url.strip():
            return {"error": "URL cannot be empty"}
        chosen, auto = self._cookie_args(cookie_browser)
        url = url.strip()
        # The same link may already be on its way (see prepare_link): wait for that answer.
        with self._reading_lock:
            job = self._reading.get(url)
            mine = job is None
            if mine:
                job = self._reading[url] = {"done": threading.Event(), "result": None}
        if not mine:
            job["done"].wait(ANALYZE_TIMEOUT_SECONDS + 5)
            return job["result"] or {"error": "Analysis failed."}
        try:
            job["result"] = self._with_deadline(
                lambda: downloader.with_cookie_fallback(
                    url, lambda source: downloader.extract_video_info(url, cookie_browser=source), chosen, auto
                ),
                url,
            )
            return job["result"]
        finally:
            with self._reading_lock:
                self._reading.pop(url, None)
            job["done"].set()

    def prepare_link(self, url=""):
        """Reads a copied link ahead, so it is there when the user taps it. Only for known video sites."""
        url = str(url or "").strip()
        if downloader.detect_platform(url) in ("Online Video", "Snapchat") or downloader.is_playlist_url(url):
            return {"success": False}
        return {"success": "error" not in self.analyze_url(url)}

    def link_sizes(self, url=""):
        return downloader.link_sizes(str(url or "").strip())

    def analyze_bulk(self, raw_text="", cookie_browser=None):
        if not raw_text or not raw_text.strip():
            return {"error": "No text provided"}
        chosen, auto = self._cookie_args(cookie_browser)
        text = raw_text.strip()
        first_url = (downloader.URL_REGEX.findall(text) or [""])[0]
        return self._with_deadline(
            lambda: downloader.with_cookie_fallback(
                first_url,
                lambda source: downloader.extract_bulk_or_playlist_info(text, cookie_browser=source),
                chosen, auto,
            ),
            first_url,
            seconds=ANALYZE_BULK_TIMEOUT_SECONDS,
        )

    # ------------------------------------------------------------ downloads

    def pause_download(self):
        self._pause_event.clear()
        return {"paused": True}

    def resume_download(self):
        self._pause_event.set()
        return {"resumed": True}

    def cancel_download(self):
        self._cancel_event.set()
        self._pause_event.set()
        return {"cancelled": True}

    def _make_progress_hook(self, single):
        last = [0.0]

        def hook(d):
            status = d.get("status")
            if status == "downloading":
                now = time.monotonic()
                if now - last[0] < 0.25:
                    return
                last[0] = now
                downloaded = d.get("downloaded_bytes", 0) or 0
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                percent = (downloaded / total) * 100 if total > 0 else 0
                if not total and single and "_percent_str" in d:
                    try:
                        percent = float(re.sub(r"[^\d.]", "", d["_percent_str"]) or 0)
                    except ValueError:
                        percent = 0
                speed_str = str(d.get("_speed_str", "-- MB/s" if single else "")).strip()
                eta_str = str(d.get("_eta_str", "--" if single else "")).strip()
                down_mb = f"{downloaded / 1048576:.1f} MB"
                total_mb = f"{total / 1048576:.1f} MB" if total > 0 else ("Unknown" if single else "")
                label = "'Downloading...'" if single else "null"
                self._js(
                    f"window.update_progress({percent:.1f}, {json.dumps(speed_str)}, {json.dumps(eta_str)}, "
                    f"{json.dumps(down_mb)}, {json.dumps(total_mb)}, {label});",
                    key="progress",
                )
            elif status == "converting":
                # Converting to H.264 so the file plays on every phone and on WhatsApp.
                pct = float(d.get("percent") or 0)
                self._js(f"window.update_progress({pct:.1f}, '', '', '', '', "
                         "'Converting so it plays on every phone…');", key="progress")
            elif status == "cutting":
                pct = float(d.get("percent") or 0)
                self._js(f"window.update_progress({pct:.1f}, '', '', '', '', 'Cutting the clip…');", key="progress")
            elif status == "finished" and single:
                self._js("window.update_progress(100, '', '', '', '', 'Processing & Finalizing...');", key="progress")

        return hook

    def download_single(self, url, media_type, quality, output_dir, is_turbo,
                        clip_start=None, clip_end=None, embed_subtitles=False, embed_metadata=False,
                        cookie_browser=None, info=None):
        if not self._download_gate.acquire(blocking=False):
            return {"error": "Another download is running. Add this one to the queue instead."}
        try:
            output_dir = self._output_dir(output_dir)
            self._cancel_event.clear()
            self._pause_event.set()
            chosen, auto = self._cookie_args(cookie_browser)
            hook = self._make_progress_hook(single=True)
            file_opts = self._file_opts()
            res = downloader.with_cookie_fallback(
                url,
                lambda source: downloader.download_media(
                    url=url, media_type=media_type, quality_option=quality, output_path=output_dir,
                    progress_hook=hook, turbo_threads=8 if is_turbo else 1,
                    cancel_event=self._cancel_event, pause_event=self._pause_event,
                    clip_start=clip_start, clip_end=clip_end,
                    embed_subtitles=embed_subtitles, embed_metadata=embed_metadata,
                    cookie_browser=source, **file_opts,
                ),
                chosen, auto, self._push_cookie_retry,
            )
            if res and res.get("cancelled"):
                return {"cancelled": True}
            if res and res.get("success"):
                info = info if isinstance(info, dict) else {}
                downloader.append_to_history(
                    title=info.get("title") or res.get("title"),
                    platform=info.get("platform") or downloader.detect_platform(url),
                    media_type=media_type, quality=quality, file_path=res.get("file_path"), url=url,
                    duration=info.get("duration"), thumbnail=info.get("thumbnail"),
                    container=file_opts["container"], format_label=info.get("format"),
                )
            return res
        except Exception as e:
            if self._cancel_event.is_set():
                return {"cancelled": True}
            return {"error": str(e)}
        finally:
            self._download_gate.release()

    def download_bulk(self, items, media_type, quality, output_dir, is_turbo, cookie_browser=None,
                      embed_subtitles=False, embed_metadata=False):
        if not self._download_gate.acquire(blocking=False):
            return {"error": "Another download is running. Add these to the queue instead."}
        try:
            output_dir = self._output_dir(output_dir)
            self._cancel_event.clear()
            self._pause_event.set()
            settings = self.get_settings()
            chosen, auto = self._cookie_args(cookie_browser)

            def overall_hook(idx, total, title, status):
                self._js(f"window.update_bulk_progress({idx}, {total}, {json.dumps(title)}, {json.dumps(status)});")

            return downloader.download_bulk_queue(
                items=items, media_type=media_type, quality_option=quality, output_path=output_dir,
                overall_hook=overall_hook, item_hook=self._make_progress_hook(single=False),
                cancel_event=self._cancel_event, pause_event=self._pause_event,
                turbo_threads=8 if is_turbo else 1, cookie_browser=chosen,
                embed_subtitles=embed_subtitles or bool(settings.get("embed_subtitles")),
                embed_metadata=embed_metadata or bool(settings.get("embed_metadata")),
                auto_cookies=auto, on_cookie_retry=self._push_cookie_retry,
                **self._file_opts(settings),
            )
        except Exception as e:
            if self._cancel_event.is_set():
                return {"cancelled": True}
            return {"error": str(e)}
        finally:
            self._download_gate.release()

    # ------------------------------------------------------------ queue

    def enqueue_download(self, url, media_type="video", quality="best", title="", options=None, thumbnail=""):
        thumbnail = str(thumbnail or "")
        if len(thumbnail) > 600 or not re.match(r"^https?://", thumbnail, re.IGNORECASE):
            thumbnail = ""
        options = options if isinstance(options, dict) else {}
        kept = {k: options[k] for k in ("clip_start", "clip_end", "embed_subtitles", "embed_metadata") if k in options}
        try:
            job = self._queue.add(url, media_type, quality, title=title, options=kept, thumbnail=thumbnail)
            return {"success": True, "job_id": job["id"]}
        except ValueError as e:
            return {"error": str(e)}

    def get_queue(self):
        return self._queue.snapshot()

    def remove_queue_job(self, job_id):
        return {"success": self._queue.remove(job_id)}

    def clear_finished_queue_jobs(self):
        self._queue.clear_finished()
        return {"success": True}

    def _push_queue_state(self, jobs):
        self._js(f"window.on_queue_update({json.dumps(jobs)});", key="queue")

    def _run_queue_job(self, job):
        self._cancel_event.clear()
        self._pause_event.set()
        settings = self.get_settings()
        output_dir = self._output_dir()
        options = job["options"]
        progress_hook = self._make_progress_hook(single=True)
        state = {"named": bool(job["title"]), "last": 0.0}

        def hook(d):
            title = (d.get("info_dict") or {}).get("title")
            if title and not state["named"]:
                state["named"] = True
                self._queue.update(job["id"], title=title)
            if d.get("status") == "converting":
                self._queue.update(job["id"], percent=round(float(d.get("percent") or 0), 1),
                                   converting=True, size="", speed="", eta="")
            if d.get("status") == "cutting":
                self._queue.update(job["id"], percent=round(float(d.get("percent") or 0), 1))
            if d.get("status") == "downloading":
                now = time.monotonic()
                if now - state["last"] >= 0.6:
                    state["last"] = now
                    downloaded = d.get("downloaded_bytes") or 0
                    total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                    percent = round(downloaded / total * 100, 1) if total > 0 else 0
                    size = (f"{downloaded / 1048576:.1f} / {total / 1048576:.1f} MB" if total > 0
                            else f"{downloaded / 1048576:.1f} MB")
                    self._queue.update(job["id"], percent=percent, size=size,
                                       speed=str(d.get("_speed_str") or "").strip(),
                                       eta=str(d.get("_eta_str") or "").strip())
            progress_hook(d)

        chosen, auto = self._cookie_args()
        try:
            res = downloader.with_cookie_fallback(
                job["url"],
                lambda source: downloader.download_media(
                    url=job["url"], media_type=job["media_type"], quality_option=job["quality"],
                    output_path=output_dir, progress_hook=hook,
                    turbo_threads=8 if settings.get("turbo_enabled") else 1,
                    cancel_event=self._cancel_event, pause_event=self._pause_event,
                    clip_start=options.get("clip_start"), clip_end=options.get("clip_end"),
                    embed_subtitles=bool(options.get("embed_subtitles", settings.get("embed_subtitles"))),
                    embed_metadata=bool(options.get("embed_metadata", settings.get("embed_metadata"))),
                    cookie_browser=source, **self._file_opts(settings),
                ),
                chosen, auto, self._push_cookie_retry,
            )
        except Exception as e:
            if self._cancel_event.is_set():
                return {"cancelled": True}
            return {"error": str(e)}
        if res and res.get("success"):
            downloader.append_to_history(
                title=job["title"] or res.get("title"),
                platform=downloader.detect_platform(job["url"]),
                media_type=job["media_type"],
                quality=job["quality"],
                file_path=res.get("file_path"),
                url=job["url"],
                thumbnail=job.get("thumbnail"),
                container=self._file_opts(settings)["container"],
            )
        return res

    # ------------------------------------------------------------ history

    def get_history(self):
        hfile = os.path.join(updater.get_local_appdata_dir(), "history.json")
        try:
            with open(hfile, "r", encoding="utf-8") as f:
                history = json.load(f)
        except (OSError, ValueError):
            return []
        for item in history:
            fp = item.get("file_path", "")
            item["file_exists"] = bool(fp and os.path.isfile(fp))
        return history

    def add_history(self, item):
        history = self.get_history()
        fp = item.get("file_path")
        if fp:
            history = [h for h in history if h.get("file_path") != fp]
        history.insert(0, item)
        try:
            downloader.save_history(history)
            return {"success": True}
        except Exception as e:
            return {"error": str(e)}

    def delete_history_item(self, item_id):
        history = [h for h in self.get_history()
                   if str(h.get("id")) != str(item_id) and str(h.get("file_path")) != str(item_id)]
        try:
            downloader.save_history(history)
            return {"success": True}
        except Exception as e:
            return {"error": str(e)}

    def clear_history(self):
        try:
            downloader.save_history([])
            downloader._remove_quietly(os.path.join(updater.get_local_appdata_dir(), "saved.json"))
            return {"success": True}
        except Exception as e:
            return {"error": str(e)}

    # ------------------------------------------------------------ diagnostics

    def engine_info(self):
        return engine_info()
