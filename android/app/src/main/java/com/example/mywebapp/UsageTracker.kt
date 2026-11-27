package com.example.mywebapp

import android.app.AppOpsManager
import android.app.usage.UsageStatsManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Process
import android.provider.Settings
import java.text.SimpleDateFormat
import java.util.Locale

/**
 * Queries Android UsageStatsManager for real app usage data.
 * Maps package names → human-readable app names + categories
 * matching the Flask backend's APP_CATALOG.
 */
class UsageTracker(private val ctx: Context) {

    data class AppUsage(
        val appName: String,
        val packageName: String,
        val category: String,
        val durationMinutes: Double,
        val startTime: String,
        val endTime: String
    )

    /** Package name → (Display Name, Category) */
    private val packageMap = mapOf(
        "com.instagram.android"         to Pair("Instagram", "Social Media"),
        "com.google.android.youtube"    to Pair("YouTube", "Video"),
        "com.whatsapp"                  to Pair("WhatsApp", "Social Media"),
        "com.google.android.gm"         to Pair("Gmail", "Productivity"),
        "com.android.chrome"            to Pair("Chrome", "Productivity"),
        "com.google.android.apps.maps"  to Pair("Google Maps", "Productivity"),
        "com.netflix.mediaclient"       to Pair("Netflix", "Video"),
        "com.spotify.music"             to Pair("Spotify", "Other"),
        "com.twitter.android"           to Pair("X (Twitter)", "Social Media"),
        "com.facebook.katana"           to Pair("Facebook", "Social Media"),
        "com.snapchat.android"          to Pair("Snapchat", "Social Media"),
        "com.google.android.apps.messaging" to Pair("Messages", "Social Media"),
        "org.telegram.messenger"        to Pair("Telegram", "Social Media"),
        "com.dts.freefireth"            to Pair("Free Fire", "Games"),
        "com.supercell.clashofclans"    to Pair("Clash of Clans", "Games"),
        "com.kiloo.subwaysurf"          to Pair("Subway Surfers", "Games"),
        "com.pubg.imobile"              to Pair("BGMI", "Games"),
        "com.activision.callofduty.shooter" to Pair("COD Mobile", "Games"),
        "in.org.npci.upiapp"            to Pair("BHIM UPI", "Productivity"),
        "com.phonepe.app"               to Pair("PhonePe", "Productivity"),
        "com.google.android.apps.docs"  to Pair("Google Docs", "Productivity"),
        "com.google.android.apps.classroom" to Pair("Google Classroom", "Education"),
        "com.microsoft.teams"           to Pair("MS Teams", "Education"),
        "com.amazon.avod.thirdpartyclient" to Pair("Prime Video", "Video"),
        "com.disney.disneyplus"         to Pair("Disney+", "Video"),
        "in.startv.hotstar"             to Pair("Hotstar", "Video"),
        "com.jio.jioplay.tv"            to Pair("JioTV", "Video"),
        "com.vscode.edit"               to Pair("VS Code", "Productivity"),
    )

    /** System packages we should skip */
    private val skipPrefixes = listOf(
        "com.android.systemui",
        "com.android.launcher",
        "com.android.settings",
        "com.android.vending",      // Play Store
        "com.google.android.gms",   // Google Play Services
        "com.google.android.inputmethod",
        "com.android.providers",
        "com.android.deskclock",
        "com.android.dialer",
        "com.android.phone",
        "com.android.incallui",
        "com.google.android.dialer",
        "com.google.android.permissioncontroller",
        "com.android.permissioncontroller",
        "com.google.android.packageinstaller",
        "com.android.packageinstaller",
        "com.google.android.marvin.talkback",
        "com.google.android.setupwizard",
        "com.motorola.launcher3",
        "com.motorola.uxcore",
        "android",
    )

    private val dateFormat = SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US)
    private val prefs = ctx.getSharedPreferences("screensense_usage_tracker", Context.MODE_PRIVATE)

    /**
     * Filters out ScreenSense itself, launcher/home screen, system overlays, and background packages.
     */
    fun isSystemOrIgnored(pkg: String): Boolean {
        if (pkg == ctx.packageName) return true
        if (skipPrefixes.any { pkg.startsWith(it) }) return true
        val lower = pkg.lowercase(Locale.ROOT)
        if (lower.contains("launcher") || lower.contains("dialer") || lower.contains("incall")) return true
        val homePkg = getHomeLauncherPackage()
        if (homePkg != null && pkg == homePkg) return true
        if (!packageMap.containsKey(pkg)) {
            val launchIntent = try { ctx.packageManager.getLaunchIntentForPackage(pkg) } catch (e: Exception) { null }
            if (launchIntent == null) return true
        }
        return false
    }

    private fun getHomeLauncherPackage(): String? {
        return try {
            val intent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME)
            val resolve = ctx.packageManager.resolveActivity(intent, PackageManager.MATCH_DEFAULT_ONLY)
            resolve?.activityInfo?.packageName
        } catch (e: Exception) {
            null
        }
    }

    /**
     * Check if the app has permission to read usage stats.
     */
    fun hasPermission(): Boolean {
        val aom = ctx.getSystemService(Context.APP_OPS_SERVICE) as AppOpsManager
        val mode = aom.checkOpNoThrow(
            AppOpsManager.OPSTR_GET_USAGE_STATS,
            Process.myUid(),
            ctx.packageName
        )
        return mode == AppOpsManager.MODE_ALLOWED
    }

    /**
     * Open the system settings screen where the user grants Usage Access.
     */
    fun requestPermission() {
        val intent = Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS)
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        ctx.startActivity(intent)
    }

    /**
     * Query real usage stats for the last [hours] hours.
     * Reconstructs discrete, non-overlapping foreground sessions from UsageEvents.
     */
    fun getUsage(hours: Int = 24): List<AppUsage> {
        if (!hasPermission()) return emptyList()

        val usm = ctx.getSystemService(Context.USAGE_STATS_SERVICE) as UsageStatsManager
        val endTime = System.currentTimeMillis()
        val startTime = endTime - (hours * 3600 * 1000L)

        // 1. Primary: Reconstruct precise foreground sessions from UsageEvents
        val eventUsages = getUsageFromEvents(usm, startTime, endTime)
        if (eventUsages.isNotEmpty()) {
            return eventUsages.sortedByDescending { it.durationMinutes }
        }

        // 2. Fallback: queryUsageStats with delta tracking
        return getUsageFromStats(usm, startTime, endTime).sortedByDescending { it.durationMinutes }
    }

    private fun getUsageFromEvents(usm: UsageStatsManager, startTime: Long, endTime: Long): List<AppUsage> {
        val events = usm.queryEvents(startTime, endTime) ?: return emptyList()
        val event = android.app.usage.UsageEvents.Event()

        var activePkg: String? = null
        var activeStartTime: Long = 0L
        val rawIntervals = mutableMapOf<String, MutableList<Pair<Long, Long>>>()

        while (events.hasNextEvent()) {
            events.getNextEvent(event)
            val pkg = event.packageName ?: continue
            val time = event.timeStamp
            val isIgnored = isSystemOrIgnored(pkg)

            when (event.eventType) {
                1 -> { // MOVE_TO_FOREGROUND / ACTIVITY_RESUMED
                    if (isIgnored) {
                        // Launcher, Home screen, or system UI became foreground.
                        // Close the previously active tracked app at this transition timestamp.
                        if (activePkg != null) {
                            if (time > activeStartTime) {
                                rawIntervals.getOrPut(activePkg!!) { mutableListOf() }.add(Pair(activeStartTime, time))
                            }
                            activePkg = null
                            activeStartTime = 0L
                        }
                    } else {
                        // A trackable user app became foreground.
                        // Close previous active app if it was different.
                        if (activePkg != null && activePkg != pkg) {
                            if (time > activeStartTime) {
                                rawIntervals.getOrPut(activePkg!!) { mutableListOf() }.add(Pair(activeStartTime, time))
                            }
                            activePkg = pkg
                            activeStartTime = time
                        } else if (activePkg == null) {
                            activePkg = pkg
                            activeStartTime = time
                        }
                        // If activePkg == pkg, continue current session without resetting start time.
                    }
                }
                2, 23 -> { // MOVE_TO_BACKGROUND (2) / ACTIVITY_STOPPED (23)
                    if (activePkg != null && activePkg == pkg) {
                        if (time > activeStartTime) {
                            rawIntervals.getOrPut(pkg) { mutableListOf() }.add(Pair(activeStartTime, time))
                        }
                        activePkg = null
                        activeStartTime = 0L
                    }
                }
                16, 17, 26 -> { // SCREEN_NON_INTERACTIVE (16), KEYGUARD_SHOWN (17), DEVICE_SHUTDOWN (26)
                    if (activePkg != null) {
                        if (time > activeStartTime) {
                            rawIntervals.getOrPut(activePkg!!) { mutableListOf() }.add(Pair(activeStartTime, time))
                        }
                        activePkg = null
                        activeStartTime = 0L
                    }
                }
            }
        }

        // Close ongoing session if currently active at sync time (boundary preservation)
        if (activePkg != null && endTime > activeStartTime) {
            val ongoingMs = endTime - activeStartTime
            // Avoid synthetic multi-hour intervals if device was idle or events were missed
            if (ongoingMs <= 30 * 60 * 1000L) {
                rawIntervals.getOrPut(activePkg!!) { mutableListOf() }.add(Pair(activeStartTime, endTime))
            }
            activePkg = null
        }

        val result = mutableListOf<AppUsage>()
        for ((pkg, intervals) in rawIntervals) {
            val merged = mergeIntervals(intervals)
            val (appName, category) = packageMap[pkg] ?: resolveFromPackageManager(pkg)

            for (interval in merged) {
                val durMs = interval.second - interval.first
                val minutes = durMs / 60000.0
                if (minutes < 0.08) continue // Filter out micro-switches under 5 seconds

                result.add(
                    AppUsage(
                        appName = appName,
                        packageName = pkg,
                        category = category,
                        durationMinutes = Math.round(minutes * 10.0) / 10.0,
                        startTime = dateFormat.format(interval.first),
                        endTime = dateFormat.format(interval.second)
                    )
                )
            }
        }
        return result
    }

    private fun mergeIntervals(intervals: List<Pair<Long, Long>>): List<Pair<Long, Long>> {
        if (intervals.isEmpty()) return emptyList()
        val sorted = intervals.sortedBy { it.first }
        val merged = mutableListOf<Pair<Long, Long>>()
        var curStart = sorted[0].first
        var curEnd = sorted[0].second

        for (i in 1 until sorted.size) {
            val next = sorted[i]
            if (next.first <= curEnd + 1000L) {
                curEnd = maxOf(curEnd, next.second)
            } else {
                merged.add(Pair(curStart, curEnd))
                curStart = next.first
                curEnd = next.second
            }
        }
        merged.add(Pair(curStart, curEnd))
        return merged
    }

    private fun getUsageFromStats(usm: UsageStatsManager, startTime: Long, endTime: Long): List<AppUsage> {
        val stats = usm.queryUsageStats(UsageStatsManager.INTERVAL_DAILY, startTime, endTime) ?: return emptyList()
        val result = mutableListOf<AppUsage>()

        for (stat in stats) {
            val pkg = stat.packageName ?: continue
            if (isSystemOrIgnored(pkg)) continue

            val totalMs = stat.totalTimeInForeground
            if (totalMs < 60000L) continue

            val lastSyncedKey = "last_synced_fg_$pkg"
            val lastSyncedMs = prefs.getLong(lastSyncedKey, 0L)

            val deltaMs = if (totalMs >= lastSyncedMs) totalMs - lastSyncedMs else totalMs
            val deltaMins = deltaMs / 60000.0
            if (deltaMins < 0.5) continue

            prefs.edit().putLong(lastSyncedKey, totalMs).apply()

            val (appName, category) = packageMap[pkg] ?: resolveFromPackageManager(pkg)
            val appEndTimeMs = if (stat.lastTimeUsed in (startTime + 1)..endTime) stat.lastTimeUsed else endTime
            val appStartTimeMs = Math.max(startTime, appEndTimeMs - deltaMs)

            result.add(
                AppUsage(
                    appName = appName,
                    packageName = pkg,
                    category = category,
                    durationMinutes = Math.round(deltaMins * 10.0) / 10.0,
                    startTime = dateFormat.format(appStartTimeMs),
                    endTime = dateFormat.format(appEndTimeMs)
                )
            )
        }
        return result
    }

    /**
     * Fallback: try to get the app label from PackageManager.
     */
    private fun resolveFromPackageManager(pkg: String): Pair<String, String> {
        return try {
            val pm = ctx.packageManager
            val ai = pm.getApplicationInfo(pkg, PackageManager.GET_META_DATA)
            val label = pm.getApplicationLabel(ai).toString()
            Pair(label, guessCategory(pkg))
        } catch (e: Exception) {
            // Package not found — use package name as-is
            val shortName = pkg.substringAfterLast('.')
                .replaceFirstChar { it.uppercase() }
            Pair(shortName, "Other")
        }
    }

    /**
     * Guess category from package name patterns.
     */
    private fun guessCategory(pkg: String): String {
        return when {
            pkg.contains("game", ignoreCase = true) -> "Games"
            pkg.contains("video", ignoreCase = true) -> "Video"
            pkg.contains("player", ignoreCase = true) -> "Video"
            pkg.contains("social", ignoreCase = true) -> "Social Media"
            pkg.contains("chat", ignoreCase = true) -> "Social Media"
            pkg.contains("messenger", ignoreCase = true) -> "Social Media"
            pkg.contains("office", ignoreCase = true) -> "Productivity"
            pkg.contains("learn", ignoreCase = true) -> "Education"
            pkg.contains("school", ignoreCase = true) -> "Education"
            else -> "Other"
        }
    }
}
