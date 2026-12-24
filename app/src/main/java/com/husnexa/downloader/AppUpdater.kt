package com.husnexa.downloader

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL

/**
 * Updates the app itself from GitHub Releases (the APK build only; the Play Store build is
 * updated by the Play Store and has this switched off, see BuildConfig.SELF_UPDATE).
 *
 * A release counts when it has an .apk file attached, so the same repository can also hold
 * desktop (.exe) releases. Android itself refuses an update signed with a different key, so a
 * tampered APK cannot replace the app.
 */
object AppUpdater {

    /** The name every release's APK has. */
    private const val ASSET_NAME = "Husnexa-Video-Status-Saver.apk"

    @Volatile private var lastCheck: JSONObject? = null

    private fun get(url: String): String {
        val conn = URL(url).openConnection() as HttpURLConnection
        conn.connectTimeout = 8000
        conn.readTimeout = 8000
        conn.setRequestProperty("Accept", "application/vnd.github+json")
        conn.setRequestProperty("User-Agent", "Husnexa-Android")
        return conn.inputStream.bufferedReader().use { it.readText() }
    }

    /**
     * The newest release's tag, read from where github.com/…/releases/latest leads. Unlike the
     * API this has no hourly limit, which many phones behind one mobile network quickly use up.
     */
    fun latestTag(repo: String): String {
        val conn = URL("https://github.com/$repo/releases/latest").openConnection() as HttpURLConnection
        conn.connectTimeout = 8000
        conn.readTimeout = 8000
        conn.instanceFollowRedirects = false
        conn.setRequestProperty("User-Agent", "Husnexa-Android")
        try {
            return conn.getHeaderField("Location").orEmpty().substringAfter("/releases/tag/", "")
        } finally {
            conn.disconnect()
        }
    }

    fun versionOf(tag: String): String = Regex("""\d+(\.\d+)*""").find(tag)?.value ?: ""

    fun isNewer(latest: String, current: String): Boolean {
        val a = latest.split('.').map { it.toIntOrNull() ?: 0 }
        val b = current.split('.').map { it.toIntOrNull() ?: 0 }
        for (i in 0 until maxOf(a.size, b.size)) {
            val x = a.getOrElse(i) { 0 }
            val y = b.getOrElse(i) { 0 }
            if (x != y) return x > y
        }
        return false
    }

    fun check(): JSONObject {
        val current = BuildConfig.VERSION_NAME
        val result = JSONObject().put("current", current).put("latest", current).put("update_available", false)
            .put("can_auto_update", BuildConfig.SELF_UPDATE)
        if (!BuildConfig.SELF_UPDATE) return result
        return try {
            val releases = JSONArray(get("https://api.github.com/repos/${BuildConfig.UPDATE_REPO}/releases?per_page=15"))
            for (i in 0 until releases.length()) {
                val rel = releases.getJSONObject(i)
                if (rel.optBoolean("draft") || rel.optBoolean("prerelease")) continue
                val assets = rel.optJSONArray("assets") ?: continue
                val apk = (0 until assets.length()).map { assets.getJSONObject(it) }
                    .firstOrNull { it.optString("name").endsWith(".apk", ignoreCase = true) } ?: continue
                val latest = versionOf(rel.optString("tag_name")).ifEmpty { versionOf(apk.optString("name")) }
                result.put("latest", latest)
                    .put("update_available", isNewer(latest, current))
                    .put("notes", rel.optString("body").take(1500))
                    .put("asset_url", apk.optString("browser_download_url"))
                    .put("asset_name", apk.optString("name"))
                    .put("size_bytes", apk.optLong("size"))
                    .put("html_url", rel.optString("html_url"))
                break
            }
            lastCheck = result
            result
        } catch (e: Exception) {
            try {
                val repo = BuildConfig.UPDATE_REPO
                val latest = versionOf(latestTag(repo))
                check(latest.isNotEmpty())
                result.put("latest", latest)
                    .put("update_available", isNewer(latest, current))
                    .put("asset_url", "https://github.com/$repo/releases/latest/download/$ASSET_NAME")
                    .put("asset_name", ASSET_NAME)
                    .put("html_url", "https://github.com/$repo/releases/latest")
                lastCheck = result
                result
            } catch (e: Exception) {
                result.put("error", "Couldn't reach GitHub")
            }
        }
    }

    /** Downloads the APK from the latest check. progress(percent, message) is called as it goes. */
    fun download(ctx: Context, progress: (Int, String) -> Unit): JSONObject {
        val info = lastCheck ?: return JSONObject().put("error", "Check for updates first.")
        val url = info.optString("asset_url")
        if (!info.optBoolean("update_available") || url.isEmpty()) return JSONObject().put("error", "No update to download.")
        val expected = info.optLong("size_bytes")
        val dir = File(ctx.cacheDir, "updates").apply { mkdirs() }
        val out = File(dir, "Husnexa-${info.optString("latest")}.apk")
        // Already downloaded, e.g. before Android asked for the "install apps" permission.
        if (expected > 0 && out.length() == expected) return JSONObject().put("success", true).put("file_path", out.absolutePath)
        dir.listFiles()?.forEach { if (it != out) it.delete() }
        val part = File(dir, "update.part")
        return try {
            val conn = URL(url).openConnection() as HttpURLConnection
            conn.connectTimeout = 10000
            conn.readTimeout = 20000
            conn.instanceFollowRedirects = true
            conn.setRequestProperty("User-Agent", "Husnexa-Android")
            val total = conn.contentLengthLong.takeIf { it > 0 } ?: expected
            if (total > 0 && out.length() == total) {
                conn.disconnect()
                return JSONObject().put("success", true).put("file_path", out.absolutePath)
            }
            var done = 0L
            var lastPct = -1
            conn.inputStream.use { input ->
                part.outputStream().use { output ->
                    val buf = ByteArray(64 * 1024)
                    while (true) {
                        val n = input.read(buf)
                        if (n < 0) break
                        output.write(buf, 0, n)
                        done += n
                        val pct = if (total > 0) (done * 100 / total).toInt() else 0
                        if (pct != lastPct) {
                            lastPct = pct
                            progress(pct, "Downloading update… ${done / 1048576} / ${total / 1048576} MB")
                        }
                    }
                }
            }
            out.delete()
            if (total > 0 && part.length() != total || expected > 0 && part.length() != expected || !part.renameTo(out)) {
                part.delete()
                return JSONObject().put("error", "The download was incomplete. Please try again.")
            }
            JSONObject().put("success", true).put("file_path", out.absolutePath)
        } catch (e: Exception) {
            part.delete()
            JSONObject().put("error", "Download failed: ${e.message ?: "network error"}")
        }
    }

    /** Opens Android's installer for a downloaded update, or asks for the "install apps" permission first. */
    fun install(ctx: Context, path: String): JSONObject {
        val file = File(path)
        val updates = File(ctx.cacheDir, "updates").canonicalPath
        if (!file.isFile || !file.canonicalPath.startsWith(updates)) return JSONObject().put("error", "Update file not found.")
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !ctx.packageManager.canRequestPackageInstalls()) {
            ctx.startActivity(
                Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${ctx.packageName}"))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            )
            return JSONObject().put("needs_permission", true)
                .put("error", "Allow Husnexa to install updates, then tap Install again.")
        }
        val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.files", file)
        ctx.startActivity(
            Intent(Intent.ACTION_VIEW).setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        )
        return JSONObject().put("success", true)
    }
}
