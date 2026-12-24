package com.husnexa.downloader

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat

/**
 * Keeps the app alive with a progress notification while a download runs, so Android
 * does not stop the engine when the user leaves the app.
 */
class DownloadService : Service() {

    private var wakeLock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC else 0
        try {
            ServiceCompat.startForeground(this, NOTIFICATION_ID, build(this, lastPercent), type)
        } catch (e: Exception) {
            stopSelf()
            return START_NOT_STICKY
        }
        inForeground = true
        if (wakeLock == null) {
            wakeLock = (getSystemService(POWER_SERVICE) as PowerManager)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "husnexa:download")
                .apply { setReferenceCounted(false); acquire(6 * 60 * 60 * 1000L) }
        }
        return START_NOT_STICKY
    }

    /**
     * Android 15+ allows a "data sync" foreground service about 6 hours a day. When that runs out
     * the service must stop within seconds or the app is crashed, so stop it here. A download
     * that is still running carries on while the app is open.
     */
    override fun onTimeout(startId: Int, fgsType: Int) {
        busy = false
        ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        wakeLock?.let { if (it.isHeld) it.release() }
        wakeLock = null
        running = false
        inForeground = false
        super.onDestroy()
    }

    companion object {
        private const val CHANNEL_ID = "downloads"
        private const val NOTIFICATION_ID = 42
        private const val STOP_DELAY_MS = 2000L
        private val PERCENT = Regex("""^window\.update_progress\(([\d.]+)""")

        @Volatile private var busy = false
        @Volatile private var lastPercent = -1
        @Volatile private var lastPost = 0L

        // Only touched on the main thread.
        private var running = false
        private var inForeground = false
        private val main = Handler(Looper.getMainLooper())
        private var stopTask: Runnable? = null

        /**
         * Starts the service with the first download and stops it a moment after the last one.
         * Between two queue jobs the engine is idle for an instant; the delay keeps the same
         * service (and its wake lock) running then. Android would not allow starting a new one
         * while the app is in the background.
         */
        fun setBusy(context: Context, value: Boolean) {
            val ctx = context.applicationContext
            main.post {
                if (busy == value) return@post
                busy = value
                lastPercent = -1
                stopTask?.let(main::removeCallbacks)
                stopTask = null
                if (!value) {
                    scheduleStop(ctx)
                } else if (!running) {
                    try {
                        ensureChannel(ctx)
                        ContextCompat.startForegroundService(ctx, Intent(ctx, DownloadService::class.java))
                        running = true
                    } catch (_: Exception) {
                        // Android may refuse to start a service while the app is in the background.
                    }
                }
            }
        }

        private fun scheduleStop(ctx: Context) {
            val task = object : Runnable {
                override fun run() {
                    if (busy || !running) return
                    // Stopping before the service has shown its notification would crash the app.
                    if (!inForeground) { main.postDelayed(this, STOP_DELAY_MS); return }
                    ctx.stopService(Intent(ctx, DownloadService::class.java))
                }
            }
            stopTask = task
            main.postDelayed(task, STOP_DELAY_MS)
        }

        fun onProgressJs(ctx: Context, code: String) {
            if (!busy) return
            val percent = PERCENT.find(code)?.groupValues?.get(1)?.toFloatOrNull()?.toInt() ?: return
            val now = System.currentTimeMillis()
            if (percent == lastPercent || now - lastPost < 1000) return
            lastPercent = percent
            lastPost = now
            try {
                ctx.getSystemService(NotificationManager::class.java)
                    .notify(NOTIFICATION_ID, build(ctx, percent))
            } catch (_: SecurityException) {}
        }

        private fun ensureChannel(ctx: Context) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                val nm = ctx.getSystemService(NotificationManager::class.java)
                if (nm.getNotificationChannel(CHANNEL_ID) == null) {
                    nm.createNotificationChannel(
                        NotificationChannel(CHANNEL_ID, "Downloads", NotificationManager.IMPORTANCE_LOW)
                    )
                }
            }
        }

        private fun build(ctx: Context, percent: Int): Notification {
            ensureChannel(ctx)
            val open = PendingIntent.getActivity(
                ctx, 0,
                Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
                PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
            )
            return NotificationCompat.Builder(ctx, CHANNEL_ID)
                .setSmallIcon(android.R.drawable.stat_sys_download)
                .setContentTitle("Husnexa is downloading")
                .setContentText(if (percent >= 0) "$percent%" else "Starting…")
                .setProgress(100, percent.coerceAtLeast(0), percent < 0)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setContentIntent(open)
                .build()
        }
    }
}
