package com.example.mywebapp

import android.accessibilityservice.AccessibilityService
import android.content.Intent
import android.content.pm.PackageManager
import android.view.accessibility.AccessibilityEvent
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * Accessibility service that detects when a restricted app is launched
 * into the foreground and immediately brings up the ScreenSense blocking overlay.
 *
 * Real-time interception:
 * - Listens for TYPE_WINDOW_STATE_CHANGED events
 * - Evaluates local rule cache and expiry timestamps
 * - Periodically syncs active enforcement rules with backend
 */
class BlockingAccessibilityService : AccessibilityService() {

    companion object {
        @Volatile
        var isRunning = false
            private set
    }

    private lateinit var syncService: SyncService
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var lastEnforcementCheck = 0L
    private var lastBlockedPkg = ""
    private var lastBlockedTime = 0L

    override fun onServiceConnected() {
        super.onServiceConnected()
        isRunning = true
        syncService = SyncService(this)
        scope.launch {
            syncService.fetchEnforcement()
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        isRunning = false
    }

    private var continuousScreenStartTime = System.currentTimeMillis()
    private var lastBreakNoticeTime = 0L
    private var lastEventTime = System.currentTimeMillis()
    private val BREAK_INTERVAL_MS = 60 * 60 * 1000L // 60 minutes

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event == null || event.eventType != AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) {
            return
        }

        val pkg = event.packageName?.toString() ?: return
        if (pkg == packageName) return // Don't block our own app

        // Skip standard system UI & launchers
        if (pkg.startsWith("com.android.systemui") ||
            pkg.startsWith("com.android.launcher") ||
            pkg.startsWith("com.google.android.apps.nexuslauncher") ||
            pkg.startsWith("com.sec.android.app.launcher") ||
            pkg == "android") {
            return
        }

        if (!::syncService.isInitialized) {
            syncService = SyncService(this)
        }

        val now = System.currentTimeMillis()

        // Reset continuous timer if gap between events > 5 minutes (user took a break)
        if (now - lastEventTime > 5 * 60 * 1000L) {
            continuousScreenStartTime = now
        }
        lastEventTime = now

        // 60-Minute Continuous Screen-Use Mindful Break Reminder
        if ((now - continuousScreenStartTime) >= BREAK_INTERVAL_MS && (now - lastBreakNoticeTime) > 30 * 60 * 1000L) {
            lastBreakNoticeTime = now
            android.os.Handler(android.os.Looper.getMainLooper()).post {
                android.widget.Toast.makeText(
                    applicationContext,
                    "🧘 ScreenSense: You've been on your screen for 60 mins. Rest your eyes (20-20-20 rule) and take a stretch!",
                    android.widget.Toast.LENGTH_LONG
                ).show()
            }
        }

        // Refresh enforcement state periodically (every 30 seconds when active)
        if (now - lastEnforcementCheck > 30_000) {
            lastEnforcementCheck = now
            scope.launch {
                syncService.fetchEnforcement()
            }
        }

        // Check if package has an active, non-expired block rule
        val matchingRule = syncService.isAppBlocked(pkg)
        if (matchingRule != null) {
            // Debounce rapid repeat events for the same package within 1.5 seconds
            if (pkg == lastBlockedPkg && (now - lastBlockedTime) < 1500) {
                return
            }
            lastBlockedPkg = pkg
            lastBlockedTime = now

            val appName = if (matchingRule.appName.isNotBlank()) {
                matchingRule.appName
            } else {
                try {
                    val pm = packageManager
                    val ai = pm.getApplicationInfo(pkg, 0)
                    pm.getApplicationLabel(ai).toString()
                } catch (e: Exception) {
                    pkg.substringAfterLast('.').replaceFirstChar { it.uppercase() }
                }
            }

            val blockIntent = Intent(this, BlockOverlayActivity::class.java).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                putExtra(BlockOverlayActivity.EXTRA_PACKAGE_NAME, pkg)
                putExtra(BlockOverlayActivity.EXTRA_APP_NAME, appName)
                putExtra(BlockOverlayActivity.EXTRA_REASON, matchingRule.reason)
                putExtra(BlockOverlayActivity.EXTRA_UNBLOCK_TIME, matchingRule.unblockAt)
                putExtra(BlockOverlayActivity.EXTRA_UNBLOCK_TIMESTAMP, matchingRule.unblockTimestamp)
            }
            startActivity(blockIntent)
        }
    }

    override fun onInterrupt() {}
}
