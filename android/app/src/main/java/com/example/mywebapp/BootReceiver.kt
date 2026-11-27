package com.example.mywebapp

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch

/**
 * BroadcastReceiver that listens for device boot completion (ACTION_BOOT_COMPLETED).
 * Restores WorkManager background periodic synchronization and refreshes local
 * app blocking enforcement rules from persistent cache and backend.
 */
class BootReceiver : BroadcastReceiver() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED) {
            val syncService = SyncService(context.applicationContext)

            // Re-schedule WorkManager periodic sync
            SyncWorker.enqueuePeriodicSync(context.applicationContext)

            // If configured, fetch fresh enforcement rules from backend
            if (syncService.isConfigured()) {
                scope.launch {
                    try {
                        syncService.fetchEnforcement()
                    } catch (e: Exception) {
                        e.printStackTrace()
                    }
                }
            }
        }
    }
}
