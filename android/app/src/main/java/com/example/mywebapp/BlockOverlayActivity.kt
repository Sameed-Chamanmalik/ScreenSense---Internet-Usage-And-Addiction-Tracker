package com.example.mywebapp

import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.cardview.widget.CardView
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit

/**
 * Full-screen blocking overlay displayed when a child attempts to open
 * an application that has an active parental block or exceeded limit.
 *
 * Displays:
 * - Blocked application name
 * - Lock reason
 * - Real-time countdown timer of remaining block time
 * - "Return to Home Screen" button
 * - Overrides back button to redirect to Home, preventing UI bypass
 */
class BlockOverlayActivity : AppCompatActivity() {

    companion object {
        const val EXTRA_PACKAGE_NAME = "EXTRA_PACKAGE_NAME"
        const val EXTRA_APP_NAME = "EXTRA_APP_NAME"
        const val EXTRA_REASON = "EXTRA_REASON"
        const val EXTRA_UNBLOCK_TIME = "EXTRA_UNBLOCK_TIME"
        const val EXTRA_UNBLOCK_TIMESTAMP = "EXTRA_UNBLOCK_TIMESTAMP"
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var timerJob: Job? = null

    private lateinit var countdownText: TextView
    private lateinit var expiryTimeText: TextView
    private lateinit var unblockStatusText: TextView

    private var unblockTimestampMs: Long = 0L
    private var appName: String = "This app"
    private var packageNameStr: String = ""

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        appName = intent.getStringExtra(EXTRA_APP_NAME) ?: "This Application"
        packageNameStr = intent.getStringExtra(EXTRA_PACKAGE_NAME) ?: ""
        val reason = intent.getStringExtra(EXTRA_REASON) ?: "Parental Lock"
        val unblockTimeStr = intent.getStringExtra(EXTRA_UNBLOCK_TIME) ?: ""
        unblockTimestampMs = intent.getLongExtra(EXTRA_UNBLOCK_TIMESTAMP, 0L)

        // If timestamp was 0 but string was provided, attempt parse
        if (unblockTimestampMs == 0L && unblockTimeStr.isNotBlank()) {
            try {
                val sdf = SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US)
                val d = sdf.parse(unblockTimeStr)
                if (d != null) unblockTimestampMs = d.time
            } catch (e: Exception) {
                unblockTimestampMs = System.currentTimeMillis() + (24 * 3600 * 1000L)
            }
        }

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(48, 72, 48, 48)
            setBackgroundColor(0xFF0A0F1D.toInt()) // Deep midnight void
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.MATCH_PARENT
            )
        }

        val iconView = TextView(this).apply {
            text = "🧘"
            textSize = 58f
            gravity = Gravity.CENTER
            setPadding(0, 16, 0, 12)
        }
        root.addView(iconView)

        val titleView = TextView(this).apply {
            text = "Stopped by Parent"
            textSize = 28f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(0xFFF8FAFC.toInt())
            gravity = Gravity.CENTER
            setPadding(0, 4, 0, 4)
        }
        root.addView(titleView)

        val appView = TextView(this).apply {
            text = "This application has been temporarily blocked by your parent."
            textSize = 15f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(0xFF38BDF8.toInt()) // Neon Cyan
            gravity = Gravity.CENTER
            setPadding(0, 0, 0, 10)
        }
        root.addView(appView)

        val reasonBadge = TextView(this).apply {
            text = "Target: $appName • $reason"
            textSize = 12.5f
            setTextColor(0xFF94A3B8.toInt())
            setBackgroundColor(0xFF162032.toInt())
            setPadding(28, 10, 28, 10)
            gravity = Gravity.CENTER
        }
        root.addView(reasonBadge)

        // ── Modern Frosted Timer Card ──
        val timerCard = CardView(this).apply {
            radius = 28f
            cardElevation = 0f
            setCardBackgroundColor(0xFF131D31.toInt())
            val params = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { setMargins(0, 36, 0, 28) }
            layoutParams = params
        }

        val timerContent = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(32, 28, 32, 28)
        }

        val timerHeader = TextView(this).apply {
            text = "REMAINING FOCUS TIME"
            textSize = 11f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(0xFF64748B.toInt())
            gravity = Gravity.CENTER
            setPadding(0, 0, 0, 8)
        }
        timerContent.addView(timerHeader)

        countdownText = TextView(this).apply {
            text = "Calculating time…"
            textSize = 34f
            typeface = Typeface.MONOSPACE
            setTextColor(0xFFFFFFFF.toInt())
            gravity = Gravity.CENTER
            setPadding(0, 0, 0, 8)
        }
        timerContent.addView(countdownText)

        expiryTimeText = TextView(this).apply {
            text = if (unblockTimeStr.isNotBlank()) "Unlocks at $unblockTimeStr" else ""
            textSize = 12f
            setTextColor(0xFF94A3B8.toInt())
            gravity = Gravity.CENTER
        }
        timerContent.addView(expiryTimeText)

        unblockStatusText = TextView(this).apply {
            visibility = View.GONE
            textSize = 13.5f
            setTextColor(0xFF34D399.toInt()) // Emerald
            gravity = Gravity.CENTER
            setPadding(0, 12, 0, 0)
        }
        timerContent.addView(unblockStatusText)

        timerCard.addView(timerContent)
        root.addView(timerCard)

        val descView = TextView(this).apply {
            text = "You can try again when the restriction ends."
            textSize = 13.5f
            setTextColor(0xFF94A3B8.toInt())
            gravity = Gravity.CENTER
            setPadding(20, 0, 20, 32)
        }
        root.addView(descView)

        val requestTimeBtn = Button(this).apply {
            text = "✋ Ask for 15 More Minutes"
            textSize = 14.5f
            isAllCaps = false
            setBackgroundColor(0xFF4F46E5.toInt()) // Royal Indigo
            setTextColor(Color.WHITE)
            setPadding(32, 20, 32, 20)
            setOnClickListener {
                showRequestTimeDialog()
            }
        }
        val reqBtnParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { setMargins(0, 0, 0, 14) }
        root.addView(requestTimeBtn, reqBtnParams)

        val homeButton = Button(this).apply {
            text = "🏠 Return to Home Screen"
            textSize = 14f
            isAllCaps = false
            setBackgroundColor(0xFF1E293B.toInt())
            setTextColor(0xFFCBD5E1.toInt())
            setPadding(32, 18, 32, 18)
            setOnClickListener {
                goToHome()
            }
        }
        val btnParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        )
        root.addView(homeButton, btnParams)

        setContentView(root)

        startCountdown()
    }

    private var pendingRequestId: Int = 0
    private var pollJob: Job? = null

    private fun showRequestTimeDialog() {
        val input = android.widget.EditText(this).apply {
            hint = "Reason (e.g. Finishing school assignment)"
            setText("Finishing homework assignment")
            textSize = 14f
            setPadding(24, 20, 24, 20)
        }

        androidx.appcompat.app.AlertDialog.Builder(this)
            .setTitle("Request Extra Time")
            .setMessage("Send a request to your parent for 15 more minutes on $appName.")
            .setView(input)
            .setPositiveButton("Send Request") { _, _ ->
                val reasonText = input.text.toString().trim()
                scope.launch {
                    val sync = SyncService(this@BlockOverlayActivity)
                    val (ok, reqId) = sync.requestMoreTime(appName, packageNameStr, 15, reasonText)
                    if (ok) {
                        pendingRequestId = reqId
                        unblockStatusText.text = "⏳ Request sent! Waiting for parent approval…"
                        unblockStatusText.setTextColor(0xFF38BDF8.toInt())
                        unblockStatusText.visibility = View.VISIBLE
                        startPollingApproval()
                    } else {
                        android.widget.Toast.makeText(this@BlockOverlayActivity, "Could not send request. Check connection.", android.widget.Toast.LENGTH_SHORT).show()
                    }
                }
            }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun startPollingApproval() {
        pollJob?.cancel()
        pollJob = scope.launch {
            val sync = SyncService(this@BlockOverlayActivity)
            while (isActive && pendingRequestId > 0) {
                delay(4000)
                val status = sync.checkTimeRequestStatus(pendingRequestId)
                if (status == "approved") {
                    unblockStatusText.text = "🎉 Parent Approved! +15 Minutes Added"
                    unblockStatusText.setTextColor(0xFF34D399.toInt())
                    countdownText.text = "Unlocked"
                    countdownText.setTextColor(0xFF34D399.toInt())
                    sync.fetchEnforcement()
                    delay(1500)
                    finish()
                    break
                } else if (status == "rejected") {
                    unblockStatusText.text = "Parent declined the request."
                    unblockStatusText.setTextColor(0xFFF87171.toInt())
                    break
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        appName = intent.getStringExtra(EXTRA_APP_NAME) ?: appName
        val newTs = intent.getLongExtra(EXTRA_UNBLOCK_TIMESTAMP, 0L)
        if (newTs > 0) unblockTimestampMs = newTs
        startCountdown()
    }

    private fun startCountdown() {
        timerJob?.cancel()
        if (unblockTimestampMs <= 0L) {
            countdownText.text = "Locked by Parent"
            return
        }

        timerJob = scope.launch {
            while (isActive) {
                val now = System.currentTimeMillis()
                val diffMs = unblockTimestampMs - now

                if (diffMs <= 0) {
                    countdownText.text = "00:00:00"
                    unblockStatusText.text = "✓ Lock expired! You can now use $appName."
                    unblockStatusText.visibility = View.VISIBLE
                    // Finish after 2 seconds to allow opening the app
                    delay(2000)
                    finish()
                    break
                }

                val hours = TimeUnit.MILLISECONDS.toHours(diffMs)
                val minutes = TimeUnit.MILLISECONDS.toMinutes(diffMs) % 60
                val seconds = TimeUnit.MILLISECONDS.toSeconds(diffMs) % 60

                countdownText.text = if (hours > 0) {
                    String.format(Locale.US, "%02d:%02d:%02d", hours, minutes, seconds)
                } else {
                    String.format(Locale.US, "%02d:%02d", minutes, seconds)
                }

                delay(1000)
            }
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        timerJob?.cancel()
        pollJob?.cancel()
    }

    @Suppress("DEPRECATION")
    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        goToHome()
    }

    private fun goToHome() {
        val homeIntent = Intent(Intent.ACTION_MAIN).apply {
            addCategory(Intent.CATEGORY_HOME)
            flags = Intent.FLAG_ACTIVITY_NEW_TASK
        }
        startActivity(homeIntent)
        finish()
    }
}
