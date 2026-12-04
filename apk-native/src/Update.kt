package com.binancetrade.panel

import android.content.ContentProvider
import android.content.ContentValues
import android.content.Context
import android.database.Cursor
import android.net.Uri
import android.os.Environment
import android.os.ParcelFileDescriptor
import org.json.JSONObject
import java.io.File
import java.io.FileNotFoundException
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/** 只比较数字段的语义化版本；忽略前缀 v、预发布后缀（-beta）与构建元数据（+1）。 */
data class SemVer(val parts: List<Int>) : Comparable<SemVer> {
    override fun compareTo(other: SemVer): Int {
        val size = maxOf(parts.size, other.parts.size)
        for (i in 0 until size) {
            val a = parts.getOrElse(i) { 0 }
            val b = other.parts.getOrElse(i) { 0 }
            if (a != b) return a.compareTo(b)
        }
        return 0
    }

    companion object {
        fun parse(raw: String): SemVer? {
            val core = raw.trim().removePrefix("v").removePrefix("V")
                .substringBefore('-').substringBefore('+')
            if (core.isBlank()) return null
            val parts = core.split('.').map { seg ->
                seg.takeWhile { it.isDigit() }.toIntOrNull() ?: return null
            }
            if (parts.isEmpty()) return null
            return SemVer(parts)
        }
    }
}

data class UpdateInfo(
    val version: String,
    val file: String,
    val sizeMb: Double,
    val note: String,
)

/** 拉取 /download/latest.json。所有异常向上抛，由界面层统一 Toast，不让进程崩。 */
object UpdateChecker {
    fun fetch(serverUrl: String): UpdateInfo {
        val base = serverUrl.trim().ifBlank { BuildConfig.SERVER_URL }.trimEnd('/')
        val url = URL("$base/download/latest.json?t=" + System.currentTimeMillis())
        val conn = url.openConnection() as HttpURLConnection
        try {
            conn.connectTimeout = 10_000
            conn.readTimeout = 10_000
            conn.requestMethod = "GET"
            conn.useCaches = false
            conn.setRequestProperty("Accept", "application/json")
            conn.setRequestProperty("Cache-Control", "no-cache")
            val code = conn.responseCode
            if (code !in 200..299) throw IOException("HTTP $code")
            val body = conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
            val json = JSONObject(body)
            val version = json.optString("version").trim()
            if (version.isBlank()) throw IOException("latest.json 缺少 version")
            val file = json.optString("file").trim().ifBlank { ApkProvider.APK_NAME }
            // 只允许简单的文件名，拼接下载 URL 前挡住 ../ 之类的路径穿越。
            if (!file.matches(Regex("[A-Za-z0-9._-]+"))) throw IOException("安装包文件名非法")
            return UpdateInfo(
                version = version,
                file = file,
                sizeMb = json.optDouble("size_mb", 0.0),
                note = json.optString("note").trim(),
            )
        } finally {
            conn.disconnect()
        }
    }
}

/**
 * 轻量 ContentProvider：把 DownloadManager 下到应用私有外部目录的 APK 只读暴露给系统安装器。
 * 等价于 androidx FileProvider，但只依赖 android.jar；授权范围由 grantUriPermissions +
 * Intent.FLAG_GRANT_READ_URI_PERMISSION 控制。
 */
class ApkProvider : ContentProvider() {
    override fun onCreate(): Boolean = true

    override fun openFile(uri: Uri, mode: String): ParcelFileDescriptor {
        val ctx: Context = context ?: throw FileNotFoundException("provider 未初始化")
        val name = uri.lastPathSegment ?: throw FileNotFoundException("缺少文件名")
        if (name != APK_NAME) throw FileNotFoundException("不允许访问 $name")
        val dir = ctx.getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS)
            ?: throw FileNotFoundException("应用外部目录不可用")
        val apk = File(dir, name)
        if (!apk.isFile || apk.length() <= 0L) throw FileNotFoundException("安装包不存在")
        return ParcelFileDescriptor.open(apk, ParcelFileDescriptor.MODE_READ_ONLY)
    }

    override fun getType(uri: Uri): String = MIME

    override fun query(
        uri: Uri,
        projection: Array<String>?,
        selection: String?,
        selectionArgs: Array<String>?,
        sortOrder: String?,
    ): Cursor? = null

    override fun insert(uri: Uri, values: ContentValues?): Uri? = null

    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<String>?): Int = 0

    override fun update(
        uri: Uri,
        values: ContentValues?,
        selection: String?,
        selectionArgs: Array<String>?,
    ): Int = 0

    companion object {
        const val AUTHORITY = "com.binancetrade.panel.apkprovider"
        const val APK_NAME = "binancetrade-native.apk"
        const val MIME = "application/vnd.android.package-archive"
    }
}
