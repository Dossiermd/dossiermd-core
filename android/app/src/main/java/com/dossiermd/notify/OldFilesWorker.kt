package com.dossiermd.notify

import android.content.Context
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.ProcessLifecycleOwner
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.dossiermd.ui.LocalPhi
import java.util.concurrent.TimeUnit

/**
 * Deletes old opened files ([LocalPhi.clearOldFiles]) while the app isn't used.
 *
 * Its own job, not a step of another one: the reminder poll stops at an app lock, the health sync can
 * be turned off, and both wait for a network.
 */
class OldFilesWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        // What the person is looking at may still offer its file.
        if (!ProcessLifecycleOwner.get().lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) {
            LocalPhi.clearOldFiles(applicationContext, keepOwnSince = LocalPhi.startedAt)
        }
        return Result.success()
    }

    companion object {
        fun schedule(context: Context) {
            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                "old-files",
                ExistingPeriodicWorkPolicy.UPDATE,
                PeriodicWorkRequestBuilder<OldFilesWorker>(3, TimeUnit.HOURS).build(),
            )
        }
    }
}
