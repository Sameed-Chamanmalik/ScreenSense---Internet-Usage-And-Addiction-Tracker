package com.example.mywebapp

import android.content.Context
import android.content.SharedPreferences
import android.os.BatteryManager
import android.os.Build
import android.provider.Settings
import com.google.gson.Gson
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.net.ConnectException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.util.Locale
import java.util.UUID
import java.util.concurrent.TimeUnit

/**
 * Handles all HTTP communication with the Flask ScreenSense backend:
 *   - Connectivity testing & verification
 *   - Device registration & 6-digit pairing confirmation
 *   - POST /api/device/ping      → heartbeat (battery, active app)
 *   - POST /api/device/session   → single session
 *   - POST /api/device/bulk      → batch sync
 *   - GET  /api/device/enforcement → fetch blocked packages
 *
 * Uses X-Device-Token header for device authentication.
 */
class SyncService(private val ctx: Context) {

    companion object {
        private const val PREFS_NAME = "screensense_prefs"
        private const val KEY_SERVER_URL = "server_url"
        private const val KEY_DEVICE_TOKEN = "device_token"
        private const val KEY_CHILD_NAME = "child_name"
        private const val KEY_DEVICE_NAME = "device_name"
        private const val KEY_DEVICE_UUID = "device_uuid"
        private const val KEY_LAST_SYNC = "last_sync_timestamp"
        private const val KEY_BLOCKED_PACKAGES = "blocked_packages"
        private const val KEY_BLOCKED_RULES = "blocked_rules_json"
        private const val KEY_OFFLINE_SESSIONS = "offline_sessions_json"
        private const val KEY_BEDTIME_ACTIVE = "bedtime_active"
        private const val KEY_SCREEN_OFF_ACTIVE = "screen_off_active"

        /**
         * Normalizes and cleans a server URL:
         * - Trims whitespace
         * - Prepends "http://" if protocol is missing
         * - Strips trailing slashes
         */
        fun cleanUrl(rawUrl: String): String {
            val trimmed = rawUrl.trim()
            if (trimmed.isBlank()) return ""
            val withScheme = if (!trimmed.startsWith("http://", ignoreCase = true) &&
                !trimmed.startsWith("https://", ignoreCase = true)) {
                "http://$trimmed"
            } else {
                trimmed
            }
            return withScheme.trimEnd('/')
        }

        /**
         * Validates basic URL structure.
         */
        fun isValidUrl(url: String): Boolean {
            val cleaned = cleanUrl(url)
            if (cleaned.isBlank()) return false
            return try {
                val uri = java.net.URI(cleaned)
                uri.host != null && uri.host.isNotBlank() && (uri.scheme == "http" || uri.scheme == "https")
            } catch (e: Exception) {
                false
            }
        }
    }

    data class SyncResult(
        val success: Boolean,
        val sessionsSent: Int,
        val message: String
    )

    data class BlockRule(
        val id: Int,
        val appName: String,
        val packageName: String,
        val reason: String,
        val blockedAt: String,
        val unblockAt: String,
        val unblockTimestamp: Long // epoch milliseconds
    )

    private val prefs: SharedPreferences =
        ctx.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    private val client = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(12, TimeUnit.SECONDS)
        .writeTimeout(12, TimeUnit.SECONDS)
        .build()

    private val testClient = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(5, TimeUnit.SECONDS)
        .build()

    private val gson = Gson()
    private val jsonType = "application/json; charset=utf-8".toMediaType()

    // ── Getters / Setters ──

    var serverUrl: String
        get() = prefs.getString(KEY_SERVER_URL, "") ?: ""
        set(value) = prefs.edit().putString(KEY_SERVER_URL, cleanUrl(value)).apply()

    var deviceToken: String
        get() = prefs.getString(KEY_DEVICE_TOKEN, "") ?: ""
        set(value) = prefs.edit().putString(KEY_DEVICE_TOKEN, value.trim()).apply()

    var childName: String
        get() = prefs.getString(KEY_CHILD_NAME, "") ?: ""
        set(value) = prefs.edit().putString(KEY_CHILD_NAME, value.trim()).apply()

    var deviceName: String
        get() = prefs.getString(KEY_DEVICE_NAME, "") ?: ""
        set(value) = prefs.edit().putString(KEY_DEVICE_NAME, value.trim()).apply()

    var lastSyncTime: Long
        get() = prefs.getLong(KEY_LAST_SYNC, 0L)
        private set(value) = prefs.edit().putLong(KEY_LAST_SYNC, value).apply()

    /**
     * Unique hardware/installation identity generated once per phone.
     */
    val deviceHardwareId: String
        get() {
            var uuid = prefs.getString(KEY_DEVICE_UUID, null)
            if (uuid.isNullOrBlank()) {
                val androidId = try {
                    Settings.Secure.getString(ctx.contentResolver, Settings.Secure.ANDROID_ID)
                } catch (e: Exception) {
                    null
                }
                uuid = if (!androidId.isNullOrBlank() && androidId != "9774d56d682e549c") {
                    "AND-$androidId"
                } else {
                    "UUID-" + UUID.randomUUID().toString().take(12).uppercase()
                }
                prefs.edit().putString(KEY_DEVICE_UUID, uuid).apply()
            }
            return uuid
        }

    /**
     * Default human-readable phone model (e.g. "Samsung Galaxy S24").
     */
    val defaultDeviceName: String
        get() {
            val manufacturer = Build.MANUFACTURER.replaceFirstChar {
                if (it.isLowerCase()) it.titlecase(Locale.US) else it.toString()
            }
            val model = Build.MODEL
            return if (model.startsWith(manufacturer, ignoreCase = true)) {
                model
            } else {
                "$manufacturer $model"
            }
        }

    fun isServerConfigured(): Boolean = serverUrl.isNotBlank() && isValidUrl(serverUrl)

    fun isDeviceRegistered(): Boolean = deviceToken.isNotBlank()

    fun isConfigured(): Boolean = isServerConfigured() && isDeviceRegistered()

    fun clearConfiguration() {
        prefs.edit()
            .remove(KEY_SERVER_URL)
            .remove(KEY_DEVICE_TOKEN)
            .remove(KEY_CHILD_NAME)
            .remove(KEY_DEVICE_NAME)
            .remove(KEY_LAST_SYNC)
            .remove(KEY_BLOCKED_PACKAGES)
            .remove(KEY_BLOCKED_RULES)
            .remove(KEY_OFFLINE_SESSIONS)
            .apply()
    }

    /**
     * Retrieves queued offline sessions pending upload.
     */
    fun getOfflineSessions(): List<Map<String, Any>> {
        val json = prefs.getString(KEY_OFFLINE_SESSIONS, null) ?: return emptyList()
        return try {
            val type = object : com.google.gson.reflect.TypeToken<List<Map<String, Any>>>() {}.type
            gson.fromJson(json, type) ?: emptyList()
        } catch (e: Exception) {
            emptyList()
        }
    }

    /**
     * Persists offline sessions queue (capped to 200 items).
     */
    fun saveOfflineSessions(sessions: List<Map<String, Any>>) {
        val capped = if (sessions.size > 200) sessions.takeLast(200) else sessions
        prefs.edit().putString(KEY_OFFLINE_SESSIONS, gson.toJson(capped)).apply()
    }

    /**
     * Clears offline sessions queue once successfully uploaded.
     */
    fun clearOfflineSessions() {
        prefs.edit().remove(KEY_OFFLINE_SESSIONS).apply()
    }

    /**
     * Retrieves all cached blocking rules and filters out locally expired ones.
     */
    fun getBlockRules(): List<BlockRule> {
        val json = prefs.getString(KEY_BLOCKED_RULES, null) ?: return emptyList()
        return try {
            val type = object : com.google.gson.reflect.TypeToken<List<BlockRule>>() {}.type
            val rules: List<BlockRule> = gson.fromJson(json, type) ?: emptyList()
            val now = System.currentTimeMillis()
            rules.filter { it.unblockTimestamp == 0L || it.unblockTimestamp > now }
        } catch (e: Exception) {
            emptyList()
        }
    }

    fun isBedtimeActive(): Boolean = prefs.getBoolean(KEY_BEDTIME_ACTIVE, false)
    fun isScreenOffActive(): Boolean = prefs.getBoolean(KEY_SCREEN_OFF_ACTIVE, false)

    /**
     * Checks if a given package is currently blocked.
     * Evaluates expiration timestamp locally so blocks unblock on time offline.
     */
    fun isAppBlocked(pkg: String): BlockRule? {
        if (pkg.isBlank()) return null

        val isEmergencyOrDialer = pkg.contains("dialer") || pkg.contains("emergency") || pkg.contains("telecom")

        if (isScreenOffActive() && !isEmergencyOrDialer) {
            return BlockRule(
                id = -9998,
                appName = "All Applications",
                packageName = pkg,
                reason = "Screen-Off Lock Active",
                blockedAt = "",
                unblockAt = "",
                unblockTimestamp = System.currentTimeMillis() + (60 * 60 * 1000L)
            )
        }

        if (isBedtimeActive() && !isEmergencyOrDialer) {
            return BlockRule(
                id = -9999,
                appName = "All Applications",
                packageName = pkg,
                reason = "Bedtime Lock Active",
                blockedAt = "",
                unblockAt = "",
                unblockTimestamp = System.currentTimeMillis() + (60 * 60 * 1000L)
            )
        }

        val activeRules = getBlockRules()
        val now = System.currentTimeMillis()
        return activeRules.firstOrNull { rule ->
            (rule.packageName.equals(pkg, ignoreCase = true) ||
             (rule.packageName.isBlank() && rule.appName.equals(pkg, ignoreCase = true))) &&
            (rule.unblockTimestamp == 0L || rule.unblockTimestamp > now)
        }
    }

    fun getBlockedPackages(): Set<String> {
        return getBlockRules().map { it.packageName }.filter { it.isNotBlank() }.toSet()
    }

    fun setBlockRules(rules: List<BlockRule>) {
        val json = gson.toJson(rules)
        val pkgs = rules.map { it.packageName }.filter { it.isNotBlank() }.toSet()
        prefs.edit()
            .putString(KEY_BLOCKED_RULES, json)
            .putStringSet(KEY_BLOCKED_PACKAGES, pkgs)
            .apply()
    }

    // ── Battery ──

    fun getBatteryLevel(): Int {
        return try {
            val bm = ctx.getSystemService(Context.BATTERY_SERVICE) as BatteryManager
            bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
        } catch (e: Exception) {
            100
        }
    }

    // ── Server Reachability Test ──

    /**
     * Probes the server URL with a fast timeout to check reachability.
     */
    suspend fun testConnection(targetUrl: String): Pair<Boolean, String> = withContext(Dispatchers.IO) {
        val cleaned = cleanUrl(targetUrl)
        if (!isValidUrl(cleaned)) {
            return@withContext Pair(false, "Invalid URL format. Example: http://192.168.1.50:5000")
        }

        try {
            // Ping the backend ping endpoint — backend returns 401 or 200, which confirms reachability
            val request = Request.Builder()
                .url("$cleaned/api/device/ping")
                .header("User-Agent", "ScreenSense-Android")
                .get()
                .build()

            val response = testClient.newCall(request).execute()
            val code = response.code
            response.close()

            // 200, 401 (needs token), 400, or 404 all indicate the Flask server is online
            if (code in 200..499) {
                Pair(true, "✓ Server is reachable (HTTP $code)")
            } else {
                Pair(false, "Server returned HTTP error $code")
            }
        } catch (e: SocketTimeoutException) {
            Pair(false, "Connection timed out. Verify server is running and device is on same Wi-Fi.")
        } catch (e: ConnectException) {
            Pair(false, "Connection refused. Check that Flask is running and listening on 0.0.0.0.")
        } catch (e: UnknownHostException) {
            Pair(false, "Unknown host. Check the IP address or hostname.")
        } catch (e: Exception) {
            Pair(false, "Connection failed: ${e.message}")
        }
    }

    // ── 6-Digit Pairing Flow (Device Registration) ──

    /**
     * Confirms a 6-digit numeric pairing code with the Flask backend.
     * Registers this device and maps it to the corresponding child profile.
     * Saves device_token, child_name, and device_name persistently on success.
     */
    suspend fun confirmPairing(
        targetServerUrl: String,
        code: String,
        customDeviceName: String = ""
    ): Pair<Boolean, String> = withContext(Dispatchers.IO) {
        val cleanUrl = cleanUrl(targetServerUrl)
        if (!isValidUrl(cleanUrl)) {
            return@withContext Pair(false, "Invalid server URL. Please enter a valid address.")
        }
        val cleanCode = code.trim()
        if (cleanCode.length != 6 || !cleanCode.all { it.isDigit() }) {
            return@withContext Pair(false, "Pairing code must be exactly 6 digits.")
        }

        try {
            val chosenDeviceName = customDeviceName.trim().ifBlank {
                deviceName.ifBlank { defaultDeviceName }
            }
            val osVersion = "Android " + Build.VERSION.RELEASE
            val body = mapOf(
                "code" to cleanCode,
                "device_name" to chosenDeviceName,
                "device_uuid" to deviceHardwareId,
                "os_version" to osVersion,
                "battery" to getBatteryLevel()
            )

            val request = Request.Builder()
                .url("$cleanUrl/api/pairing/confirm")
                .addHeader("Content-Type", "application/json")
                .post(gson.toJson(body).toRequestBody(jsonType))
                .build()

            val response = client.newCall(request).execute()
            val responseBody = response.body?.string() ?: ""
            response.close()

            if (response.isSuccessful) {
                val data = gson.fromJson(responseBody, Map::class.java)
                val token = data["device_token"]?.toString() ?: ""
                val cName = data["child_name"]?.toString() ?: "Child"
                val dName = data["device_name"]?.toString() ?: chosenDeviceName

                if (token.isBlank()) {
                    return@withContext Pair(false, "Server did not return a valid device token.")
                }

                serverUrl = cleanUrl
                deviceToken = token
                childName = cName
                deviceName = dName

                // Fetch initial enforcement rules
                fetchEnforcement()

                Pair(true, "Successfully registered & paired to $cName ($dName)!")
            } else {
                val error = try {
                    gson.fromJson(responseBody, Map::class.java)?.get("error")?.toString()
                        ?: "HTTP ${response.code}"
                } catch (e: Exception) {
                    "HTTP ${response.code}"
                }
                Pair(false, error)
            }
        } catch (e: SocketTimeoutException) {
            Pair(false, "Network timeout. Server took too long to respond.")
        } catch (e: ConnectException) {
            Pair(false, "Cannot connect to server at $cleanUrl. Ensure server is active.")
        } catch (e: Exception) {
            e.printStackTrace()
            Pair(false, "Registration error: ${e.message}")
        }
    }

    /**
     * Validates an existing device token directly against the backend.
     * Useful for reconnecting a previously registered phone without generating a new code.
     */
    suspend fun validateAndSaveExistingToken(
        targetServerUrl: String,
        token: String,
        customDeviceName: String = ""
    ): Pair<Boolean, String> = withContext(Dispatchers.IO) {
        val cleanUrl = cleanUrl(targetServerUrl)
        val cleanToken = token.trim()
        if (!isValidUrl(cleanUrl)) return@withContext Pair(false, "Invalid server URL")
        if (cleanToken.isBlank()) return@withContext Pair(false, "Device token cannot be empty")

        try {
            val body = mapOf(
                "battery" to getBatteryLevel(),
                "active_app" to "ScreenSense Setup",
                "screen_on" to true,
                "device_uuid" to deviceHardwareId
            )
            val request = Request.Builder()
                .url("$cleanUrl/api/device/ping")
                .addHeader("Content-Type", "application/json")
                .addHeader("X-Device-Token", cleanToken)
                .post(gson.toJson(body).toRequestBody(jsonType))
                .build()

            val response = client.newCall(request).execute()
            val responseBody = response.body?.string() ?: ""
            val code = response.code
            response.close()

            if (code == 200) {
                serverUrl = cleanUrl
                deviceToken = cleanToken
                if (customDeviceName.isNotBlank()) {
                    deviceName = customDeviceName.trim()
                } else if (deviceName.isBlank()) {
                    deviceName = defaultDeviceName
                }
                fetchEnforcement()
                Pair(true, "✓ Device token verified and saved!")
            } else if (code == 401) {
                Pair(false, "Token rejected: Invalid or unknown device token.")
            } else {
                val error = try {
                    gson.fromJson(responseBody, Map::class.java)?.get("error")?.toString() ?: "HTTP $code"
                } catch (e: Exception) {
                    "HTTP $code"
                }
                Pair(false, "Verification failed: $error")
            }
        } catch (e: Exception) {
            Pair(false, "Connection error: ${e.message}")
        }
    }

    // ── Enforcement & App Blocking ──

    /**
     * Polls the server for active app blocks and updates local cache with full rule details.
     */
    suspend fun fetchEnforcement(): Pair<Boolean, List<BlockRule>> = withContext(Dispatchers.IO) {
        if (!isConfigured()) return@withContext Pair(false, emptyList())
        try {
            val request = Request.Builder()
                .url("$serverUrl/api/device/enforcement")
                .addHeader("Content-Type", "application/json")
                .addHeader("X-Device-Token", deviceToken)
                .get()
                .build()

            val response = client.newCall(request).execute()
            val responseBody = response.body?.string() ?: ""
            val code = response.code
            response.close()

            if (response.isSuccessful) {
                val data = gson.fromJson(responseBody, Map::class.java)
                val blocksMap = data["blocks"] as? Map<*, *> ?: emptyMap<Any, Any>()
                val rulesList = mutableListOf<BlockRule>()

                for ((_, valObj) in blocksMap) {
                    val b = valObj as? Map<*, *> ?: continue
                    val isBlocked = (b["blocked"] as? Boolean) ?: true
                    if (!isBlocked) {
                        // Explicitly unblocked by parent / active approved temporary pass
                        continue
                    }
                    val id = (b["id"] as? Number)?.toInt() ?: 0
                    val appName = b["app_name"]?.toString() ?: ""
                    val pkgName = b["package_name"]?.toString() ?: ""
                    val reason = b["reason"]?.toString() ?: "Parental Lock"
                    val blockedAt = b["blocked_at"]?.toString() ?: ""
                    val unblockAt = b["unblock_at"]?.toString() ?: ""

                    var unblockTs = (b["unblock_timestamp_ms"] as? Number)?.toLong() ?: 0L
                    if (unblockTs == 0L && unblockAt.isNotBlank()) {
                        try {
                            val sdf = java.text.SimpleDateFormat("yyyy-MM-dd HH:mm:ss", java.util.Locale.US)
                            val parsedDate = sdf.parse(unblockAt)
                            if (parsedDate != null) unblockTs = parsedDate.time
                        } catch (e: Exception) {
                            unblockTs = System.currentTimeMillis() + (24 * 3600 * 1000L)
                        }
                    }

                    rulesList.add(
                        BlockRule(
                            id = id,
                            appName = appName,
                            packageName = pkgName,
                            reason = reason,
                            blockedAt = blockedAt,
                            unblockAt = unblockAt,
                            unblockTimestamp = unblockTs
                        )
                    )
                }

                val bedtimeActive = (data["bedtime_active"] as? Boolean) ?: false
                val screenOffActive = (data["screen_off_active"] as? Boolean) ?: false
                prefs.edit()
                    .putBoolean(KEY_BEDTIME_ACTIVE, bedtimeActive)
                    .putBoolean(KEY_SCREEN_OFF_ACTIVE, screenOffActive)
                    .apply()

                setBlockRules(rulesList)
                Pair(true, rulesList)
            } else {
                Pair(false, getBlockRules())
            }
        } catch (e: Exception) {
            e.printStackTrace()
            Pair(false, getBlockRules())
        }
    }

    // ── API Calls (run on IO dispatcher) ──

    fun isAccessibilityEnabled(): Boolean {
        val enabledServices = android.provider.Settings.Secure.getString(
            ctx.contentResolver,
            android.provider.Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES
        ) ?: return false
        val myService = android.content.ComponentName(ctx, BlockingAccessibilityService::class.java).flattenToString()
        return enabledServices.contains(myService)
    }

    fun isUsageAccessGranted(): Boolean {
        return UsageTracker(ctx).hasPermission()
    }

    /**
     * Send a ping/heartbeat to the server with battery, app, and tamper security status.
     */
    suspend fun ping(activeApp: String = ""): Boolean = withContext(Dispatchers.IO) {
        if (!isConfigured()) return@withContext false
        try {
            val body = mapOf(
                "battery" to getBatteryLevel(),
                "active_app" to activeApp,
                "screen_on" to true,
                "accessibility_enabled" to isAccessibilityEnabled(),
                "usage_access_granted" to isUsageAccessGranted(),
                "device_uuid" to deviceHardwareId
            )
            val request = Request.Builder()
                .url("$serverUrl/api/device/ping")
                .addHeader("Content-Type", "application/json")
                .addHeader("X-Device-Token", deviceToken)
                .post(gson.toJson(body).toRequestBody(jsonType))
                .build()

            val response = client.newCall(request).execute()
            response.close()
            response.isSuccessful
        } catch (e: Exception) {
            e.printStackTrace()
            false
        }
    }

    /**
     * Sends a "Request More Time" permission request to the parent.
     */
    suspend fun requestMoreTime(
        appName: String,
        packageName: String,
        minutes: Int = 15,
        reason: String = "Finishing homework"
    ): Pair<Boolean, Int> = withContext(Dispatchers.IO) {
        if (!isConfigured()) return@withContext Pair(false, 0)
        try {
            val body = mapOf(
                "app_name" to appName,
                "package_name" to packageName,
                "minutes" to minutes,
                "reason" to reason
            )
            val request = Request.Builder()
                .url("$serverUrl/api/device/request_time")
                .addHeader("Content-Type", "application/json")
                .addHeader("X-Device-Token", deviceToken)
                .post(gson.toJson(body).toRequestBody(jsonType))
                .build()

            val response = client.newCall(request).execute()
            val resStr = response.body?.string() ?: ""
            response.close()
            if (response.isSuccessful) {
                val data = gson.fromJson(resStr, Map::class.java)
                val reqId = (data["request_id"] as? Number)?.toInt() ?: 0
                Pair(true, reqId)
            } else {
                Pair(false, 0)
            }
        } catch (e: Exception) {
            e.printStackTrace()
            Pair(false, 0)
        }
    }

    /**
     * Polls status of a submitted time request ('pending', 'approved', 'rejected').
     */
    suspend fun checkTimeRequestStatus(requestId: Int): String = withContext(Dispatchers.IO) {
        if (!isConfigured() || requestId <= 0) return@withContext "pending"
        try {
            val request = Request.Builder()
                .url("$serverUrl/api/device/request_status/$requestId")
                .addHeader("Content-Type", "application/json")
                .addHeader("X-Device-Token", deviceToken)
                .get()
                .build()

            val response = client.newCall(request).execute()
            val resStr = response.body?.string() ?: ""
            response.close()
            if (response.isSuccessful) {
                val data = gson.fromJson(resStr, Map::class.java)
                data["status"]?.toString() ?: "pending"
            } else {
                "pending"
            }
        } catch (e: Exception) {
            "pending"
        }
    }

    /**
     * Send a single app session to the server (with package_name).
     */
    suspend fun sendSession(usage: UsageTracker.AppUsage): Boolean = withContext(Dispatchers.IO) {
        if (!isConfigured()) return@withContext false
        try {
            val body = mapOf(
                "app_name" to usage.appName,
                "package_name" to usage.packageName,
                "category" to usage.category,
                "duration" to usage.durationMinutes,
                "start_time" to usage.startTime,
                "end_time" to usage.endTime,
                "source" to "android"
            )
            val request = Request.Builder()
                .url("$serverUrl/api/device/session")
                .addHeader("Content-Type", "application/json")
                .addHeader("X-Device-Token", deviceToken)
                .post(gson.toJson(body).toRequestBody(jsonType))
                .build()

            val response = client.newCall(request).execute()
            response.close()
            response.isSuccessful
        } catch (e: Exception) {
            e.printStackTrace()
            false
        }
    }

    /**
     * Bulk sync all usage data to the server (with package_name).
     * Primary sync method — sends all sessions at once.
     */
    suspend fun bulkSync(usages: List<UsageTracker.AppUsage>): SyncResult = withContext(Dispatchers.IO) {
        if (!isServerConfigured()) {
            return@withContext SyncResult(false, 0, "Server URL is not configured.")
        }
        if (!isDeviceRegistered()) {
            return@withContext SyncResult(false, 0, "Device is not registered with ScreenSense.")
        }
        if (usages.isEmpty()) {
            return@withContext SyncResult(true, 0, "No usage data to sync.")
        }

        val currentSessions = usages.map { u ->
            mapOf<String, Any>(
                "app_name" to u.appName,
                "package_name" to u.packageName,
                "category" to u.category,
                "duration" to u.durationMinutes,
                "start_time" to u.startTime,
                "end_time" to u.endTime,
                "source" to "android"
            )
        }
        val offlineSessions = getOfflineSessions()
        val allSessions = offlineSessions + currentSessions

        try {
            val body = mapOf("sessions" to allSessions)

            val request = Request.Builder()
                .url("$serverUrl/api/device/bulk")
                .addHeader("Content-Type", "application/json")
                .addHeader("X-Device-Token", deviceToken)
                .post(gson.toJson(body).toRequestBody(jsonType))
                .build()

            val response = client.newCall(request).execute()
            val code = response.code
            val responseBody = response.body?.string()
            response.close()

            if (response.isSuccessful) {
                clearOfflineSessions()
                lastSyncTime = System.currentTimeMillis()
                // Send a ping with battery info and refresh enforcement
                ping()
                fetchEnforcement()
                SyncResult(true, allSessions.size, "Synced ${allSessions.size} app sessions")
            } else if (code == 401) {
                SyncResult(false, 0, "AUTH_ERROR: Invalid or unrecognized device token.")
            } else {
                saveOfflineSessions(allSessions)
                val error = try {
                    gson.fromJson(responseBody, Map::class.java)?.get("error")?.toString()
                        ?: "HTTP $code"
                } catch (e: Exception) {
                    "HTTP $code"
                }
                SyncResult(false, 0, error)
            }
        } catch (e: SocketTimeoutException) {
            saveOfflineSessions(allSessions)
            SyncResult(false, 0, "Network timeout during sync. Cached ${allSessions.size} sessions offline.")
        } catch (e: ConnectException) {
            saveOfflineSessions(allSessions)
            SyncResult(false, 0, "Cannot connect to server at $serverUrl. Cached ${allSessions.size} sessions offline.")
        } catch (e: Exception) {
            e.printStackTrace()
            saveOfflineSessions(allSessions)
            SyncResult(false, 0, "Network error: ${e.message}. Cached ${allSessions.size} sessions offline.")
        }
    }

    /**
     * Full sync flow: collect usage stats → bulk upload → ping → fetch enforcement.
     */
    suspend fun syncNow(): SyncResult {
        val tracker = UsageTracker(ctx)
        if (!tracker.hasPermission()) {
            return SyncResult(false, 0, "Usage stats permission not granted in system settings.")
        }
        val usages = tracker.getUsage(24)
        return bulkSync(usages)
    }
}
