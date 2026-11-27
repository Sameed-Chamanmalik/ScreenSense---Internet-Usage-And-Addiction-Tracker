package com.example.mywebapp

import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.text.InputFilter
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.cardview.widget.CardView
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * First-Launch Setup Screen & Device Registration for ScreenSense.
 * Allows entering the configurable backend URL, testing connection,
 * auto-detecting device identity, and registering via 6-digit pairing code
 * or connecting with an existing device token.
 */
class PairingActivity : AppCompatActivity() {

    private lateinit var syncService: SyncService
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)

    private lateinit var serverInput: EditText
    private lateinit var testConnectionBtn: Button
    private lateinit var serverStatusText: TextView
    private lateinit var deviceNameInput: EditText
    private lateinit var codeInput: EditText
    private lateinit var pairBtn: Button
    private lateinit var progressBar: ProgressBar
    private lateinit var errorBanner: TextView

    // Manual token section
    private lateinit var manualTokenContainer: LinearLayout
    private lateinit var manualTokenInput: EditText
    private lateinit var manualTokenBtn: Button

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        syncService = SyncService(this)

        val scroll = ScrollView(this).apply {
            isFillViewport = true
            setBackgroundColor(0xFFF8FAFC.toInt())
        }

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(40, 48, 40, 48)
            gravity = Gravity.CENTER_HORIZONTAL
        }

        // Header
        val headerIcon = TextView(this).apply {
            text = "🛡️"
            textSize = 44f
            gravity = Gravity.CENTER
            setPadding(0, 0, 0, 8)
        }
        root.addView(headerIcon)

        val title = TextView(this).apply {
            text = "ScreenSense Setup"
            textSize = 24f
            typeface = Typeface.DEFAULT_BOLD
            gravity = Gravity.CENTER
            setTextColor(0xFF0F172A.toInt())
            setPadding(0, 0, 0, 6)
        }
        root.addView(title)

        val subtitle = TextView(this).apply {
            text = "Configure your backend server and pair this device to begin monitoring screen time and wellbeing."
            textSize = 13f
            gravity = Gravity.CENTER
            setTextColor(0xFF64748B.toInt())
            setPadding(0, 0, 0, 24)
        }
        root.addView(subtitle)

        // Error / Status Banner
        errorBanner = TextView(this).apply {
            visibility = View.GONE
            textSize = 13f
            setTextColor(0xFFDC2626.toInt())
            setBackgroundColor(0xFFFEE2E2.toInt())
            setPadding(24, 16, 24, 16)
            gravity = Gravity.CENTER
        }
        root.addView(errorBanner)

        // ─────────────────────────────────────────────────────────────
        // CARD 1: SERVER CONFIGURATION
        // ─────────────────────────────────────────────────────────────
        val serverCard = createCardLayout()
        val serverCardContent = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(28, 24, 28, 24)
        }

        val serverHeader = TextView(this).apply {
            text = "🌐 1. Server Configuration"
            textSize = 15f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(0xFF1E293B.toInt())
            setPadding(0, 0, 0, 6)
        }
        serverCardContent.addView(serverHeader)

        val serverHelp = TextView(this).apply {
            text = "Enter your ScreenSense Flask backend URL (e.g. your computer's local IP or domain)."
            textSize = 12f
            setTextColor(0xFF64748B.toInt())
            setPadding(0, 0, 0, 12)
        }
        serverCardContent.addView(serverHelp)

        serverInput = EditText(this).apply {
            hint = "http://192.168.1.100:5000"
            if (syncService.serverUrl.isNotBlank()) {
                setText(syncService.serverUrl)
            }
            textSize = 14f
            inputType = InputType.TYPE_TEXT_VARIATION_URI
            setPadding(20, 20, 20, 20)
            setBackgroundColor(0xFFF1F5F9.toInt())
        }
        serverCardContent.addView(serverInput)

        val testRow = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, 12, 0, 4)
        }

        testConnectionBtn = Button(this).apply {
            text = "⚡ Test Connection"
            textSize = 12f
            isAllCaps = false
            setOnClickListener { testServerConnection() }
        }
        testRow.addView(testConnectionBtn)

        serverStatusText = TextView(this).apply {
            text = ""
            textSize = 12f
            setPadding(16, 0, 0, 0)
        }
        testRow.addView(serverStatusText)

        serverCardContent.addView(testRow)
        serverCard.addView(serverCardContent)
        root.addView(serverCard, cardParams())

        // ─────────────────────────────────────────────────────────────
        // CARD 2: DEVICE IDENTITY
        // ─────────────────────────────────────────────────────────────
        val deviceCard = createCardLayout()
        val deviceCardContent = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(28, 24, 28, 24)
        }

        val deviceHeader = TextView(this).apply {
            text = "📱 2. Device Identity"
            textSize = 15f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(0xFF1E293B.toInt())
            setPadding(0, 0, 0, 6)
        }
        deviceCardContent.addView(deviceHeader)

        val deviceHelp = TextView(this).apply {
            text = "Device Name"
            textSize = 12f
            setTextColor(0xFF64748B.toInt())
        }
        deviceCardContent.addView(deviceHelp)

        deviceNameInput = EditText(this).apply {
            val currentName = if (syncService.deviceName.isNotBlank()) syncService.deviceName else syncService.defaultDeviceName
            setText(currentName)
            textSize = 14f
            setPadding(20, 20, 20, 20)
            setBackgroundColor(0xFFF1F5F9.toInt())
        }
        deviceCardContent.addView(deviceNameInput)

        val hardwareIdBadge = TextView(this).apply {
            text = "Hardware ID: ${syncService.deviceHardwareId}"
            textSize = 11f
            setTextColor(0xFF94A3B8.toInt())
            setPadding(4, 8, 4, 4)
        }
        deviceCardContent.addView(hardwareIdBadge)

        deviceCard.addView(deviceCardContent)
        root.addView(deviceCard, cardParams())

        // ─────────────────────────────────────────────────────────────
        // CARD 3: DEVICE REGISTRATION (6-DIGIT PAIRING)
        // ─────────────────────────────────────────────────────────────
        val pairCard = createCardLayout()
        val pairCardContent = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(28, 24, 28, 24)
        }

        val pairHeader = TextView(this).apply {
            text = "🔑 3. Register & Pair Device"
            textSize = 15f
            typeface = Typeface.DEFAULT_BOLD
            setTextColor(0xFF1E293B.toInt())
            setPadding(0, 0, 0, 6)
        }
        pairCardContent.addView(pairHeader)

        val pairDesc = TextView(this).apply {
            text = "On your parent dashboard, open Children → Pair Device and enter the 6-digit code shown:"
            textSize = 12f
            setTextColor(0xFF64748B.toInt())
            setPadding(0, 0, 0, 12)
        }
        pairCardContent.addView(pairDesc)

        codeInput = EditText(this).apply {
            hint = "000000"
            textSize = 26f
            typeface = Typeface.MONOSPACE
            gravity = Gravity.CENTER
            inputType = InputType.TYPE_CLASS_NUMBER
            filters = arrayOf(InputFilter.LengthFilter(6))
            setPadding(24, 20, 24, 20)
            setBackgroundColor(0xFFF1F5F9.toInt())
        }
        pairCardContent.addView(codeInput)

        progressBar = ProgressBar(this).apply {
            visibility = View.GONE
            setPadding(0, 20, 0, 20)
        }
        pairCardContent.addView(progressBar)

        pairBtn = Button(this).apply {
            text = "🔗 Register & Connect"
            textSize = 15f
            isAllCaps = false
            setOnClickListener { submitPairing() }
        }
        val pairBtnParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { setMargins(0, 16, 0, 0) }
        pairCardContent.addView(pairBtn, pairBtnParams)

        // ─────────────────────────────────────────────────────────────
        // MANUAL TOKEN RECONNECT TOGGLE
        // ─────────────────────────────────────────────────────────────
        val toggleManualBtn = Button(this).apply {
            text = "Already have a Device Token? Reconnect here"
            textSize = 11f
            isAllCaps = false
            setBackgroundColor(0x00000000)
            setTextColor(0xFF3B82F6.toInt())
            setOnClickListener {
                manualTokenContainer.visibility =
                    if (manualTokenContainer.visibility == View.VISIBLE) View.GONE else View.VISIBLE
            }
        }
        pairCardContent.addView(toggleManualBtn)

        manualTokenContainer = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = View.GONE
            setPadding(0, 12, 0, 0)
        }

        val manualTokenHelp = TextView(this).apply {
            text = "Enter the assigned device token (e.g. from the Devices list on the dashboard):"
            textSize = 12f
            setTextColor(0xFF64748B.toInt())
            setPadding(0, 0, 0, 8)
        }
        manualTokenContainer.addView(manualTokenHelp)

        manualTokenInput = EditText(this).apply {
            hint = "e.g. SS-PHONE-A1B2"
            if (syncService.deviceToken.isNotBlank()) {
                setText(syncService.deviceToken)
            }
            textSize = 13f
            typeface = Typeface.MONOSPACE
            setPadding(20, 16, 20, 16)
            setBackgroundColor(0xFFF1F5F9.toInt())
        }
        manualTokenContainer.addView(manualTokenInput)

        manualTokenBtn = Button(this).apply {
            text = "Verify & Save Token"
            textSize = 12f
            isAllCaps = false
            setOnClickListener { submitManualToken() }
        }
        manualTokenContainer.addView(manualTokenBtn)

        pairCardContent.addView(manualTokenContainer)
        pairCard.addView(pairCardContent)
        root.addView(pairCard, cardParams())

        // Bottom cancel/skip button if already configured
        if (syncService.isConfigured()) {
            val backButton = Button(this).apply {
                text = "← Back to ScreenSense Dashboard"
                textSize = 13f
                isAllCaps = false
                setBackgroundColor(0x00000000)
                setTextColor(0xFF64748B.toInt())
                setOnClickListener { finish() }
            }
            root.addView(backButton)
        }

        scroll.addView(root)
        setContentView(scroll)
    }

    private fun createCardLayout(): CardView {
        return CardView(this).apply {
            radius = 16f
            cardElevation = 4f
            setCardBackgroundColor(0xFFFFFFFF.toInt())
        }
    }

    private fun cardParams(): LinearLayout.LayoutParams {
        return LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply {
            setMargins(0, 0, 0, 24)
        }
    }

    private fun showError(msg: String) {
        errorBanner.text = msg
        errorBanner.visibility = View.VISIBLE
    }

    private fun clearError() {
        errorBanner.text = ""
        errorBanner.visibility = View.GONE
    }

    private fun testServerConnection() {
        val rawUrl = serverInput.text.toString().trim()
        if (rawUrl.isBlank()) {
            serverStatusText.text = "Enter a URL first"
            serverStatusText.setTextColor(0xFFDC2626.toInt())
            return
        }

        testConnectionBtn.isEnabled = false
        serverStatusText.text = "Testing…"
        serverStatusText.setTextColor(0xFF64748B.toInt())

        scope.launch {
            val (ok, msg) = syncService.testConnection(rawUrl)
            testConnectionBtn.isEnabled = true
            serverStatusText.text = msg
            if (ok) {
                serverStatusText.setTextColor(0xFF16A34A.toInt())
                clearError()
                // Auto-format field with cleaned URL
                serverInput.setText(SyncService.cleanUrl(rawUrl))
            } else {
                serverStatusText.setTextColor(0xFFDC2626.toInt())
            }
        }
    }

    private fun submitPairing() {
        clearError()
        val rawUrl = serverInput.text.toString().trim()
        val code = codeInput.text.toString().trim()
        val dName = deviceNameInput.text.toString().trim()

        if (rawUrl.isBlank()) {
            showError("Please enter the ScreenSense server URL.")
            return
        }
        if (!SyncService.isValidUrl(rawUrl)) {
            showError("Invalid server URL format. Example: http://192.168.1.100:5000")
            return
        }
        if (code.length != 6 || !code.all { it.isDigit() }) {
            showError("Please enter the 6-digit numeric pairing code from the parental dashboard.")
            return
        }

        // Disable buttons and show progress
        setLoading(true)

        scope.launch {
            val (ok, msg) = syncService.confirmPairing(rawUrl, code, dName)
            setLoading(false)

            if (ok) {
                Toast.makeText(this@PairingActivity, "✓ $msg", Toast.LENGTH_LONG).show()
                // Enqueue background WorkManager sync
                SyncWorker.enqueuePeriodicSync(applicationContext)

                val intent = Intent(this@PairingActivity, MainActivity::class.java).apply {
                    addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                startActivity(intent)
                finish()
            } else {
                showError("Registration failed: $msg")
                Toast.makeText(this@PairingActivity, msg, Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun submitManualToken() {
        clearError()
        val rawUrl = serverInput.text.toString().trim()
        val token = manualTokenInput.text.toString().trim()
        val dName = deviceNameInput.text.toString().trim()

        if (rawUrl.isBlank() || !SyncService.isValidUrl(rawUrl)) {
            showError("Please enter a valid server URL first.")
            return
        }
        if (token.isBlank()) {
            showError("Please enter the device token.")
            return
        }

        setLoading(true)

        scope.launch {
            val (ok, msg) = syncService.validateAndSaveExistingToken(rawUrl, token, dName)
            setLoading(false)

            if (ok) {
                Toast.makeText(this@PairingActivity, "✓ $msg", Toast.LENGTH_LONG).show()
                SyncWorker.enqueuePeriodicSync(applicationContext)

                val intent = Intent(this@PairingActivity, MainActivity::class.java).apply {
                    addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                startActivity(intent)
                finish()
            } else {
                showError("Token validation failed: $msg")
                Toast.makeText(this@PairingActivity, msg, Toast.LENGTH_LONG).show()
            }
        }
    }

    private fun setLoading(loading: Boolean) {
        progressBar.visibility = if (loading) View.VISIBLE else View.GONE
        pairBtn.isEnabled = !loading
        manualTokenBtn.isEnabled = !loading
        testConnectionBtn.isEnabled = !loading
    }
}
