"""Entry point of the Python engine on Android.

The Kotlin side starts this script with the Python that youtubedl-android ships and
talks to it over stdin/stdout, one JSON object per line:

  in : {"id": 7, "method": "analyze_url", "args": ["https://..."]}
  out: {"type": "result", "id": 7, "value": {...}}
       {"type": "js", "code": "window.update_progress(...)", "key": "progress"}
       {"type": "event", "name": "busy", "value": true}

Anything else the engine prints goes to stderr, so it can never break the protocol.
"""
import json
import os
import signal
import sys
import threading
import traceback

# Keep a private handle on the real stdout for the protocol, then send every other
# print (ours or a library's) to stderr.
_proto = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
os.dup2(2, 1)
sys.stdout = sys.stderr

_write_lock = threading.Lock()


def send(message):
    line = json.dumps(message, ensure_ascii=False, default=str)
    with _write_lock:
        _proto.write(line + "\n")
        _proto.flush()


def main():
    import android_api

    # A conversion is a separate FFmpeg process: stop it too when the app stops the engine.
    def stop(*_):
        android_api.downloader.kill_children()
        os._exit(0)

    signal.signal(signal.SIGTERM, stop)
    api = android_api.AndroidApi(send)
    send({"type": "event", "name": "ready", "value": android_api.engine_info()})
    # Load the parts most links need now, so the first link is read without that wait.
    threading.Thread(target=android_api.warm_up, daemon=True).start()

    def handle(request):
        req_id = request.get("id")
        method = str(request.get("method") or "")
        args = request.get("args") or []
        try:
            if method.startswith("_") or not hasattr(api, method):
                raise AttributeError(f"Unknown method: {method}")
            value = getattr(api, method)(*args)
            send({"type": "result", "id": req_id, "value": value})
        except Exception as e:
            traceback.print_exc()
            send({"type": "result", "id": req_id, "value": {"error": str(e)}})

    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            request = json.loads(raw)
        except ValueError:
            continue
        threading.Thread(target=handle, args=(request,), daemon=True).start()
    stop()   # stdin closed: the app is gone


if __name__ == "__main__":
    main()
