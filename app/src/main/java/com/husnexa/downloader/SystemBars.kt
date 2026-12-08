package com.husnexa.downloader

import android.view.View
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.enableEdgeToEdge
import androidx.core.view.ViewCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat

/**
 * Android 15+ always draws apps edge to edge (behind the status and navigation bars), and
 * Android 16 removes the way out. Instead of relying on the old bar colours, the app draws
 * edge to edge on every version and pads its content clear of the bars, the camera cutout
 * and the keyboard.
 */
object SystemBars {
    const val DARK_BG = 0xFF070A12.toInt()
    const val LIGHT_BG = 0xFFEEF2F9.toInt()

    /** Call before setContentView. */
    fun edgeToEdge(activity: ComponentActivity, light: Boolean = false) {
        activity.enableEdgeToEdge(
            statusBarStyle = if (light) SystemBarStyle.light(0, 0) else SystemBarStyle.dark(0),
            navigationBarStyle = if (light) SystemBarStyle.light(0, 0) else SystemBarStyle.dark(0),
        )
    }

    /** Keeps root's content out from under the system bars, cutout and keyboard. */
    fun padForInsets(root: View) {
        ViewCompat.setOnApplyWindowInsetsListener(root) { v, insets ->
            val bars = insets.getInsets(WindowInsetsCompat.Type.systemBars() or WindowInsetsCompat.Type.displayCutout())
            val ime = insets.getInsets(WindowInsetsCompat.Type.ime())
            v.setPadding(bars.left, bars.top, bars.right, maxOf(bars.bottom, ime.bottom))
            WindowInsetsCompat.CONSUMED
        }
        ViewCompat.requestApplyInsets(root)
    }

    /** Matches the bar icons and the colour behind them to the page theme. */
    fun applyTheme(activity: ComponentActivity, root: View, light: Boolean) {
        root.setBackgroundColor(if (light) LIGHT_BG else DARK_BG)
        WindowCompat.getInsetsController(activity.window, activity.window.decorView).apply {
            isAppearanceLightStatusBars = light
            isAppearanceLightNavigationBars = light
        }
    }
}
