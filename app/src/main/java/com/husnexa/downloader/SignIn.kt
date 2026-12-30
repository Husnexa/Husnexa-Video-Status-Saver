package com.husnexa.downloader

import android.content.Context
import android.webkit.CookieManager
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * In-app sign-in for sites whose private, age-restricted or sensitive posts need an account.
 *
 * The user signs in on the site's own login page inside LoginActivity; the app never sees the
 * password. Afterwards the site's cookies are written as a Netscape cookies.txt, which the
 * engine (downloader.py) already uses when a download asks for a sign-in.
 *
 * Files in Engine.dataDir:
 *   cookies_imported.txt  a cookies.txt the user imported by hand
 *   signin/<site>.txt      cookies from an in-app sign-in
 *   cookies.txt            everything above combined (what the engine reads)
 */
object SignIn {

    data class Site(
        val id: String,
        val label: String,
        val loginUrl: String,
        /** Pages whose cookies are read after signing in. */
        val cookieUrls: List<String>,
        /** Cookie domains written to cookies.txt (yt-dlp may use either). */
        val domains: List<String>,
        /** Cookie that only exists while signed in. */
        val sessionCookie: String,
    )

    val SITES = listOf(
        Site("x", "X (Twitter)", "https://x.com/i/flow/login",
            listOf("https://x.com"), listOf(".x.com", ".twitter.com"), "auth_token"),
        Site("instagram", "Instagram", "https://www.instagram.com/accounts/login/",
            listOf("https://www.instagram.com"), listOf(".instagram.com"), "sessionid"),
        Site("facebook", "Facebook", "https://m.facebook.com/login/",
            listOf("https://www.facebook.com", "https://m.facebook.com"), listOf(".facebook.com"), "c_user"),
        Site("tiktok", "TikTok", "https://www.tiktok.com/login",
            listOf("https://www.tiktok.com"), listOf(".tiktok.com"), "sessionid"),
        Site("reddit", "Reddit", "https://www.reddit.com/login/",
            listOf("https://www.reddit.com"), listOf(".reddit.com"), "reddit_session"),
        Site("vimeo", "Vimeo", "https://vimeo.com/log_in",
            listOf("https://vimeo.com"), listOf(".vimeo.com"), "vimeo"),
    )

    fun site(id: String?) = SITES.firstOrNull { it.id == id }

    private val dir get() = File(Engine.dataDir, "signin").apply { mkdirs() }
    val importedFile get() = File(Engine.dataDir, "cookies_imported.txt")
    private val combinedFile get() = File(Engine.dataDir, "cookies.txt")

    private fun siteFile(site: Site) = File(dir, "${site.id}.txt")

    fun isSignedIn(site: Site) = siteFile(site).isFile

    /** Cookies the WebView holds for a site, as name -> value. */
    private fun webCookies(site: Site): Map<String, String> {
        val cm = CookieManager.getInstance()
        val out = linkedMapOf<String, String>()
        for (url in site.cookieUrls) {
            cm.getCookie(url)?.split(';')?.forEach { part ->
                val i = part.indexOf('=')
                if (i > 0) out[part.substring(0, i).trim()] = part.substring(i + 1).trim()
            }
        }
        return out
    }

    fun hasSession(site: Site) = !webCookies(site)[site.sessionCookie].isNullOrEmpty()

    /** Saves the site's cookies after the user signed in. Returns true when a session was found. */
    fun capture(ctx: Context, site: Site): Boolean {
        CookieManager.getInstance().flush()
        val cookies = webCookies(site)
        if (cookies[site.sessionCookie].isNullOrEmpty()) return false
        val expiry = System.currentTimeMillis() / 1000 + 180L * 24 * 3600
        val lines = StringBuilder("# Netscape HTTP Cookie File\n")
        for (domain in site.domains) {
            for ((name, value) in cookies) {
                if (name.any { it == '\t' || it == '\n' } || value.any { it == '\t' || it == '\n' }) continue
                lines.append("$domain\tTRUE\t/\tTRUE\t$expiry\t$name\t$value\n")
            }
        }
        siteFile(site).writeText(lines.toString())
        rebuild()
        return true
    }

    fun signOut(site: Site) {
        siteFile(site).delete()
        // Expire the site's cookies in the sign-in WebView too, so the next sign-in starts fresh.
        val cm = CookieManager.getInstance()
        for (url in site.cookieUrls) {
            val names = cm.getCookie(url)?.split(';')?.mapNotNull { it.substringBefore('=').trim().ifEmpty { null } }.orEmpty()
            for (name in names) {
                for (domain in site.domains) cm.setCookie(url, "$name=; Domain=$domain; Path=/; Max-Age=0")
                cm.setCookie(url, "$name=; Path=/; Max-Age=0")
            }
        }
        cm.flush()
        rebuild()
    }

    /**
     * An old version kept the imported file directly as cookies.txt: keep it as the imported one.
     * Runs once per install, at start-up. Doing this on every rebuild brought a signed-out
     * session back.
     */
    fun migrate() {
        val done = File(Engine.dataDir, "signin_migrated")
        if (done.exists()) return
        if (!importedFile.exists() && combinedFile.isFile && dir.list().isNullOrEmpty()) {
            combinedFile.copyTo(importedFile, overwrite = true)
        }
        done.createNewFile()
    }

    /** Writes cookies.txt from the imported file plus every in-app sign-in. Returns true if it has any cookies. */
    @Synchronized
    fun rebuild(): Boolean {
        val body = StringBuilder()
        val sources = listOf(importedFile) + (dir.listFiles()?.sortedBy { it.name } ?: emptyList())
        for (f in sources) {
            if (!f.isFile) continue
            f.readLines().filter { it.isNotBlank() && !it.startsWith("# ") && it != "# Netscape HTTP Cookie File" }
                .forEach { body.append(it).append('\n') }
        }
        return if (body.isEmpty()) {
            combinedFile.delete()
            false
        } else {
            combinedFile.writeText("# Netscape HTTP Cookie File\n$body")
            true
        }
    }

    fun list(): JSONObject {
        val arr = JSONArray()
        for (s in SITES) arr.put(JSONObject().put("id", s.id).put("label", s.label).put("signed_in", isSignedIn(s)))
        return JSONObject().put("sites", arr).put("imported", importedFile.isFile)
    }
}
