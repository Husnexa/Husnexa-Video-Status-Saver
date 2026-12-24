package com.husnexa.downloader

import android.content.Context
import android.content.Intent
import android.os.Build
import java.io.File

/**
 * A plain-text problem report the user can share (WhatsApp, email…) when something breaks.
 * It holds versions and the recent engine/crash logs. Cookie files are never included.
 */
object Diagnostics {

    private fun tail(file: File, lines: Int): String =
        if (!file.isFile) "(none)" else file.readLines().takeLast(lines).joinToString("\n").ifBlank { "(empty)" }

    fun report(ctx: Context, ytdlpVersion: String): String {
        val data = Engine.dataDir
        val abi = Build.SUPPORTED_ABIS.firstOrNull() ?: "?"
        return buildString {
            appendLine("Husnexa problem report")
            appendLine("App: ${BuildConfig.VERSION_NAME} (${BuildConfig.VERSION_CODE}) ${BuildConfig.FLAVOR}")
            appendLine("Android: ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT}), $abi")
            appendLine("Phone: ${Build.MANUFACTURER} ${Build.MODEL}")
            appendLine("yt-dlp: $ytdlpVersion")
            appendLine("Engine: ${if (Engine.isReady) "running" else "not running"} ${Engine.engineInfo}")
            Engine.startError?.let { appendLine("Engine start error: $it") }
            appendLine()
            appendLine("== Errors (app.log) ==")
            appendLine(tail(File(data, "app.log"), 40))
            appendLine()
            appendLine("== Crashes (crash.log) ==")
            appendLine(tail(File(data, "crash.log"), 60))
            appendLine()
            appendLine("== Engine output (engine.log) ==")
            appendLine(tail(File(data, "engine.log"), 80))
        }.let(::scrub).take(60_000)
    }

    /** Leaves out what would show which videos the user downloaded: links, ids and file names. */
    private fun scrub(text: String): String = text
        .replace(Regex("""(https?://[^\s/?#"'<>]+)[^\s"'<>]*"""), "$1/…")
        .replace(Regex("""(\[(?!husnexa)[\w:+-]+]) [^\s:]+:"""), "$1 …:")
        .replace(Regex("""(with [\w ]+: ).+\.(mp4|mkv|webm|mov)"""), "$1<file>")
        .replace(Regex("""/(storage|sdcard|data)/[^\n]*?\.(mp4|mkv|webm|m4a|mp3|wav|part|jpg|png|vtt)\b"""), "<file>")

    fun shareIntent(text: String): Intent = Intent.createChooser(
        Intent(Intent.ACTION_SEND).setType("text/plain")
            .putExtra(Intent.EXTRA_SUBJECT, "Husnexa problem report")
            .putExtra(Intent.EXTRA_TEXT, text),
        "Share problem report"
    )
}
