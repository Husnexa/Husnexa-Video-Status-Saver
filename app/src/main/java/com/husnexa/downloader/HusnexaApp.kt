package com.husnexa.downloader

import android.app.Application
import java.io.File
import java.io.PrintWriter
import java.io.StringWriter
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class HusnexaApp : Application() {
    override fun onCreate() {
        super.onCreate()
        installCrashLog()
        // Start unpacking and launching the engine while the page loads.
        Engine.start(this)
    }

    /**
     * Writes any crash to crash.log (kept on the phone) before Android closes the app, so a
     * user can send it with Settings → Share problem report. Nothing is uploaded anywhere.
     */
    private fun installCrashLog() {
        val previous = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, error ->
            try {
                val log = File(File(filesDir, "husnexa").apply { mkdirs() }, "crash.log")
                if (log.length() > 256 * 1024) log.delete()
                val trace = StringWriter().also { error.printStackTrace(PrintWriter(it)) }
                val time = SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(Date())
                log.appendText("[$time] v${BuildConfig.VERSION_NAME} thread=${thread.name}\n$trace\n")
            } catch (_: Throwable) {}
            previous?.uncaughtException(thread, error)
        }
    }
}
