package com.example.mywebapp

import android.annotation.SuppressLint
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.webkit.JavascriptInterface
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * ScreenSense MainActivity — WebView dashboard + real usage data sync.
 *
 * On launch:
 *   1. Verifies server URL and device registration (redirects to Setup if unconfigured)
 *   2. Checks Usage Stats permission → prompts if not granted
 *   3. Checks Accessibility permission for hard app blocking
 *   4. Loads the Flask dashboard in a WebView
 *   5. Provides "Sync Now" button that collects real UsageStats and
 *      POSTs them to /api/device/bulk
 *   6. Provides "Settings" button to update server URL or re-pair device
 *
 * The WebView also has a JS interface so the dashboard can trigger
 * syncs directly from the web UI.
 */
class MainActivity : AppCompatActivity() {

    private lateinit var webView: WebView
    private lateinit var syncButton: Button
    private lateinit var statusText: TextView
    private lateinit var syncService: SyncService
    private lateinit var usageTracker: UsageTracker

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val dateFormat = SimpleDateFormat("HH:mm:ss", Locale.US)

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        syncService = SyncService(this)
        usageTracker = UsageTracker(this)

        // If app is not configured (first launch or reset), launch setup screen immediately
        if (!syncService.isConfigured()) {
            val intent = Intent(this, PairingActivity::class.java)
            startActivity(intent)
            finish()
            return
        }

        // Build the UI programmatically
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.MATCH_PARENT
            )
        }

        // Status bar at top
        statusText = TextView(this).apply {
            text = "ScreenSense"
            setPadding(24, 16, 24, 8)
            textSize = 12f
            setTextColor(0xFF475569.toInt())
            setBackgroundColor(0xFFF1F5F9.toInt())
        }
        root.addView(statusText)

        // Action button bar
        val buttonBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(16, 8, 16, 8)
            setBackgroundColor(0xFFFFFFFF.toInt())
        }

        syncButton = Button(this).apply {
            text = "📡 Sync Now"
            textSize = 12f
            isAllCaps = false
            setOnClickListener { doSync() }
        }
        buttonBar.addView(syncButton, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1.3f))

        val pairButton = Button(this).apply {
            text = "🔗 Setup"
            textSize = 12f
            isAllCaps = false
            setOnClickListener {
                startActivity(Intent(this@MainActivity, PairingActivity::class.java))
            }
        }
        buttonBar.addView(pairButton, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 0.85f))

        val settingsButton = Button(this).apply {
            text = "⚙ Settings"
            textSize = 12f
            isAllCaps = false
            setOnClickListener { showSettingsDialog() }
        }
        buttonBar.addView(settingsButton, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 0.95f))

        root.addView(buttonBar)

        // WebView fills the rest
        webView = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.loadWithOverviewMode = true
            settings.useWideViewPort = true
            webViewClient = object : WebViewClient() {
                override fun onReceivedError(
                    view: WebView?,
                    request: WebResourceRequest?,
                    error: WebResourceError?
                ) {
                    super.onReceivedError(view, request, error)
                    if (request?.isForMainFrame == true) {
                        updateStatus("⚠️ Cannot reach backend at ${syncService.serverUrl}. Check Wi-Fi or tap Settings to update URL.")
                    }
                }
            }
            webChromeClient = WebChromeClient()
            addJavascriptInterface(SyncBridge(), "ScreenSenseBridge")
        }
        root.addView(webView, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f
        ))

        setContentView(root)

        // Enqueue background 15-min periodic sync via WorkManager
        SyncWorker.enqueuePeriodicSync(this)

        // Check permissions and load dashboard
        checkPermissionsAndLoad()
    }

    /**
     * Check permissions and load dashboard.
     */
    private fun checkPermissionsAndLoad() {
        // 1. Check Usage Stats permission
        if (!usageTracker.hasPermission()) {
            AlertDialog.Builder(this)
                .setTitle("Usage Access Required")
                .setMessage(
                    "ScreenSense needs Usage Access to track app screen time and enforce wellbeing limits.\n\n" +
                    "Tap 'Open Settings', find 'ScreenSense' (or MyWebApp), and enable access."
                )
                .setPositiveButton("Open Settings") { _, _ ->
                    usageTracker.requestPermission()
                }
                .setNegativeButton("Later") { d, _ -> d.dismiss() }
                .setCancelable(false)





                .show()
        }

        // 2. Check Accessibility permission for app blocking
        checkAccessibilityPermission()

        // 3. Update status & load web dashboard
        val child = if (syncService.childName.isNotBlank()) " [${syncService.childName}]" else ""
        val tokenPreview = if (syncService.deviceToken.length > 8) syncService.deviceToken.take(8) + "…" else syncService.deviceToken
        updateStatus("Ready$child — Token: $tokenPreview")
        loadDashboard()
    }

    private fun isAccessibilityEnabled(): Boolean {
        val enabledServices = android.provider.Settings.Secure.getString(
            contentResolver,
            android.provider.Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES
        ) ?: return false
        val myService = android.content.ComponentName(this, BlockingAccessibilityService::class.java).flattenToString()
        return enabledServices.contains(myService)
    }

    private fun checkAccessibilityPermission() {
        if (!isAccessibilityEnabled()) {
            AlertDialog.Builder(this)
                .setTitle("🛡️ App Blocking Setup")
                .setMessage(
                    "To enforce app time limits and lock restricted apps, ScreenSense uses Accessibility Service.\n\n" +
                    "Tap 'Enable' to open Accessibility settings, then turn on ScreenSense."
                )
                .setPositiveButton("Enable") { _, _ ->
                    val intent = Intent(android.provider.Settings.ACTION_ACCESSIBILITY_SETTINGS)
                    startActivity(intent)
                }
                .setNegativeButton("Later") { d, _ -> d.dismiss() }
                .show()
        }
    }

    /**
     * Clean settings dialog allowing modification of Server URL and viewing device status.
     * Hard-coded demo tokens are completely removed.
     */
    private fun showSettingsDialog() {
        val scroll = ScrollView(this)
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(40, 24, 40, 16)
        }

        // Current Server URL Section
        layout.addView(TextView(this).apply {
            text = "Backend Server URL"
            textSize = 13f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(0xFF1E293B.toInt())
        })

        val serverInput = EditText(this).apply {
            hint = "http://192.168.1.100:5000"
            setText(syncService.serverUrl)
            textSize = 14f
            setPadding(16, 16, 16, 16)
            setBackgroundColor(0xFFF1F5F9.toInt())
        }
        layout.addView(serverInput)

        // Connection test row
        val testRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, 8, 0, 16)
        }
        val testStatusText = TextView(this).apply {
            textSize = 12f
            setPadding(16, 0, 0, 0)
        }
        val testBtn = Button(this).apply {
            text = "⚡ Test Server"
            textSize = 11f
            isAllCaps = false
            setOnClickListener {
                val urlToTest = serverInput.text.toString().trim()
                if (urlToTest.isBlank()) {
                    testStatusText.text = "Enter URL first"
                    testStatusText.setTextColor(0xFFDC2626.toInt())
                    return@setOnClickListener
                }
                testStatusText.text = "Connecting…"
                testStatusText.setTextColor(0xFF64748B.toInt())
                scope.launch {
                    val (ok, msg) = syncService.testConnection(urlToTest)
                    testStatusText.text = msg
                    testStatusText.setTextColor(if (ok) 0xFF16A34A.toInt() else 0xFFDC2626.toInt())
                }
            }
        }
        testRow.addView(testBtn)
        testRow.addView(testStatusText)
        layout.addView(testRow)

        // Current Device Info
        layout.addView(TextView(this).apply {
            text = "Device Registration Details"
            textSize = 13f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(0xFF1E293B.toInt())
            setPadding(0, 8, 0, 4)
        })

        val infoCard = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(0xFFF8FAFC.toInt())
            setPadding(20, 16, 20, 16)
        }

        val childName = if (syncService.childName.isNotBlank()) syncService.childName else "Not assigned"
        val devName = if (syncService.deviceName.isNotBlank()) syncService.deviceName else syncService.defaultDeviceName
        val token = if (syncService.deviceToken.isNotBlank()) syncService.deviceToken else "Not registered"

        infoCard.addView(TextView(this).apply { text = "• Child: $childName"; textSize = 12f; setTextColor(0xFF334155.toInt()) })
        infoCard.addView(TextView(this).apply { text = "• Device: $devName"; textSize = 12f; setTextColor(0xFF334155.toInt()) })
        infoCard.addView(TextView(this).apply { text = "• Token: $token"; textSize = 12f; typeface = Typeface.MONOSPACE; setTextColor(0xFF334155.toInt()) })
        infoCard.addView(TextView(this).apply { text = "• Hardware ID: ${syncService.deviceHardwareId}"; textSize = 11f; setTextColor(0xFF94A3B8.toInt()) })

        val accessEnabled = isAccessibilityEnabled()
        val accessStatus = if (accessEnabled) "✓ Active (Enabled)" else "⚠️ Inactive (Tap to Enable)"
        val accessColor = if (accessEnabled) 0xFF16A34A.toInt() else 0xFFDC2626.toInt()
        infoCard.addView(TextView(this).apply {
            text = "• Blocker Service: $accessStatus"
            textSize = 12f
            setTextColor(accessColor)
            setPadding(0, 4, 0, 0)
            if (!accessEnabled) {
                setOnClickListener {
                    startActivity(Intent(android.provider.Settings.ACTION_ACCESSIBILITY_SETTINGS))
                }
            }
        })

        layout.addView(infoCard)

        // Re-Pair / Reset Actions
        val actionRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, 16, 0, 0)
        }

        val rePairBtn = Button(this).apply {
            text = "🔗 Re-Pair Device"
            textSize = 11f
            isAllCaps = false
            setOnClickListener {
                startActivity(Intent(this@MainActivity, PairingActivity::class.java))
            }
        }
        actionRow.addView(rePairBtn)

        val resetBtn = Button(this).apply {
            text = "Reset Config"
            textSize = 11f
            isAllCaps = false
            setBackgroundColor(0x00000000)
            setTextColor(0xFFDC2626.toInt())
            setOnClickListener {
                AlertDialog.Builder(this@MainActivity)
                    .setTitle("Reset Configuration?")
                    .setMessage("This will clear the saved server URL and device token, returning to first-launch setup.")
                    .setPositiveButton("Reset") { _, _ ->
                        syncService.clearConfiguration()
                        val intent = Intent(this@MainActivity, PairingActivity::class.java).apply {
                            addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_NEW_TASK)
                        }
                        startActivity(intent)
                        finish()
                    }
                    .setNegativeButton("Cancel", null)
                    .show()
            }
        }
        actionRow.addView(resetBtn)
        layout.addView(actionRow)

        scroll.addView(layout)

        AlertDialog.Builder(this)
            .setTitle("ScreenSense Settings")
            .setView(scroll)
            .setPositiveButton("Save URL") { _, _ ->
                val newUrl = SyncService.cleanUrl(serverInput.text.toString().trim())
                if (newUrl.isNotBlank() && SyncService.isValidUrl(newUrl)) {
                    syncService.serverUrl = newUrl
                    updateStatus("Server updated: $newUrl")
                    loadDashboard()
                    Toast.makeText(this, "✓ Server URL saved", Toast.LENGTH_SHORT).show()
                } else {
                    Toast.makeText(this, "Invalid server URL format", Toast.LENGTH_SHORT).show()
                }
            }
            .setNegativeButton("Close", null)
            .show()
    }

    /**
     * Load the Flask web dashboard in the WebView.
     */
    private fun loadDashboard() {
        val url = syncService.serverUrl
        if (url.isNotBlank() && SyncService.isValidUrl(url)) {
            webView.loadUrl(url)
        }
    }

    /**
     * Core sync action — collects real usage data from UsageStatsManager and uploads.
     */
    private fun doSync() {
        if (!usageTracker.hasPermission()) {
            Toast.makeText(this, "⚠ Grant Usage Access in Settings first", Toast.LENGTH_LONG).show()
            usageTracker.requestPermission()
            return
        }
        if (!syncService.isConfigured()) {
            Toast.makeText(this, "⚠ Device not configured. Open Setup.", Toast.LENGTH_SHORT).show()
            startActivity(Intent(this, PairingActivity::class.java))
            return
        }

        syncButton.isEnabled = false
        syncButton.text = "Syncing…"
        updateStatus("⏳ Collecting usage stats from device…")

        scope.launch {
            try {
                // 1. Collect real usage
                val usages = withContext(Dispatchers.IO) { usageTracker.getUsage(24) }
                updateStatus("📊 Found ${usages.size} apps — uploading…")

                if (usages.isEmpty()) {
                    updateStatus("No app usage found (> 1 min). Checking enforcement…")
                    val (_, rules) = withContext(Dispatchers.IO) { syncService.fetchEnforcement() }
                    updateStatus("Ready. ${rules.size} active block rules cached.")
                    Toast.makeText(this@MainActivity, "Rules refreshed (${rules.size} active)", Toast.LENGTH_SHORT).show()
                    return@launch
                }

                // 2. Bulk sync to server
                val result = syncService.bulkSync(usages)

                if (result.success) {
                    val topApps = usages.take(3).joinToString(", ") {
                        "${it.appName} (${it.durationMinutes}m)"
                    }
                    updateStatus("✅ Synced ${result.sessionsSent} apps at ${dateFormat.format(Date())}\nTop: $topApps")
                    Toast.makeText(this@MainActivity, "✓ ${result.sessionsSent} apps synced!", Toast.LENGTH_SHORT).show()

                    // Refresh the WebView to show new telemetry data
                    webView.reload()
                } else {
                    // Check if token was rejected
                    if (result.message.contains("AUTH_ERROR") || result.message.contains("Invalid or unrecognized device token")) {
                        updateStatus("❌ Device token invalid or expired. Please re-pair.")
                        AlertDialog.Builder(this@MainActivity)
                            .setTitle("Authentication Error")
                            .setMessage("The server rejected your device token. This phone may have been unlinked from the parental dashboard.\n\nWould you like to re-pair?")
                            .setPositiveButton("Re-Pair") { _, _ ->
                                startActivity(Intent(this@MainActivity, PairingActivity::class.java))
                            }
                            .setNegativeButton("Cancel", null)
                            .show()
                    } else {
                        updateStatus("❌ Sync failed: ${result.message}")
                        Toast.makeText(this@MainActivity, "Sync failed: ${result.message}", Toast.LENGTH_LONG).show()
                    }
                }
            } catch (e: Exception) {
                updateStatus("❌ Error: ${e.message}")
                Toast.makeText(this@MainActivity, "Error: ${e.message}", Toast.LENGTH_LONG).show()
            } finally {
                syncButton.isEnabled = true
                syncButton.text = "📡 Sync Now"
            }
        }
    }

    private fun updateStatus(msg: String) {
        statusText.text = msg
    }

    override fun onResume() {
        super.onResume()
        // If coming back from Setup and now configured, load dashboard if not already loaded
        if (syncService.isConfigured()) {
            val child = if (syncService.childName.isNotBlank()) " [${syncService.childName}]" else ""
            val tokenPreview = if (syncService.deviceToken.length > 8) syncService.deviceToken.take(8) + "…" else syncService.deviceToken
            updateStatus("Ready$child — Token: $tokenPreview")
            if (webView.url.isNullOrBlank()) {
                loadDashboard()
            }
            scope.launch {
                syncService.fetchEnforcement()
            }
        }
    }

    @Suppress("DEPRECATION")
    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (webView.canGoBack()) {
            webView.goBack()
        } else {
            super.onBackPressed()
        }
    }

    /**
     * JavaScript interface — lets the web dashboard trigger sync
     * via:  window.ScreenSenseBridge.triggerSync()
     */
    inner class SyncBridge {
        @JavascriptInterface
        fun triggerSync() {
            runOnUiThread { doSync() }
        }

        @JavascriptInterface
        fun getDeviceToken(): String = syncService.deviceToken

        @JavascriptInterface
        fun getLastSyncTime(): Long = syncService.lastSyncTime

        @JavascriptInterface
        fun hasUsagePermission(): Boolean = usageTracker.hasPermission()
    }
}
