package cn.zbzs.liveassistant

import android.content.Context
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.IOException
import java.security.KeyStore
import java.util.UUID
import java.util.concurrent.TimeUnit
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

internal fun json(vararg values: Pair<String, Any?>) = JSONObject().apply {
    values.forEach { (key, value) -> put(key, value ?: JSONObject.NULL) }
}

internal fun JSONObject.text(key: String): String =
    if (isNull(key)) "" else optString(key)

internal data class ApiReply(val data: JSONObject, val etag: String?)
internal data class DeviceCredential(val token: String, val expiresIn: Long)
internal class ApiError(val status: Int, message: String) : IOException(message)

internal object AppState {
    lateinit var api: LiveApi
        private set

    @Synchronized
    fun initialize(context: Context) {
        if (!::api.isInitialized) api = LiveApi(context.applicationContext)
    }
}

internal class LiveApi(context: Context) {
    private val prefs = context.getSharedPreferences("live_assistant", Context.MODE_PRIVATE)
    private val vault = TokenVault(prefs)
    val client = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        .callTimeout(20, TimeUnit.SECONDS)
        .followRedirects(false)
        .followSslRedirects(false)
        .build()

    var origin: String
        get() = prefs.getString("origin", "") ?: ""
        private set(value) { prefs.edit().putString("origin", value).apply() }
    val installationId: String = prefs.getString("installation", null)
        ?: UUID.randomUUID().toString().also { prefs.edit().putString("installation", it).apply() }

    @Volatile
    private var accessToken = ""
    @Volatile
    private var refreshToken = ""
    @Volatile
    var user: JSONObject? = null
        private set
    val hasCredentials get() = refreshToken.isNotEmpty() || vault.read().isNotEmpty()

    var lastSessionId: String
        get() = prefs.getString("active_session", "") ?: ""
        set(value) { prefs.edit().putString("active_session", value).apply() }

    fun login(server: String, username: String, password: String): JSONObject {
        val candidate = normalizedOrigin(server)
        val response = execute(candidate, "POST", "auth/login",
            json("username" to username, "password" to password, "client" to "android"))
        if (origin != candidate) lastSessionId = ""
        replaceSession(response.data)
        origin = candidate
        return user ?: throw IOException("服务器未返回账号资料")
    }

    @Synchronized
    fun restore(): JSONObject {
        refresh()
        if (user == null) user = call("GET", "me").data
        return user ?: throw IOException("服务器未返回账号资料")
    }

    fun logout() {
        try {
            if (accessToken.isNotEmpty()) call("POST", "auth/logout", json())
        } finally {
            clear()
        }
    }

    @Synchronized
    fun clear() {
        accessToken = ""
        refreshToken = ""
        user = null
        lastSessionId = ""
        vault.clear()
    }

    fun call(method: String, path: String, body: JSONObject? = null, etag: String? = null,
             idempotencyKey: String? = null): ApiReply {
        val original = accessToken
        try {
            return execute(origin, method, path, body, original, etag, idempotencyKey)
        } catch (error: ApiError) {
            if (error.status != 401 || !hasCredentials) throw error
            synchronized(this) {
                if (accessToken == original) refresh()
            }
            return execute(origin, method, path, body, accessToken, etag, idempotencyKey)
        }
    }

    fun registerInstallation(): String {
        val installation = call("POST", "app/installations",
            json("installation_id" to installationId, "label" to Build.MODEL),
            idempotencyKey = UUID.randomUUID().toString()).data
        return installation.text("id").ifEmpty { installation.text("device_id") }
            .ifEmpty { throw IOException("服务器未返回设备登记编号") }
    }

    fun deviceCredential(deviceId: String): DeviceCredential = call(
        "POST", "app/installations/$deviceId/token", json()
    ).data.let { data ->
        val token = data.text("device_token")
        val expires = data.optLong("expires_in")
        if (token.isEmpty() || expires <= 0) throw IOException("服务器未返回有效的设备令牌")
        DeviceCredential(token, expires)
    }

    fun url(path: String) = url(origin, path)

    private fun url(server: String, path: String) =
        "$server/api/v1/live/$path".toHttpUrlOrNull() ?: throw IOException("请配置有效的服务地址")

    private fun normalizedOrigin(server: String): String {
        val url = server.trim().toHttpUrlOrNull() ?: throw IOException("请输入完整的服务地址")
        if (url.username.isNotEmpty() || url.password.isNotEmpty() ||
            url.encodedPath != "/" || url.query != null || url.fragment != null
        ) throw IOException("服务地址只填写协议、主机和端口")
        if (url.scheme != "https" && !(BuildConfig.DEBUG && localHost(url.host))) {
            throw IOException("请使用 HTTPS 服务地址。调试版可用本机或局域网 HTTP 地址")
        }
        return url.toString().removeSuffix("/")
    }

    private fun localHost(host: String): Boolean {
        if (host == "localhost" || host == "::1") return true
        val bytes = host.split('.').mapNotNull(String::toIntOrNull)
        if (bytes.size != 4 || bytes.any { it !in 0..255 } || host.any { !it.isDigit() && it != '.' }) return false
        return bytes[0] in listOf(10, 127) || bytes[0] == 172 && bytes[1] in 16..31 ||
            bytes[0] == 192 && bytes[1] == 168
    }

    private fun refresh() {
        val token = refreshToken.ifEmpty(vault::read)
        if (token.isEmpty()) throw ApiError(401, "登录会话已失效")
        try {
            val response = execute(origin, "POST", "auth/refresh",
                json("refresh_token" to token, "client" to "android"))
            replaceSession(response.data)
        } catch (error: ApiError) {
            if (error.status == 401 || error.status == 403) clear()
            throw error
        }
    }

    private fun replaceSession(data: JSONObject) {
        val token = data.text("access_token")
        val refresh = data.text("refresh_token")
        if (token.isEmpty() || refresh.isEmpty()) throw IOException("服务器返回的登录会话不完整")
        accessToken = token
        refreshToken = refresh
        vault.write(refresh)
        data.optJSONObject("user")?.let { user = it }
    }

    private fun execute(server: String, method: String, path: String, body: JSONObject?,
                        bearer: String = "", etag: String? = null, key: String? = null): ApiReply {
        val builder = Request.Builder().url(url(server, path)).header("Accept", "application/json")
        if (bearer.isNotEmpty()) builder.header("Authorization", "Bearer $bearer")
        if (etag != null) builder.header("If-Match", etag)
        if (key != null) builder.header("Idempotency-Key", key)
        val request = builder.method(method, body?.toString()?.toRequestBody("application/json".toMediaType())).build()
        client.newCall(request).execute().use { response ->
            val raw = response.body?.string().orEmpty()
            val payload = runCatching { JSONObject(raw) }.getOrNull()
            if (!response.isSuccessful) throw ApiError(response.code,
                payload?.optJSONObject("error")?.text("message")?.ifEmpty { null }
                    ?: "请求失败（${response.code}）")
            if (payload == null || !payload.has("data")) throw IOException("服务端响应格式有误")
            return ApiReply(payload.optJSONObject("data") ?: JSONObject(), response.header("ETag"))
        }
    }
}

private class TokenVault(private val prefs: android.content.SharedPreferences) {
    private val alias = "zbzs-live-refresh-v1"
    private val valueKey = "encrypted_session"

    fun write(value: String) {
        val encrypted = runCatching {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, key())
            Base64.encodeToString(cipher.iv + cipher.doFinal(value.toByteArray(Charsets.UTF_8)), Base64.NO_WRAP)
        }.getOrNull()
        if (encrypted == null) clear() else prefs.edit().putString(valueKey, encrypted).commit()
    }

    fun read(): String = runCatching {
        val value = prefs.getString(valueKey, null) ?: return ""
        val bytes = Base64.decode(value, Base64.NO_WRAP)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, bytes.copyOfRange(0, 12)))
        cipher.doFinal(bytes, 12, bytes.size - 12).toString(Charsets.UTF_8)
    }.getOrElse { "" }

    fun clear() { prefs.edit().remove(valueKey).commit() }

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(alias, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(KeyGenParameterSpec.Builder(alias,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .build())
        return generator.generateKey()
    }
}
