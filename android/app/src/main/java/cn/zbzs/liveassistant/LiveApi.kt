package cn.zbzs.liveassistant

import android.content.Context
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import okhttp3.Call
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import org.json.JSONObject
import java.io.IOException
import java.net.URI
import java.net.URLEncoder
import java.security.KeyStore
import java.security.MessageDigest
import java.util.UUID
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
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
internal const val INSTALLATION_REVOKED_MESSAGE = "此设备的助播已停用，直播送音已停止。"

internal class LoginScope(val origin: String) {
    @Volatile var installationRevoked = false
        private set
    private val idleCheck = AtomicBoolean()

    fun <T> runIdleCheck(check: () -> T): T? {
        if (!idleCheck.compareAndSet(false, true)) return null
        return try { check() } finally { idleCheck.set(false) }
    }

    fun recordFailure(error: IOException) {
        if (error is ApiError && error.installationRevoked) installationRevoked = true
    }
}

internal data class DeviceCredential(val token: String, val expiresIn: Long, val scope: LoginScope)
internal class ApiError(val status: Int, message: String, val code: String = "") : IOException(message) {
    val installationRevoked: Boolean get() = status == 403 && code == "installation_revoked"
}

internal const val SERVICE_ORIGIN_REQUIRED = "此安装包未配置服务地址，请联系部署方。"

internal class ServiceOriginPolicy(configured: String, private val debug: Boolean) {
    val configuredOrigin = if (debug) "" else restoreHttpsOrigin(configured).orEmpty()
    val canLogin: Boolean get() = debug || configuredOrigin.isNotEmpty()

    fun loginOrigin(debugAddress: String): String = if (debug) normalizedOrigin(debugAddress) else
        configuredOrigin.ifEmpty { throw IOException(SERVICE_ORIGIN_REQUIRED) }

    fun restoreOrigin(saved: String): String? = if (debug) {
        runCatching { normalizedOrigin(saved) }.getOrNull()
    } else {
        restoreHttpsOrigin(saved)?.takeIf { it == configuredOrigin }
    }

    private fun restoreHttpsOrigin(address: String): String? {
        val uri = runCatching { URI(address.trim()) }.getOrNull() ?: return null
        if (!uri.scheme.equals("https", ignoreCase = true) || uri.host?.contains('%') != false || uri.rawUserInfo != null ||
            uri.rawPath !in listOf("", "/") || uri.rawQuery != null || uri.rawFragment != null ||
            (uri.port != -1 && uri.port !in 1..65535) ||
            uri.rawAuthority != (if (uri.port == -1) uri.host else "${uri.host}:${uri.port}")) return null
        return runCatching { normalizedOrigin(address) }.getOrNull()
    }

    private fun normalizedOrigin(address: String): String {
        val url = address.trim().toHttpUrlOrNull() ?: throw IOException("请输入完整的服务地址")
        if (url.username.isNotEmpty() || url.password.isNotEmpty() ||
            url.encodedPath != "/" || url.query != null || url.fragment != null
        ) throw IOException("服务地址只填写协议、主机和端口")
        if (url.scheme != "https" && !(debug && localHost(url.host))) {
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
}

private data class LoginSession(val scope: LoginScope, val accessToken: String, val refreshToken: String,
                                val user: JSONObject?, val rememberDevice: Boolean)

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
    private val originPolicy = ServiceOriginPolicy(BuildConfig.SERVICE_ORIGIN, BuildConfig.DEBUG)
    val client = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        .callTimeout(20, TimeUnit.SECONDS)
        .followRedirects(false)
        .followSslRedirects(false)
        .build()
    private val sourceCheckClient by lazy { client.newBuilder().readTimeout(18, TimeUnit.SECONDS).build() }

    /**
     * 长耗时接口（AI 补全 / 生成话术 / TTS 合成）在服务端是同步阻塞调用，
     * 大模型一次可达 60 秒，用默认 15 秒超时必然失败，所以单独放宽。
     */
    private val longClient by lazy {
        client.newBuilder()
            .readTimeout(180, TimeUnit.SECONDS)
            .writeTimeout(60, TimeUnit.SECONDS)
            .callTimeout(240, TimeUnit.SECONDS)
            .build()
    }
    private val passwordChangeClient by lazy { client.newBuilder().retryOnConnectionFailure(false).build() }

    private val storedOrigin: String get() = runCatching { prefs.getString("origin", "") }.getOrNull().orEmpty()
    val origin: String get() = if (BuildConfig.DEBUG) session?.scope?.origin ?: storedOrigin else originPolicy.configuredOrigin
    val canLogin: Boolean get() = originPolicy.canLogin
    @Volatile
    private var session: LoginSession? = null
    private var loginAttempt = 0L
    val user: JSONObject? get() = session?.user
    val loginScope: LoginScope? get() = session?.scope
    val hasCredentials get() = session != null || vault.read().isNotEmpty()
    val installationRevoked: Boolean get() = session?.scope?.installationRevoked == true

    init {
        if (!BuildConfig.DEBUG && originPolicy.restoreOrigin(storedOrigin) == null) {
            clearLocalSession(dropOrigin = true)
        }
    }

    var lastSessionId: String
        get() = prefs.getString("active_session", "") ?: ""
        set(value) { prefs.edit().putString("active_session", value).apply() }

    fun login(username: String, password: String, debugAddress: String? = null,
              rememberDevice: Boolean = true): JSONObject {
        AppLog.d("login: 输入地址='${debugAddress.orEmpty().trim()}' 账号长度=${username.length}")
        val candidate = try {
            originPolicy.loginOrigin(debugAddress.orEmpty())
        } catch (error: IOException) {
            AppLog.e("login: 服务地址校验失败 -> ${error.message}")
            throw error
        }
        AppLog.d("login: 目标服务地址=$candidate")
        val attempt = synchronized(this) { ++loginAttempt }
        val response = execute(candidate, "POST", "auth/login",
            json("username" to username, "password" to password, "client" to "android"))
        val account = response.data.optJSONObject("user") ?: throw IOException("服务器未返回账号资料")
        synchronized(this) {
            if (attempt != loginAttempt) throw loginChanged()
            replaceSession(LoginScope(candidate), response.data, account, clearScene = true,
                rememberDevice = rememberDevice)
        }
        return account
    }

    @Synchronized
    fun restore(): JSONObject {
        val restoringPersistedSession = session == null
        val restored = refresh(session)
        val account = restored.user ?: call("GET", "me").data
        session = (session ?: throw loginChanged()).copy(user = account)
        if (restoringPersistedSession) migrateInstallation(restored.scope, account)
        return account
    }

    fun logout() {
        val original = synchronized(this) {
            session ?: run {
                clear()
                return
            }
        }
        try {
            authenticatedCall("POST", "auth/logout", json(), expectedScope = original.scope)
        } finally {
            synchronized(this) { if (isCurrent(original.scope)) clear() }
        }
    }

    fun changePassword(scope: LoginScope, current: String, replacement: String) {
        val active = session?.takeIf { it.scope === scope } ?: throw loginChanged()
        val changed = execute(scope.origin, "POST", "auth/change-password",
            json("current_password" to current, "new_password" to replacement), active.accessToken,
            transport = passwordChangeClient, oneShot = true)
        if (changed.data.opt("password_changed") != true) throw IOException("密码修改结果待核对")
        synchronized(this) { if (isCurrent(scope)) clear() }
    }

    @Synchronized
    fun clear() {
        loginAttempt++
        clearLocalSession()
    }

    private fun clearLocalSession(dropOrigin: Boolean = false) {
        session = null
        vault.clear(dropOrigin)
    }

    fun call(method: String, path: String, body: JSONObject? = null, etag: String? = null,
             idempotencyKey: String? = null, expectedScope: LoginScope? = null,
             canSend: (() -> Boolean)? = null, longRunning: Boolean = false): ApiReply =
        authenticatedCall(
            method, path, body, etag, idempotencyKey, expectedScope,
            transport = if (longRunning) longClient else client,
            canSend = canSend,
        ).first

    fun newRoomSourceCheck() = RoomSourceCheckCancellation(sourceCheckClient)

    /** 下载话术音频（服务端返回 audio/wav，不走 JSON 包络）。 */
    fun narrationAudio(lineId: String): ByteArray {
        val active = session ?: throw loginChanged()
        val request = Request.Builder()
            .url(url(active.scope.origin, "narration-lines/${URLEncoder.encode(lineId, "UTF-8")}/audio"))
            .header("Authorization", "Bearer ${active.accessToken}")
            .build()
        client.newBuilder().readTimeout(180, TimeUnit.SECONDS).build().newCall(request).execute().use { response ->
            if (!response.isSuccessful) {
                throw ApiError(response.code, "音频尚未生成（${response.code}）")
            }
            return response.body?.bytes() ?: throw IOException("服务器未返回音频")
        }
    }

    fun checkRoomSource(roomId: String, scope: LoginScope, cancellation: RoomSourceCheckCancellation): ApiReply = authenticatedCall(
        "POST", "rooms/${URLEncoder.encode(roomId, "UTF-8")}/source-check", json(),
        expectedScope = scope, transport = cancellation, canSend = cancellation::canSend,
    ).first

    fun checkForegroundLogin(scope: LoginScope, canSend: () -> Boolean): JSONObject? =
        scope.runIdleCheck { call("GET", "me", expectedScope = scope, canSend = canSend).data }

    private fun authenticatedCall(method: String, path: String, body: JSONObject? = null, etag: String? = null,
                                  idempotencyKey: String? = null, expectedScope: LoginScope? = null,
                                  transport: Call.Factory = client, canSend: (() -> Boolean)? = null): Pair<ApiReply, LoginScope> {
        fun checkVisibility() {
            if (canSend?.invoke() == false) throw IOException("页面已离开")
        }
        checkVisibility()
        val original = session ?: synchronized(this) {
            checkVisibility()
            session ?: if (expectedScope == null) refresh(null) else throw loginChanged()
        }
        if (expectedScope != null && original.scope !== expectedScope) throw loginChanged()
        fun send(active: LoginSession): ApiReply = try {
            checkVisibility()
            execute(active.scope.origin, method, path, body, active.accessToken, etag, idempotencyKey, transport)
        } catch (error: IOException) {
            if (!isCurrent(active.scope)) throw loginChanged()
            if (error is ApiError && error.installationRevoked) synchronized(this) {
                if (!isCurrent(active.scope)) throw loginChanged()
                active.scope.recordFailure(error)
                lastSessionId = ""
            }
            throw error
        }
        val result = try {
            send(original)
        } catch (error: ApiError) {
            if (!isCurrent(original.scope)) throw loginChanged()
            if (error.status != 401) throw error
            val updated = synchronized(this) {
                checkVisibility()
                val latest = session ?: throw loginChanged()
                if (latest.scope !== original.scope) throw loginChanged()
                if (latest === original) refresh(latest) else latest
            }
            send(updated)
        }
        if (!isCurrent(original.scope)) throw loginChanged()
        return result to original.scope
    }

    fun registerInstallation(expectedScope: LoginScope? = null): String {
        val active = session ?: throw loginChanged()
        if (expectedScope != null && active.scope !== expectedScope) throw loginChanged()
        val account = active.user ?: throw IOException("服务器未返回账号资料")
        val key = installationKey(active.scope, account)
        val installationId = synchronized(this) {
            if (!isCurrent(active.scope)) throw loginChanged()
            prefs.getString(key, null) ?: UUID.randomUUID().toString().also {
                prefs.edit().putString(key, it).remove("installation").commit()
            }
        }
        val installation = authenticatedCall("POST", "app/installations",
            json("installation_id" to installationId, "label" to Build.MODEL),
            idempotencyKey = UUID.randomUUID().toString(), expectedScope = active.scope).first.data
        return installation.text("id").ifEmpty { installation.text("device_id") }
            .ifEmpty { throw IOException("服务器未返回设备登记编号") }
    }

    fun deviceCredential(deviceId: String, scope: LoginScope? = null): DeviceCredential {
        val (response, issuedScope) = authenticatedCall(
            "POST", "app/installations/$deviceId/token", json(), expectedScope = scope)
        val token = response.data.text("device_token")
        val expires = response.data.optLong("expires_in")
        if (token.isEmpty() || expires <= 0) throw IOException("服务器未返回有效的设备令牌")
        return DeviceCredential(token, expires, issuedScope)
    }

    fun isCurrent(scope: LoginScope): Boolean = session?.scope === scope

    fun url(scope: LoginScope, path: String) = url(scope.origin, path)

    fun merchantReportUrl(scope: LoginScope, sessionId: String?, taskId: String? = null): String? =
        if (isCurrent(scope)) originPolicy.merchantReportUrl(scope.origin, sessionId, taskId) else null

    fun merchantAudioReadinessUrl(scope: LoginScope, roomId: String): String? =
        if (isCurrent(scope)) originPolicy.merchantAudioReadinessUrl(scope.origin, roomId) else null

    private fun migrateInstallation(scope: LoginScope, account: JSONObject) {
        val legacy = prefs.getString("installation", null) ?: return
        val key = installationKey(scope, account)
        val editor = prefs.edit().remove("installation")
        if (!prefs.contains(key)) editor.putString(key, legacy)
        editor.commit()
    }

    private fun installationKey(scope: LoginScope, account: JSONObject): String {
        val userId = account.text("id").ifEmpty { throw IOException("服务器未返回账号编号") }
        val profile = "${scope.origin}\n${account.text("workspace_id")}\n$userId"
        val fingerprint = MessageDigest.getInstance("SHA-256").digest(profile.toByteArray(Charsets.UTF_8))
        return "installation_" + Base64.encodeToString(fingerprint, Base64.URL_SAFE or Base64.NO_WRAP)
    }

    private fun url(server: String, path: String) =
        "$server/api/v1/live/$path".toHttpUrlOrNull() ?: throw IOException("请配置有效的服务地址")

    private fun refresh(current: LoginSession?): LoginSession {
        val scope = current?.scope ?: LoginScope(originPolicy.restoreOrigin(storedOrigin) ?: run {
            clearLocalSession(dropOrigin = !BuildConfig.DEBUG)
            throw ApiError(401, "登录会话已失效")
        })
        val token = current?.refreshToken ?: vault.read()
        if (token.isEmpty()) throw ApiError(401, "登录会话已失效")
        try {
            val response = execute(scope.origin, "POST", "auth/refresh", json("refresh_token" to token))
            return replaceSession(scope, response.data, response.data.optJSONObject("user") ?: current?.user)
        } catch (error: ApiError) {
            if (error.status == 401) clearLocalSession()
            throw error
        }
    }

    private fun replaceSession(scope: LoginScope, data: JSONObject, account: JSONObject?,
                               clearScene: Boolean = false, rememberDevice: Boolean? = null): LoginSession {
        val token = data.text("access_token")
        val refresh = data.text("refresh_token")
        if (token.isEmpty() || refresh.isEmpty()) throw IOException("服务器返回的登录会话不完整")
        val keep = rememberDevice ?: session?.rememberDevice ?: true
        vault.write(scope.origin, refresh, clearScene, keep)
        return LoginSession(scope, token, refresh, account, keep).also { session = it }
    }

    private fun loginChanged() = IOException("登录已更新，请重新操作")

    private fun execute(server: String, method: String, path: String, body: JSONObject?,
                        bearer: String = "", etag: String? = null, key: String? = null,
                        transport: Call.Factory = client, oneShot: Boolean = false): ApiReply {
        val builder = Request.Builder().url(url(server, path)).header("Accept", "application/json")
        if (bearer.isNotEmpty()) builder.header("Authorization", "Bearer $bearer")
        if (etag != null) builder.header("If-Match", etag)
        if (key != null) builder.header("Idempotency-Key", key)
        val requestBody = body?.toString()?.toRequestBody("application/json".toMediaType())
        val request = builder.method(method, if (oneShot) requestBody?.let(::singleUse) else requestBody).build()
        val startedAt = System.nanoTime()
        // 登录/刷新请求体会带密码和令牌，一律不打印其内容
        val carriesSecret = path.startsWith("auth/")
        if (AppLog.enabled) {
            val payloadText = if (body == null || carriesSecret) "" else " body=" + AppLog.redact(body.toString())
            AppLog.d("→ $method ${request.url}$payloadText")
        }
        return try {
            transport.newCall(request).execute().use { response ->
                val raw = response.body?.string().orEmpty()
                if (AppLog.enabled) {
                    val elapsed = (System.nanoTime() - startedAt) / 1_000_000
                    AppLog.d("← ${response.code} $method $path (${elapsed}ms) " + AppLog.redact(raw).take(800))
                }
                val payload = runCatching { JSONObject(raw) }.getOrNull()
                if (!response.isSuccessful) {
                    val error = payload?.optJSONObject("error")
                    val failure = ApiError(response.code,
                        error?.text("message")?.ifEmpty { null } ?: "请求失败（${response.code}）",
                        error?.text("code").orEmpty())
                    AppLog.e("✗ $method $path -> ${failure.status} ${failure.message}" +
                        if (failure.code.isEmpty()) "" else " code=" + failure.code)
                    throw failure
                }
                if (payload == null || !payload.has("data")) {
                    AppLog.e("✗ $method $path -> 响应格式有误: " + raw.take(300))
                    throw IOException("服务端响应格式有误")
                }
                ApiReply(payload.optJSONObject("data") ?: JSONObject(), response.header("ETag"))
            }
        } catch (error: IOException) {
            if (error !is ApiError) {
                val elapsed = (System.nanoTime() - startedAt) / 1_000_000
                AppLog.e("✗ $method ${request.url} 连接失败 (${elapsed}ms) " +
                    "${error.javaClass.simpleName}: ${error.message}", error)
            }
            throw error
        }
    }

    private fun singleUse(body: RequestBody): RequestBody = object : RequestBody() {
        override fun contentType(): MediaType? = body.contentType()
        override fun contentLength(): Long = body.contentLength()
        override fun isOneShot(): Boolean = true
        override fun writeTo(sink: BufferedSink) = body.writeTo(sink)
    }
}

private class TokenVault(private val prefs: android.content.SharedPreferences) {
    private val alias = "zbzs-live-refresh-v1"
    private val valueKey = "encrypted_session"

    fun write(origin: String, value: String, clearScene: Boolean, rememberDevice: Boolean = true) {
        val encrypted = runCatching {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, key())
            Base64.encodeToString(cipher.iv + cipher.doFinal(value.toByteArray(Charsets.UTF_8)), Base64.NO_WRAP)
        }.getOrNull()
        val editor = prefs.edit()
        if (clearScene) editor.remove("active_session").remove("installation")
        if (rememberDevice) {
            editor.putString("origin", origin)
            if (encrypted == null) editor.remove(valueKey) else editor.putString(valueKey, encrypted)
        } else {
            editor.remove(valueKey).remove("origin")
        }
        editor.commit()
    }

    fun read(): String = runCatching {
        val value = prefs.getString(valueKey, null) ?: return ""
        val bytes = Base64.decode(value, Base64.NO_WRAP)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, bytes.copyOfRange(0, 12)))
        cipher.doFinal(bytes, 12, bytes.size - 12).toString(Charsets.UTF_8)
    }.getOrElse { "" }

    fun clear(dropOrigin: Boolean) {
        val editor = prefs.edit().remove(valueKey).remove("active_session")
        if (dropOrigin) editor.remove("origin").remove("installation")
        editor.commit()
    }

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
