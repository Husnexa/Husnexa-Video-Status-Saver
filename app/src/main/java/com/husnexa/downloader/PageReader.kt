package com.husnexa.downloader

import android.annotation.SuppressLint
import android.content.Context
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import org.json.JSONArray

/**
 * Opens a public page in the phone's own browser (WebView, out of sight) and hands back what
 * it shows. For sites that serve their pages to browsers only, such as Snapchat. It is an
 * ordinary visit: the browser says what it is, and a refusal is reported, not worked around.
 */
object PageReader {
    private const val TIMEOUT_MS = 30_000L
    private val main = Handler(Looper.getMainLooper())

    /** done gets the HTTP status (0 = could not be opened), the final address and the page. */
    @SuppressLint("SetJavaScriptEnabled")
    fun read(context: Context, url: String, done: (status: Int, finalUrl: String, html: String) -> Unit) {
        main.post {
            var view: WebView? = null
            var finished = false
            var status = 200
            fun finish(code: Int, address: String, html: String) {
                if (finished) return
                finished = true
                main.removeCallbacksAndMessages(url)
                done(code, address, html)
                // Not from inside one of its own callbacks.
                main.post { view?.destroy() }
            }
            try {
                view = WebView(context.applicationContext).apply {
                    settings.javaScriptEnabled = true
                    settings.domStorageEnabled = true
                    settings.blockNetworkImage = true
                    webViewClient = object : WebViewClient() {
                        // Stay on web pages: no jumping into other apps.
                        override fun shouldOverrideUrlLoading(v: WebView, request: WebResourceRequest) =
                            request.url.scheme != "https"

                        override fun onReceivedHttpError(v: WebView, request: WebResourceRequest, response: WebResourceResponse) {
                            if (request.isForMainFrame) status = response.statusCode
                        }

                        override fun onReceivedError(v: WebView, request: WebResourceRequest, error: WebResourceError) {
                            if (request.isForMainFrame) finish(0, url, "")
                        }

                        override fun onPageFinished(v: WebView, address: String) {
                            if (finished) return
                            v.evaluateJavascript("[location.href, document.documentElement.outerHTML]") { answer ->
                                val page = try { JSONArray(answer) } catch (_: Exception) { null }
                                if (page == null) finish(0, address, "")
                                else finish(status, page.optString(0), page.optString(1))
                            }
                        }
                    }
                }
                main.postAtTime({ finish(0, url, "") }, url, android.os.SystemClock.uptimeMillis() + TIMEOUT_MS)
                view.loadUrl(url)
            } catch (e: Throwable) {   // no WebView on this phone, or it is being updated
                Log.w("HusnexaPage", "could not open the page", e)
                finish(0, url, "")
            }
        }
    }
}
