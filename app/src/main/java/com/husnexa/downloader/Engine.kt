package com.husnexa.downloader

import android.content.Context
import android.media.MediaScannerConnection
import android.os.Environment
import android.os.SystemClock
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
    private const val HOLD_MS = 45_000L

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

    /** A page call waiting for the engine: it is still starting, or being updated. */
    private class Waiting(val pageId: Int, val method: String, val args: JSONArray)
    private val waiting = ArrayList<Waiting>()
    /** While yt-dlp is being replaced, new calls wait here instead of failing (see update). */
    @Volatile private var holdUntil = 0L
    @Volatile private var busy = false
    @Volatile private var lastBusy = 0L

    /** True when nothing is being read or downloaded, so the engine may be restarted. */
    val isIdle: Boolean
        get() = pending.isEmpty() && !busy && SystemClock.elapsedRealtime() - lastBusy > 3000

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
                flushWaiting()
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
        setBusy(false)
        failPending("The engine was restarted.")
        stopping = false
    }

    /**
     * Runs replace (which swaps yt-dlp for a newer one) and restarts the engine, without
     * interrupting anything: it refuses while something is running, and links pasted meanwhile
     * wait and are read by the new engine. Returns false when the engine is not idle.
     */
    fun update(context: Context, replace: () -> Unit): Boolean {
        synchronized(waiting) {
            if (!isReady || !isIdle) return false
            holdUntil = SystemClock.elapsedRealtime() + HOLD_MS
        }
        // A very slow download must not keep the user waiting: let the calls through after a while.
        Thread({
            Thread.sleep(HOLD_MS + 100)
            flushWaiting()
        }, "engine-hold").apply { isDaemon = true }.start()
        try {
            replace()
            while (!isIdle) Thread.sleep(1000)
            restart(context)
        } finally {
            holdUntil = 0L
            flushWaiting()
        }
        return true
    }

    private fun setBusy(value: Boolean) {
        if (busy && !value) lastBusy = SystemClock.elapsedRealtime()
        busy = value
        DownloadService.setBusy(appContext, value)
    }

    private fun flushWaiting() {
        val calls = synchronized(waiting) {
            if (mustWait()) return
            ArrayList(waiting).also { waiting.clear() }
        }
        calls.forEach { send(it.pageId, it.method, it.args) }
    }

    private fun mustWait() =
        SystemClock.elapsedRealtime() < holdUntil || (!isReady && startError == null)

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
        synchronized(waiting) {
            if (mustWait()) {
                waiting.add(Waiting(pageId, method, args))
                return
            }
        }
        send(pageId, method, args)
    }

    private fun send(pageId: Int, method: String, args: JSONArray) {
        val id = nextId.getAndIncrement()
        pending[id] = pageId
        if (!write(id, method, args)) {
            pending.remove(id)
            val msg = startError ?: "The download engine is still starting. Try again in a moment."
            listener?.onResult(pageId, JSONObject().put("error", msg).toString())
        }
    }

    /** Calls Python without waiting for an answer. */
    private fun tell(method: String, args: JSONArray) = write(nextId.getAndIncrement(), method, args)

    private fun write(id: Int, method: String, args: JSONArray): Boolean {
        val line = JSONObject().put("id", id).put("method", method).put("args", args).toString()
        return try {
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
            setBusy(false)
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
                    flushWaiting()
                }
                "busy" -> setBusy(msg.optBoolean("value"))
                "open_page" -> msg.optJSONObject("value")?.let { page ->
                    PageReader.read(appContext, page.optString("url")) { status, url, html ->
                        Thread({ tell("page_opened", JSONArray().put(page.optInt("id")).put(status).put(url).put(html)) }, "page-result").start()
                    }
                }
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
