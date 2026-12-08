"""Android stand-in for imageio_ffmpeg: points at the FFmpeg that youtubedl-android ships."""
import os


def get_ffmpeg_exe():
    return os.environ.get("HX_FFMPEG", "ffmpeg")
