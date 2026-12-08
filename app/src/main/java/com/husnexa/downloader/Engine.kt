package com.husnexa.downloader

import android.content.Context
import android.media.MediaScannerConnection
import android.os.Environment
import android.util.Log
import com.yausername.ffmpeg.FFmpeg
import com.yausername.youtubedl_android.YoutubeDL
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.BufferedWriter
import java.io.File
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicInteger

/**
 * Runs the desktop Python engine (downloader.py) as a child process, using the Python,
 * yt-dlp, FFmpeg and QuickJS that youtubedl-android ships, and talks to it with one JSON
 * object per line over stdin/stdout (see assets/py/bridge_main.py).
 */
object Engine {
    private const val TAG = "HusnexaEngine"

    /** Receives what the engine wants the page to see. Set by MainActivity while it is open. */
    interface Listener {
        fun onEngineReady()
        fun onResult(pageId: Int, json: String)
        fun onJs(code: String)
    }

    @Volatile var listener: Listener? = null
    @Volatile var isReady = false
        private set
    @Volatile var engineInfo: JSONObject = JSONObject()
        private set
    @Volatile var startError: String? = null
        private set

    private lateinit var appContext: Context
    private var process: Process? = null
    private var writer: BufferedWriter? = null
    private val writeLock = Any()
    private val nextId = AtomicInteger(1)
    /** engine request id -> page request id */
    private val pending = ConcurrentHashMap<Int, Int>()
    @Volatile private var stopping = false
    @Volatile private var starting = false

    val dataDir: File get() = File(appContext.filesDir, "husnexa").apply { mkdirs() }

    val downloadDir: File
        get() = File(
            Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "Husnexa"
        )

    fun start(context: Context) {
        appContext = context.applicationContext
        synchronized(this) {
            if (starting || process != null) return
            starting = true
        }
        Thread({
            try {
                launch()
            } catch (e: Throwable) {
                Log.e(TAG, "engine failed to start", e)
                startError = e.message ?: e.toString()
                listener?.onJs("window.__hxEngineError && window.__hxEngineError(${JSONObject.quote(startError)})")
            } finally {
                starting = false
            }
        }, "engine-start").start()
    }

    fun restart(context: Context) {
        stop()
        start(context)
    }

    fun stop() {
        stopping = true
        isReady = false
        process?.destroy()
        process = null
        writer = null
        failPending("The engine was restarted.")
        stopping = false
    }

    private fun launch() {
        val ctx = appContext
        // Unpacks Python, yt-dlp and FFmpeg on first run (and after an app update).
        YoutubeDL.getInstance().init(ctx)
        FFmpeg.getInstance().init(ctx)

        val pyDir = copyPythonSources(ctx)
        val base = File(ctx.noBackupFilesDir, YoutubeDL.baseName)
        val packages = File(base, "packages")
        val pythonHome = File(packages, "python/usr")
        val ffmpegHome = File(packages, "ffmpeg/usr")
        val ytdlpZip = File(File(base, YoutubeDL.ytdlpDirName), YoutubeDL.ytdlpBin)
        val nativeDir = File(ctx.applicationInfo.nativeLibraryDir)

        try { downloadDir.mkdirs() } catch (_: Exception) {}

        val pb = ProcessBuilder(
            File(nativeDir, "libpython.so").absolutePath, "-u",
            File(pyDir, "bridge_main.py").absolutePath
        )
        pb.directory(dataDir)
        pb.environment().apply {
            put("LD_LIBRARY_PATH", "${pythonHome.absolutePath}/lib:${ffmpegHome.absolutePath}/lib")
            put("SSL_CERT_FILE", "${pythonHome.absolutePath}/etc/tls/cert.pem")
            put("PYTHONHOME", pythonHome.absolutePath)
            put("HOME", dataDir.absolutePath)
            put("TMPDIR", ctx.cacheDir.absolutePath)
            put("PYTHONPATH", "${pyDir.absolutePath}:${ytdlpZip.absolutePath}")
            put("PYTHONIOENCODING", "utf-8")
            put("PYTHONUNBUFFERED", "1")
            put("HX_DATA_DIR", dataDir.absolutePath)
            put("HX_DOWNLOAD_DIR", downloadDir.absolutePath)
            put("HX_FFMPEG", File(nativeDir, "libffmpeg.so").absolutePath)
            put("HX_QJS", File(nativeDir, "libqjs.so").absolutePath)
            put("HX_APP_VERSION", BuildConfig.VERSION_NAME)
        }
        val proc = pb.start()
        process = proc
        writer = BufferedWriter(OutputStreamWriter(proc.outputStream, Charsets.UTF_8))
        startError = null

        Thread({ readErrors(proc) }, "engine-stderr").start()
        Thread({ readMessages(proc) }, "engine-stdout").start()
    }

    /** Copies assets/py into app storage so the engine can import it. */
    private fun copyPythonSources(ctx: Context): File {
        val dir = File(ctx.filesDir, "py").apply { mkdirs() }
        for (name in ctx.assets.list("py").orEmpty()) {
            ctx.assets.open("py/$name").use { input ->
                File(dir, name).outputStream().use { input.copyTo(it) }
            }
        }
        return dir
    }

    /** Sends a page call to Python. The answer comes back through Listener.onResult. */
    fun call(pageId: Int, method: String, args: JSONArray) {
        val id = nextId.getAndIncrement()
        pending[id] = pageId
        val line = JSONObject().put("id", id).put("method", method).put("args", args).toString()
        val ok = try {
            synchronized(writeLock) {
                val w = writer ?: throw IllegalStateException("not running")
                w.write(line)
                w.newLine()
                w.flush()
            }
            true
        } catch (e: Exception) {
            false
        }
        if (!ok) {
            pending.remove(id)
            val msg = startError ?: "The download engine is still starting. Try again in a moment."
            listener?.onResult(pageId, JSONObject().put("error", msg).toString())
        }
    }

    private fun readMessages(proc: Process) {
        val reader = BufferedReader(InputStreamReader(proc.inputStream, Charsets.UTF_8))
        try {
            while (true) {
                val line = reader.readLine() ?: break
                val msg = try { JSONObject(line) } catch (_: Exception) { continue }
                handle(msg)
            }
        } catch (e: Exception) {
            Log.w(TAG, "engine output closed", e)
        }
        val code = try { proc.waitFor() } catch (_: Exception) { -1 }
        Log.w(TAG, "engine exited with $code")
        if (process === proc) {
            process = null
            writer = null
            isReady = false
            failPending("The download engine stopped. It is restarting, please try again.")
            if (!stopping) {
                Thread.sleep(1000)
                start(appContext)
            }
        }
    }

    private fun handle(msg: JSONObject) {
        when (msg.optString("type")) {
            "result" -> {
                val pageId = pending.remove(msg.optInt("id")) ?: return
                val value = msg.opt("value")
                listener?.onResult(pageId, if (value == null || value == JSONObject.NULL) "null" else JSONObject.wrap(value).toString())
            }
            "js" -> {
                val code = msg.optString("code")
                if (code.startsWith("window.update_progress(")) DownloadService.onProgressJs(appContext, code)
                listener?.onJs(code)
            }
            "event" -> when (msg.optString("name")) {
                "ready" -> {
                    engineInfo = msg.optJSONObject("value") ?: JSONObject()
                    isReady = true
                    Log.i(TAG, "engine ready: $engineInfo")
                    listener?.onEngineReady()
                }
                "busy" -> DownloadService.setBusy(appContext, msg.optBoolean("value"))
                "scan" -> MediaScannerConnection.scanFile(appContext, arrayOf(msg.optString("value")), null, null)
            }
        }
    }

    private fun readErrors(proc: Process) {
        val log = File(dataDir, "engine.log")
        if (log.length() > 512 * 1024) log.delete()
        try {
            BufferedReader(InputStreamReader(proc.errorStream, Charsets.UTF_8)).useLines { lines ->
                lines.forEach { line ->
                    Log.d(TAG, line)
                    try { log.appendText(line + "\n") } catch (_: Exception) {}
                }
            }
        } catch (_: Exception) {}
    }

    private fun failPending(message: String) {
        val ids = pending.keys.toList()
        for (id in ids) {
            val pageId = pending.remove(id) ?: continue
            listener?.onResult(pageId, JSONObject().put("error", message).toString())
        }
    }
}
