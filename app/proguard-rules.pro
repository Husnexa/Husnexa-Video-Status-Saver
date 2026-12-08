# youtubedl-android reads its own classes and Jackson models by reflection.
-keep class com.yausername.** { *; }
-keep class com.fasterxml.jackson.** { *; }
-dontwarn com.fasterxml.jackson.**
-dontwarn org.apache.commons.compress.**
-keep class org.apache.commons.compress.** { *; }
# commons-io (used by the yt-dlp updater) looks up some of its classes by name.
-keep class org.apache.commons.io.** { *; }
-dontwarn org.apache.commons.io.**

# Methods the web page calls through window.HxNative.
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
