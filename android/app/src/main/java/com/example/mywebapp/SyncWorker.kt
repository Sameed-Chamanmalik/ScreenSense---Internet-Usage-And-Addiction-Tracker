package com.example.mywebapp

import android.content.Context
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import java.util.concurrent.TimeUnit

/**
 * Periodic WorkManager worker that keeps child device usage telemetry
 * synced with the ScreenSense backend every 15 minutes, even when the
 * main app activity is closed.
 *
 * Adheres to Android background restrictions and power optimization guidelines:
 * - Requires connected network constraint
 * - Caps maximum retry attempts to 3 to prevent battery drain
 * - Handles authentication failures gracefully
 */
class SyncWorker(
    appContext: Context,
    workerParams: WorkerParameters
) : CoroutineWorker(appContext, workerParams) {

    companion object {
        const val WORK_NAME = "ScreenSensePeriodicSync"
        const val ONE_TIME_WORK_NAME = "ScreenSenseImmediateSync"
        private const val MAX_RETRIES = 3

        /**
         * Enqueues the 15-minute periodic background sync job.
         */
        fun enqueuePeriodicSync(context: Context) {
            val constraints = Constraints.Builder()
                .setRequiredNetworkType(NetworkType.CONNECTED)
                .build()

            val syncRequest = PeriodicWorkRequestBuilder<SyncWorker>(
                15, TimeUnit.MINUTES,
                5, TimeUnit.MINUTES
            )
                .setConstraints(constraints)
                .build()

            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                WORK_NAME,
                ExistingPeriodicWorkPolicy.KEEP,
                syncRequest
            )
        }

        /**
         * Enqueues an immediate one-time sync job.
         */
        fun enqueueImmediateSync(context: Context) {
            val constraints = Constraints.Builder()
                .setRequiredNetworkType(NetworkType.CONNECTED)
                .build()

            val request = OneTimeWorkRequestBuilder<SyncWorker>()
                .setConstraints(constraints)
                .build()

            WorkManager.getInstance(context).enqueueUniqueWork(
                ONE_TIME_WORK_NAME,
                ExistingWorkPolicy.REPLACE,
                request
            )
        }
    }

    override suspend fun doWork(): Result {
        val syncService = SyncService(applicationContext)

        // 1. Guard: Check if device is configured
        if (!syncService.isConfigured()) {
            return Result.success()
        }

        // 2. Guard: Check if Usage Access permission is granted
        val usageTracker = UsageTracker(applicationContext)
        if (!usageTracker.hasPermission()) {
            return Result.success()
        }

        // 3. Guard: Prevent infinite retry loops on prolonged outage
        if (runAttemptCount >= MAX_RETRIES) {
            return Result.failure()
        }

        return try {
            val res = syncService.syncNow()
            if (res.success) {
                Result.success()
            } else {
                // If token is invalid / rejected, do not retry
                if (res.message.contains("AUTH_ERROR") || res.message.contains("unrecognized device token")) {
                    Result.failure()
                } else {
                    Result.retry()
                }
            }
        } catch (e: Exception) {
            e.printStackTrace()
            Result.retry()
        }
    }
}
