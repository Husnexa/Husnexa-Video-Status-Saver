package com.husnexa.downloader

import android.Manifest
import android.annotation.SuppressLint
import android.app.DownloadManager
import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.media.RingtoneManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.DocumentsContract
import android.util.Log
import android.webkit.MimeTypeMap
import android.webkit.JavascriptInterface
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.view.textclassifier.TextClassifier
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.view.WindowCompat
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.webkit.WebViewAssetLoader
import com.yausername.youtubedl_android.YoutubeDL
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL

class MainActivity : ComponentActivity(), Engine.Listener {

    private lateinit var webView: WebView
    private lateinit var root: android.widget.FrameLayout
    @Volatile private var pageLoaded = false
    private var pendingSharedUrl: String? = null
    private var cookiePickerPageId: Int? = null

    private val cookiePicker = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        val pageId = cookiePickerPageId ?: return@registerForActivityResult
        cookiePickerPageId = null
        if (uri == null) {
            respond(pageId, JSONObject().put("error", "No file chosen"))
            return@registerForActivityResult
        }
        Thread {
            try {
                val dest = SignIn.importedFile
                contentResolver.openInputStream(uri)!!.use { input -> dest.outputStream().use { input.copyTo(it) } }
                SignIn.rebuild()
                // Tell the engine to use it, then answer the page.
                useCookieFile()
                respond(pageId, JSONObject().put("success", true).put("path", dest.absolutePath))
            } catch (e: Exception) {
                respond(pageId, JSONObject().put("error", e.message ?: "Could not read that file"))
            }
        }.start()
    }

    /** The page call waiting for the storage permission (Android 10 and older). */
    private var storagePageId: Int? = null
    private val permissionRequest = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        val pageId = storagePageId ?: return@registerForActivityResult
        storagePageId = null
        respond(pageId, storageAnswer())
    }

    /** Android 11+ needs no permission to save into Download/Husnexa. */
    private fun canSave() = Build.VERSION.SDK_INT > 29 ||
        ContextCompat.checkSelfPermission(this, Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED

    private fun storageAnswer(): JSONObject =
        if (canSave()) JSONObject().put("success", true)
        else JSONObject().put("error", "Husnexa needs the Storage permission to save files. If it doesn't ask again, allow it " +
            "in the phone's Settings → Apps → Husnexa Saver → Permissions.")

    /** Asks for the storage permission when it is missing, then answers the page. */
    private fun ensureStorage(pageId: Int) = runOnUiThread {
        if (canSave() || storagePageId != null) {
            respond(pageId, storageAnswer())
        } else {
            storagePageId = pageId
            permissionRequest.launch(arrayOf(
                Manifest.permission.WRITE_EXTERNAL_STORAGE, Manifest.permission.READ_EXTERNAL_STORAGE))
        }
    }

    /** In-app sign-in (LoginActivity): the page call waiting for it. */
    private var signInPageId: Int? = null
    private val signInLauncher = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { result ->
        val pageId = signInPageId ?: return@registerForActivityResult
        signInPageId = null
        val signedIn = result.data?.getBooleanExtra(LoginActivity.EXTRA_SIGNED_IN, false) == true
        if (signedIn) useCookieFile()
        respond(pageId, JSONObject().put("success", signedIn).put("signed_in", signedIn))
    }

    /** Makes the engine use cookies.txt (imported file + in-app sign-ins) when a site asks to sign in. */
    private fun useCookieFile() {
        Engine.call(-1, "save_settings", JSONArray().put(JSONObject().put("cookie_browser", "file").put("auto_cookies", true)))
    }

    /** WhatsApp status folder picker (Android 11+): the page call waiting for it, and for which app. */
    private var treePickerPending: Pair<Int, StatusSaver.App>? = null
    private val treePicker = registerForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri ->
        val (pageId, app) = treePickerPending ?: return@registerForActivityResult
        treePickerPending = null
        if (uri == null) {
            respond(pageId, JSONObject().put("error", "cancelled"))
            return@registerForActivityResult
        }
        val problem = try { StatusSaver.acceptTree(this, app, uri) } catch (e: Exception) { e.message ?: "Could not open that folder" }
        respond(pageId, if (problem == null) JSONObject().put("success", true) else JSONObject().put("error", problem))
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        SystemBars.edgeToEdge(this, light = true)
        super.onCreate(savedInstanceState)
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)

        val assetLoader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(this))
            // Previews of WhatsApp statuses, made on demand (this runs off the main thread).
            .addPathHandler("/status-thumb/") { path ->
                val file = StatusSaver.thumbnail(applicationContext, path.removeSuffix(".jpg"))
                if (file == null) WebResourceResponse("image/jpeg", null, 404, "Not Found", emptyMap(), null)
                else WebResourceResponse("image/jpeg", null, file.inputStream())
            }
            .build()

        webView = WebView(this).apply {
            setBackgroundColor(SystemBars.LIGHT_BG)
            overScrollMode = WebView.OVER_SCROLL_NEVER
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.allowFileAccess = false
            settings.mediaPlaybackRequiresUserGesture = true
            settings.textZoom = 100
            addJavascriptInterface(NativeBridge(), "HxNative")
            webViewClient = object : WebViewClient() {
                override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? =
                    assetLoader.shouldInterceptRequest(request.url)

                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                    val url = request.url
                    if (url.host == "appassets.androidplatform.net") return false
                    openExternal(url.toString())
                    return true
                }

                override fun onPageFinished(view: WebView, url: String) {
                    pageLoaded = true
                    if (Engine.isReady) onEngineReady()
                    pendingSharedUrl?.let { deliverSharedUrl(it) }
                    pendingSharedUrl = null
                }
            }
        }
        root = android.widget.FrameLayout(this).apply {
            setBackgroundColor(SystemBars.LIGHT_BG)
            addView(webView)
        }
        setContentView(root)
        SystemBars.padForInsets(root)

        // After an app update, drop the WebView's cached copies of the old page files.
        val prefs = getSharedPreferences("app", MODE_PRIVATE)
        if (prefs.getInt("ui_version", -1) != BuildConfig.VERSION_CODE) {
            webView.clearCache(true)
            prefs.edit().putInt("ui_version", BuildConfig.VERSION_CODE).apply()
        }

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                // Let the page go back a step first (close a dialog, return to the Download tab).
                // Otherwise keep running (downloads continue) and just go to the home screen.
                if (!pageLoaded) { moveTaskToBack(true); return }
                webView.evaluateJavascript("window.__hxBack ? window.__hxBack() : false") { handled ->
                    if (handled != "true") moveTaskToBack(true)
                }
            }
        })

        Engine.listener = this
        Engine.start(this)
        Thread { try { SignIn.migrate(); SignIn.rebuild() } catch (_: Exception) {} }.start()
        requestStartupPermissions()
        handleShareIntent(intent)
        webView.loadUrl("https://appassets.androidplatform.net/assets/www/index.html")
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleShareIntent(intent)
    }

    override fun onResume() {
        super.onResume()
        // Offer a link the user just copied in another app.
        evalJs("window.__hxResume && window.__hxResume()")
    }

    override fun onDestroy() {
        if (Engine.listener === this) Engine.listener = null
        webView.destroy()
        super.onDestroy()
    }

    private fun requestStartupPermissions() {
        val wanted = mutableListOf<String>()
        if (Build.VERSION.SDK_INT >= 33) wanted += Manifest.permission.POST_NOTIFICATIONS
        // Android 9 and 10 need storage permission to write Download/Husnexa and read WhatsApp statuses.
        if (Build.VERSION.SDK_INT <= 29) {
            wanted += Manifest.permission.WRITE_EXTERNAL_STORAGE
            wanted += Manifest.permission.READ_EXTERNAL_STORAGE
        }
        val missing = wanted.filter { ContextCompat.checkSelfPermission(this, it) != PackageManager.PERMISSION_GRANTED }
        if (missing.isNotEmpty()) permissionRequest.launch(missing.toTypedArray())
    }

    // ---------------------------------------------------------------- share intent

    private fun handleShareIntent(intent: Intent?) {
        if (intent?.action != Intent.ACTION_SEND) return
        val text = intent.getStringExtra(Intent.EXTRA_TEXT) ?: return
        val url = URL_REGEX.find(text)?.value ?: return
        if (pageLoaded) deliverSharedUrl(url) else pendingSharedUrl = url
        intent.action = null
    }

    private fun deliverSharedUrl(url: String) {
        evalJs("window.__hxSharedLink && window.__hxSharedLink(${JSONObject.quote(url)})")
    }

    // ---------------------------------------------------------------- Engine.Listener

    override fun onEngineReady() {
        evalJs("window.__hxReady && window.__hxReady()")
    }

    override fun onResult(pageId: Int, json: String) {
        if (pageId < 0) return
        evalJs("window.__hxResolve($pageId, ${JSONObject.quote(json)})")
    }

    override fun onJs(code: String) = evalJs(code)

    private fun evalJs(code: String) {
        if (!pageLoaded) return
        webView.post { webView.evaluateJavascript(code, null) }
    }

    private fun respond(pageId: Int, value: Any?) {
        val json = when (value) {
            null -> "null"
            is String -> JSONObject.quote(value)
            else -> value.toString()
        }
        onResult(pageId, json)
    }

    // ---------------------------------------------------------------- page calls

    /** Exposed to the page as window.HxNative. */
    inner class NativeBridge {
        @JavascriptInterface
        fun call(pageId: Int, method: String, argsJson: String) {
            // The WebView's bridge thread has no context class loader, and the threads started
            // from here inherit that. Libraries that load classes through it (commons-io inside
            // the yt-dlp updater) then crash the app, so give it the app's class loader.
            if (Thread.currentThread().contextClassLoader == null) {
                Thread.currentThread().contextClassLoader = this@MainActivity.classLoader
            }
            val args = try { JSONArray(argsJson) } catch (_: Exception) { JSONArray() }
            try {
                if (!handleNative(pageId, method, args)) Engine.call(pageId, method, args)
            } catch (e: Exception) {
                Log.e("Husnexa", "call $method failed", e)
                respond(pageId, JSONObject().put("error", e.message ?: e.toString()))
            }
        }
    }

    /** Answers the calls that need Android itself. Returns false for calls meant for the engine. */
    private fun handleNative(pageId: Int, method: String, args: JSONArray): Boolean {
        when (method) {
            "get_clipboard_text" -> runOnUiThread { respond(pageId, clipboardText()) }
            "check_clipboard_url" -> runOnUiThread {
                val url = newClipboardText().trim().takeIf { it.startsWith("http://") || it.startsWith("https://") }
                    ?.let { URL_REGEX.find(it)?.value }
                respond(pageId, if (url != null) JSONObject().put("has_url", true).put("url", url)
                                else JSONObject().put("has_url", false))
            }
            "select_directory" -> {
                runOnUiThread { Toast.makeText(this, "Downloads are saved in Download/Husnexa", Toast.LENGTH_SHORT).show() }
                respond(pageId, "")
            }
            "open_directory", "open_download_dir", "show_in_folder" -> runOnUiThread {
                respond(pageId, JSONObject().put("success", openDownloadFolder()))
            }
            "open_extension_folder" -> respond(pageId, JSONObject().put("error",
                "Not needed on Android. In YouTube or any app, tap Share → Husnexa."))
            "play_file" -> runOnUiThread { respond(pageId, playFile(args.optString(0))) }
            "open_url" -> runOnUiThread { respond(pageId, openExternal(args.optString(0))) }
            "play_completion_sound" -> {
                try {
                    RingtoneManager.getRingtone(this, RingtoneManager.getDefaultUri(RingtoneManager.TYPE_NOTIFICATION))?.play()
                } catch (_: Exception) {}
                respond(pageId, JSONObject().put("success", true))
            }
            "import_cookies" -> runOnUiThread {
                cookiePickerPageId = pageId
                cookiePicker.launch(arrayOf("text/plain", "text/*", "application/octet-stream"))
            }
            "get_versions" -> respond(pageId, JSONObject()
                .put("app_version", BuildConfig.VERSION_NAME)
                .put("ytdlp_version", ytdlpVersion())
                .put("ytdlp_is_custom", false)
                .put("self_update", BuildConfig.SELF_UPDATE))
            "check_updates" -> Thread { respond(pageId, checkUpdates()) }.start()
            "check_updates_async" -> {
                respond(pageId, JSONObject().put("started", true))
                Thread {
                    val res = checkUpdates()
                    evalJs("window.onBackgroundUpdateCheck && window.onBackgroundUpdateCheck($res)")
                }.start()
            }
            // Replaces yt-dlp and restarts only the Python engine, once nothing is running.
            "update_ytdlp" -> Thread {
                val res = try {
                    val updated = Engine.update(applicationContext) {
                        evalJs("window.update_ytdlp_progress && window.update_ytdlp_progress(40, 'Downloading the newest yt-dlp...')")
                        YoutubeDL.getInstance().updateYoutubeDL(applicationContext, YoutubeDL.UpdateChannel.STABLE)
                    }
                    if (updated) JSONObject().put("success", true).put("version", YoutubeDL.getInstance().version(applicationContext) ?: ytdlpVersion())
                    else JSONObject().put("busy", true).put("error", "Something is still running. Try again when it is finished.")
                } catch (e: Throwable) {
                    // Errors too: a failed update must never close the app.
                    Log.e("Husnexa", "yt-dlp update failed", e)
                    JSONObject().put("error", e.message ?: "Update failed")
                }
                respond(pageId, res)
            }.start()
            "ensure_storage" -> ensureStorage(pageId)
            "restart_app" -> {
                respond(pageId, JSONObject().put("restarting", true))
                Engine.restart(applicationContext)
                runOnUiThread { pageLoaded = false; webView.reload() }
            }
            // ---- app self-update (GitHub APK build)
            "app_update_check" -> Thread { respond(pageId, AppUpdater.check()) }.start()
            "app_update_download" -> Thread {
                respond(pageId, AppUpdater.download(applicationContext) { pct, msg ->
                    evalJs("window.update_app_progress && window.update_app_progress($pct, ${JSONObject.quote(msg)})")
                })
            }.start()
            "app_update_install" -> runOnUiThread {
                respond(pageId, try { AppUpdater.install(this, args.optString(0)) }
                                catch (e: Exception) { JSONObject().put("error", e.message ?: "Could not open the installer") })
            }
            "download_app_update", "apply_app_update" -> respond(pageId, JSONObject().put("error",
                "Use Settings → App update."))
            // ---- in-app sign-in
            "signin_list" -> respond(pageId, SignIn.list())
            "signin_start" -> runOnUiThread {
                val site = SignIn.site(args.optString(0))
                if (site == null) {
                    respond(pageId, JSONObject().put("error", "Unknown site"))
                } else {
                    signInPageId = pageId
                    signInLauncher.launch(Intent(this, LoginActivity::class.java).putExtra(LoginActivity.EXTRA_SITE, site.id))
                }
            }
            "signin_out" -> {
                runOnUiThread {
                    SignIn.site(args.optString(0))?.let(SignIn::signOut)
                    respond(pageId, JSONObject().put("success", true))
                }
            }
            "share_diagnostics" -> Thread {
                val text = Diagnostics.report(applicationContext, ytdlpVersion())
                runOnUiThread {
                    val ok = try { startActivity(Diagnostics.shareIntent(text)); true } catch (_: Exception) { false }
                    respond(pageId, JSONObject().put("success", ok))
                }
            }.start()
            "cookies_clear_imported" -> {
                SignIn.importedFile.delete()
                SignIn.rebuild()
                respond(pageId, JSONObject().put("success", true))
            }
            "set_system_bars" -> runOnUiThread {
                val light = args.optString(0) == "light"
                webView.setBackgroundColor(if (light) SystemBars.LIGHT_BG else SystemBars.DARK_BG)
                SystemBars.applyTheme(this, root, light)
                respond(pageId, JSONObject().put("success", true))
            }
            // ---- WhatsApp status saver
            "status_state" -> respond(pageId, StatusSaver.state(this, StatusSaver.app(args.optString(0))))
            "status_grant" -> runOnUiThread {
                val app = StatusSaver.app(args.optString(0))
                if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
                    ensureStorage(pageId)
                } else {
                    treePickerPending = pageId to app
                    try {
                        treePicker.launch(StatusSaver.initialUri(app))
                    } catch (e: Exception) {
                        treePickerPending = null
                        respond(pageId, JSONObject().put("error", "This phone has no folder picker"))
                    }
                }
            }
            "status_list" -> Thread {
                respond(pageId, try {
                    StatusSaver.list(applicationContext, StatusSaver.app(args.optString(0)), args.optBoolean(1, false))
                } catch (e: Exception) { JSONObject().put("error", e.message ?: "Could not read statuses") })
            }.start()
            "status_hide" -> {
                val n = StatusSaver.hide(applicationContext, StatusSaver.app(args.optString(0)), args.optJSONArray(1) ?: JSONArray())
                respond(pageId, JSONObject().put("hidden", n))
            }
            "status_unhide_all" -> {
                StatusSaver.unhideAll(applicationContext, StatusSaver.app(args.optString(0)))
                respond(pageId, JSONObject().put("success", true))
            }
            "status_save" -> Thread {
                respond(pageId, StatusSaver.save(applicationContext, args.optJSONArray(0) ?: JSONArray()))
            }.start()
            "status_open" -> runOnUiThread {
                val intent = StatusSaver.viewIntent(this, args.optString(0))
                val ok = try { intent?.let { startActivity(Intent.createChooser(it, "Open with")) } != null } catch (_: Exception) { false }
                respond(pageId, JSONObject().put("success", ok))
            }
            "status_open_app" -> runOnUiThread {
                val app = StatusSaver.app(args.optString(0))
                val launch = packageManager.getLaunchIntentForPackage(app.pkg)
                val ok = try { launch?.let { startActivity(it) } != null } catch (_: Exception) { false }
                respond(pageId, JSONObject().put("success", ok))
            }
            "toast" -> runOnUiThread {
                Toast.makeText(this, args.optString(0), Toast.LENGTH_SHORT).show()
                respond(pageId, JSONObject().put("success", true))
            }
            else -> return false
        }
        return true
    }

    private var clipSeen = 0L
    private var clipText = ""

    /**
     * The copied text, read at most once per copy. Android 12+ shows "pasted from your clipboard"
     * every time an app reads it, so first look at the description (which is silent): skip what
     * was read before and what Android says is not a link.
     */
    private fun newClipboardText(): String {
        if (Build.VERSION.SDK_INT >= 26) try {
            val about = getSystemService(ClipboardManager::class.java).primaryClipDescription ?: return ""
            if (about.timestamp != 0L && about.timestamp == clipSeen) return clipText
            if (Build.VERSION.SDK_INT >= 31 && about.classificationStatus == ClipDescription.CLASSIFICATION_COMPLETE &&
                about.getConfidenceScore(TextClassifier.TYPE_URL) < 0.3f) return ""
            clipSeen = about.timestamp
        } catch (_: Exception) {}
        clipText = clipboardText()
        return clipText
    }

    private fun clipboardText(): String = try {
        val cm = getSystemService(ClipboardManager::class.java)
        cm.primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this)?.toString() ?: ""
    } catch (_: Exception) { "" }

    private fun ytdlpVersion(): String =
        (try { YoutubeDL.getInstance().version(applicationContext) } catch (_: Exception) { null })
            ?: Engine.engineInfo.optString("ytdlp_version", "")

    private fun openDownloadFolder(): Boolean {
        val docUri = Uri.parse("content://com.android.externalstorage.documents/document/primary%3ADownload%2FHusnexa")
        val attempts = listOf(
            Intent(Intent.ACTION_VIEW).setDataAndType(docUri, DocumentsContract.Document.MIME_TYPE_DIR)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION),
            Intent(DownloadManager.ACTION_VIEW_DOWNLOADS),
        )
        for (intent in attempts) {
            try {
                startActivity(intent)
                return true
            } catch (_: Exception) {}
        }
        Toast.makeText(this, "Your files are in Download/Husnexa", Toast.LENGTH_LONG).show()
        return false
    }

    private fun playFile(path: String): JSONObject {
        val file = File(path)
        if (path.isBlank() || !file.isFile) return JSONObject().put("error", "File not found on disk")
        // The page may only open files this app saved.
        if (!file.canonicalPath.startsWith(Engine.downloadDir.canonicalPath + File.separator))
            return JSONObject().put("error", "File not found on disk")
        val ext = file.extension.lowercase()
        val mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext)
            ?: if (ext in AUDIO_EXTENSIONS) "audio/*" else "video/*"
        return try {
            val uri = FileProvider.getUriForFile(this, "$packageName.files", file)
            startActivity(
                Intent.createChooser(
                    Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION),
                    "Play with"
                )
            )
            JSONObject().put("success", true)
        } catch (e: Exception) {
            JSONObject().put("error", "No app found to play this file")
        }
    }

    private fun openExternal(url: String): Boolean {
        if (!url.startsWith("https://") && !url.startsWith("http://")) return false
        return try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
            true
        } catch (_: Exception) { false }
    }

    private fun checkUpdates(): JSONObject {
        val current = ytdlpVersion()
        val ytdlp = JSONObject().put("current", current)
        try {
            val conn = URL("https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest").openConnection() as HttpURLConnection
            conn.connectTimeout = 5000
            conn.readTimeout = 5000
            conn.setRequestProperty("Accept", "application/vnd.github+json")
            conn.setRequestProperty("User-Agent", "Husnexa-Android")
            val body = conn.inputStream.bufferedReader().use { it.readText() }
            val latest = JSONObject(body).optString("tag_name").removePrefix("v")
            ytdlp.put("latest", latest).put("update_available", isNewer(latest, current))
        } catch (e: Exception) {
            try {
                val latest = AppUpdater.latestTag("yt-dlp/yt-dlp").removePrefix("v")
                check(latest.isNotEmpty())
                ytdlp.put("latest", latest).put("update_available", isNewer(latest, current))
            } catch (e: Exception) {
                ytdlp.put("error", "Couldn't reach GitHub")
            }
        }
        return JSONObject().put("ytdlp", ytdlp).put("app", AppUpdater.check())
    }

    private fun isNewer(latest: String, current: String): Boolean {
        if (latest.isBlank() || current.isBlank()) return false
        val a = latest.split('.').map { it.toIntOrNull() ?: 0 }
        val b = current.split('.').map { it.toIntOrNull() ?: 0 }
        for (i in 0 until maxOf(a.size, b.size)) {
            val x = a.getOrElse(i) { 0 }
            val y = b.getOrElse(i) { 0 }
            if (x != y) return x > y
        }
        return false
    }

    companion object {
        private val URL_REGEX = Regex("""https?://[^\s<>"]+""")
        private val AUDIO_EXTENSIONS = setOf("mp3", "m4a", "wav", "ogg", "opus", "flac", "aac")
    }
}
