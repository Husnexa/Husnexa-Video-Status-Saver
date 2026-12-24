package com.husnexa.downloader

import android.Manifest
import android.content.pm.PackageManager
import androidx.core.content.ContextCompat
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.MediaMetadataRetriever
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.provider.DocumentsContract
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.InputStream
import java.security.MessageDigest
import java.util.concurrent.ConcurrentHashMap

/**
 * Reads the WhatsApp / WhatsApp Business ".Statuses" folder and copies statuses out of it.
 *
 * WhatsApp keeps the statuses you have viewed for 24 hours in
 *   Android/media/com.whatsapp/WhatsApp/Media/.Statuses            (Android 11+, and newer WhatsApp)
 *   WhatsApp/Media/.Statuses                                       (older phones / older WhatsApp)
 * On Android 11+ apps can only read that folder after the user picks it once in the system
 * folder picker (no "all files" permission needed). Older Android reads it as plain files.
 */
object StatusSaver {

    data class App(val id: String, val pkg: String, val folder: String, val label: String)

    val APPS = listOf(
        App("whatsapp", "com.whatsapp", "WhatsApp", "WhatsApp"),
        App("business", "com.whatsapp.w4b", "WhatsApp Business", "WhatsApp Business"),
    )

    private data class Item(
        val key: String, val name: String, val video: Boolean, val size: Long, val time: Long,
        val uri: Uri?, val file: File?,
    )

    private val items = ConcurrentHashMap<String, Item>()
    private const val PREFS = "status_saver"
    private val VIDEO_EXT = setOf("mp4", "3gp", "mkv", "webm", "mov")
    private val IMAGE_EXT = setOf("jpg", "jpeg", "png", "webp", "gif")

    fun app(id: String) = APPS.firstOrNull { it.id == id } ?: APPS[0]

    private val useTree get() = Build.VERSION.SDK_INT >= Build.VERSION_CODES.R

    val saveDir: File get() = File(Engine.downloadDir, "Status")

    fun isInstalled(ctx: Context, app: App): Boolean = try {
        ctx.packageManager.getPackageInfo(app.pkg, 0); true
    } catch (_: Exception) { false }

    // ------------------------------------------------------------ access

    /** Where the folder picker should open for this app (Android 11+). */
    fun initialUri(app: App): Uri = DocumentsContract.buildDocumentUri(
        "com.android.externalstorage.documents",
        "primary:Android/media/${app.pkg}/${app.folder}/Media/.Statuses"
    )

    private fun savedTree(ctx: Context, app: App): Uri? =
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("tree_${app.id}", null)?.let(Uri::parse)

    fun hasAccess(ctx: Context, app: App): Boolean {
        if (!useTree) return ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_EXTERNAL_STORAGE) ==
            PackageManager.PERMISSION_GRANTED
        val tree = savedTree(ctx, app) ?: return false
        // A folder picked before the stricter check (e.g. WhatsApp/Media) must be picked again.
        if (!isStatusesTree(app, DocumentsContract.getTreeDocumentId(tree))) return false
        return ctx.contentResolver.persistedUriPermissions.any { it.uri == tree && it.isReadPermission }
    }

    /** Keeps access to the folder the user picked. Returns an error message, or null when it is right. */
    /** True only for WhatsApp's (or WhatsApp Business's) own ".../<folder>/Media/.Statuses" folder. */
    private fun isStatusesTree(app: App, docId: String) =
        docId.substringAfter(':').endsWith("${app.folder}/Media/.Statuses", ignoreCase = true)

    fun acceptTree(ctx: Context, app: App, tree: Uri): String? {
        val docId = DocumentsContract.getTreeDocumentId(tree)
        if (!isStatusesTree(app, docId)) {
            return "Please choose ${app.label}'s .Statuses folder (it opens there — just tap \"Use this folder\")."
        }
        ctx.contentResolver.takePersistableUriPermission(tree, Intent.FLAG_GRANT_READ_URI_PERMISSION)
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString("tree_${app.id}", tree.toString()).apply()
        return null
    }

    // ------------------------------------------------------------ listing

    fun state(ctx: Context, app: App): JSONObject = JSONObject()
        .put("app", app.id)
        .put("label", app.label)
        .put("installed", isInstalled(ctx, app))
        .put("granted", hasAccess(ctx, app))
        .put("needs_picker", useTree)

    // ------------------------------------------------------------ cleared (hidden) statuses
    //
    // The statuses belong to WhatsApp (it deletes them after 24 hours), so "Clear" only hides
    // them in this app. Hidden file names are kept per app and forgotten once WhatsApp removes
    // the file, so the list never grows.

    private fun hiddenKey(app: App) = "hidden_${app.id}"

    private fun hidden(ctx: Context, app: App): MutableSet<String> =
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getStringSet(hiddenKey(app), emptySet())!!.toMutableSet()

    private fun saveHidden(ctx: Context, app: App, names: Set<String>) {
        ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putStringSet(hiddenKey(app), names).apply()
    }

    /** Hides these statuses (by key from the last listing). Returns how many were hidden. */
    fun hide(ctx: Context, app: App, keys: JSONArray): Int {
        val names = hidden(ctx, app)
        var n = 0
        for (i in 0 until keys.length()) {
            val item = items[keys.optString(i)] ?: continue
            if (names.add(item.name)) n++
        }
        saveHidden(ctx, app, names)
        return n
    }

    fun unhideAll(ctx: Context, app: App) = saveHidden(ctx, app, emptySet())

    fun list(ctx: Context, app: App, showHidden: Boolean = false): JSONObject {
        if (!hasAccess(ctx, app)) return JSONObject().put("error", "no_access")
        val all = if (useTree) listTree(ctx, app) else listFiles(app)
        val hiddenNames = hidden(ctx, app)
        // Forget hidden names WhatsApp has already deleted.
        val present = all.map { it.name }.toSet()
        if (hiddenNames.retainAll(present)) saveHidden(ctx, app, hiddenNames)
        val hiddenCount = all.count { it.name in hiddenNames }
        val found = if (showHidden) all else all.filter { it.name !in hiddenNames }
        val saved = saveDir.list()?.toSet() ?: emptySet()
        val arr = JSONArray()
        for (it in found.sortedByDescending { it.time }) {
            items[it.key] = it
            arr.put(JSONObject()
                .put("key", it.key)
                .put("name", it.name)
                .put("video", it.video)
                .put("size", it.size)
                .put("time", it.time)
                .put("saved", it.name in saved)
                .put("hidden", it.name in hiddenNames)
                .put("thumb", "/status-thumb/${it.key}.jpg"))
        }
        return JSONObject().put("items", arr).put("hidden_count", hiddenCount)
    }

    private fun kind(name: String, mime: String?): Boolean? {
        val ext = name.substringAfterLast('.', "").lowercase()
        return when {
            mime?.startsWith("video/") == true || ext in VIDEO_EXT -> true
            mime?.startsWith("image/") == true || ext in IMAGE_EXT -> false
            else -> null
        }
    }

    /**
     * WhatsApp names media it receives in chats like "VID-20261201-WA0003.mp4" or
     * "IMG-20261201-WA0012.jpg"; status files have random names. A chat file is never a status,
     * so it is left out even if a phone's file provider returns it.
     */
    private val CHAT_MEDIA_NAME = Regex("""^(IMG|VID|AUD|PTT|STK|DOC|GIF)-\d{8}-WA\d+""", RegexOption.IGNORE_CASE)

    private fun isChatMedia(name: String) = CHAT_MEDIA_NAME.containsMatchIn(name)

    /** Counts of files left out in the last listing, written to the problem report's log. */
    private fun logSkipped(chat: Int, outside: Int) {
        if (chat == 0 && outside == 0) return
        try {
            java.io.File(Engine.dataDir, "app.log")
                .appendText("Status saver: left out $chat chat file(s) and $outside file(s) outside .Statuses\n")
        } catch (_: Exception) {}
    }

    private fun listTree(ctx: Context, app: App): List<Item> {
        val tree = savedTree(ctx, app) ?: return emptyList()
        val treeId = DocumentsContract.getTreeDocumentId(tree)
        val children = DocumentsContract.buildChildDocumentsUriUsingTree(tree, treeId)
        val out = mutableListOf<Item>()
        var skippedChat = 0
        var skippedOutside = 0
        ctx.contentResolver.query(
            children,
            arrayOf(
                DocumentsContract.Document.COLUMN_DOCUMENT_ID, DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                DocumentsContract.Document.COLUMN_MIME_TYPE, DocumentsContract.Document.COLUMN_SIZE,
                DocumentsContract.Document.COLUMN_LAST_MODIFIED,
            ), null, null, null
        )?.use { c ->
            while (c.moveToNext()) {
                val docId = c.getString(0) ?: continue
                val name = c.getString(1) ?: continue
                if (name.startsWith(".")) continue
                // Only files directly inside the .Statuses folder. Some phones' file providers
                // also return documents from elsewhere (e.g. the chat media folders).
                val parent = docId.substringBeforeLast('/', "")
                if (parent != treeId) { skippedOutside++; continue }
                if (isChatMedia(name)) { skippedChat++; continue }
                val video = kind(name, c.getString(2)) ?: continue
                val uri = DocumentsContract.buildDocumentUriUsingTree(tree, docId)
                out += Item(keyOf(uri.toString()), name, video, c.getLong(3), c.getLong(4), uri, null)
            }
        }
        logSkipped(skippedChat, skippedOutside)
        return out
    }

    private fun listFiles(app: App): List<Item> {
        val root = Environment.getExternalStorageDirectory()
        val dirs = listOf(
            File(root, "Android/media/${app.pkg}/${app.folder}/Media/.Statuses"),
            File(root, "${app.folder}/Media/.Statuses"),
        )
        return dirs.flatMap { dir ->
            dir.listFiles().orEmpty().mapNotNull { f ->
                if (!f.isFile || f.name.startsWith(".") || isChatMedia(f.name)) return@mapNotNull null
                val video = kind(f.name, null) ?: return@mapNotNull null
                Item(keyOf(f.absolutePath), f.name, video, f.length(), f.lastModified(), null, f)
            }
        }
    }

    private fun keyOf(s: String): String =
        MessageDigest.getInstance("MD5").digest(s.toByteArray()).joinToString("") { "%02x".format(it) }.take(20)

    private fun open(ctx: Context, item: Item): InputStream? =
        item.uri?.let { ctx.contentResolver.openInputStream(it) } ?: item.file?.inputStream()

    // ------------------------------------------------------------ thumbnails

    /** A small JPEG preview of a status, cached on disk. Called from the WebView's loader thread. */
    fun thumbnail(ctx: Context, key: String): File? {
        val item = items[key] ?: return null
        val dir = File(ctx.cacheDir, "status_thumbs").apply { mkdirs() }
        val out = File(dir, "$key.jpg")
        if (out.isFile && out.length() > 0) return out
        val bmp = try {
            if (item.video) videoFrame(ctx, item) else scaledImage(ctx, item)
        } catch (_: Exception) { null } ?: return null
        out.outputStream().use { bmp.compress(Bitmap.CompressFormat.JPEG, 78, it) }
        bmp.recycle()
        return out
    }

    private fun scaledImage(ctx: Context, item: Item): Bitmap? {
        val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        open(ctx, item)?.use { BitmapFactory.decodeStream(it, null, bounds) }
        var sample = 1
        while (bounds.outWidth / (sample * 2) >= 320 && bounds.outHeight / (sample * 2) >= 320) sample *= 2
        return open(ctx, item)?.use { BitmapFactory.decodeStream(it, null, BitmapFactory.Options().apply { inSampleSize = sample }) }
    }

    private fun videoFrame(ctx: Context, item: Item): Bitmap? {
        val r = MediaMetadataRetriever()
        try {
            if (item.uri != null) r.setDataSource(ctx, item.uri) else r.setDataSource(item.file!!.absolutePath)
            val frame = r.getFrameAtTime(500_000, MediaMetadataRetriever.OPTION_CLOSEST_SYNC) ?: return null
            val scale = 360f / maxOf(frame.width, frame.height)
            if (scale >= 1f) return frame
            val small = Bitmap.createScaledBitmap(frame, (frame.width * scale).toInt(), (frame.height * scale).toInt(), true)
            if (small !== frame) frame.recycle()
            return small
        } finally {
            try { r.release() } catch (_: Exception) {}
        }
    }

    // ------------------------------------------------------------ save & open

    fun save(ctx: Context, keys: JSONArray): JSONObject {
        saveDir.mkdirs()
        var saved = 0
        val paths = JSONArray()
        var error: String? = null
        for (i in 0 until keys.length()) {
            val item = items[keys.optString(i)] ?: continue
            val dest = File(saveDir, item.name)
            try {
                if (!dest.exists()) {
                    val tmp = File(saveDir, item.name + ".part")
                    open(ctx, item)?.use { input -> tmp.outputStream().use { input.copyTo(it) } }
                        ?: throw IllegalStateException("Could not read the status")
                    if (!tmp.renameTo(dest)) { tmp.copyTo(dest, true); tmp.delete() }
                    if (item.time > 0) dest.setLastModified(item.time)
                }
                saved++
                paths.put(dest.absolutePath)
            } catch (e: Exception) {
                error = e.message ?: "Could not save"
            }
        }
        if (paths.length() > 0) {
            val arr = Array(paths.length()) { paths.getString(it) }
            MediaScannerConnection.scanFile(ctx, arr, null, null)
        }
        return JSONObject().put("saved", saved).put("paths", paths).apply { error?.let { put("error", it) } }
    }

    /** An intent that shows the status in the phone's viewer/player. */
    fun viewIntent(ctx: Context, key: String): Intent? {
        val item = items[key] ?: return null
        val mime = if (item.video) "video/*" else "image/*"
        val uri = item.uri ?: androidx.core.content.FileProvider.getUriForFile(ctx, "${ctx.packageName}.files", item.file!!)
        return Intent(Intent.ACTION_VIEW).setDataAndType(uri, mime).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }
}
