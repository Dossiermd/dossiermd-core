package com.dossiermd.notify

import android.content.Context
import android.content.ContextWrapper
import android.os.StrictMode
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.ProcessLifecycleOwner
import androidx.work.Configuration
import androidx.work.NetworkType
import androidx.work.WorkManager
import androidx.work.impl.WorkManagerImpl
import com.dossiermd.DossierMDApp
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.PinLock
import com.dossiermd.ui.LocalPhi
import java.io.File
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.util.ReflectionHelpers
import org.robolectric.util.ReflectionHelpers.ClassParameter

/** A person who shares a document and never opens the app again must not leave the decrypted file behind. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class OldFilesWorkerTest {
    private val context = RuntimeEnvironment.getApplication()
    private val process get() = ProcessLifecycleOwner.get().lifecycle as LifecycleRegistry

    private fun opened(name: String, ageMs: Long) = File(LocalPhi.cacheDir(context, "docs"), name).apply {
        writeText("PHI")
        assertTrue(setLastModified(System.currentTimeMillis() - ageMs))
    }

    private fun run() = runBlocking { OldFilesWorker(context, reminderWorkerParameters()).doWork() }

    @Test fun oldFilesGoWhileTheAppIsNotOnScreenAndStayWhileItIs() {
        val old = opened("old.pdf", 2 * LocalPhi.OPENED_FILE_MS)
        val recent = opened("recent.pdf", 0)
        process.handleLifecycleEvent(Lifecycle.Event.ON_START)
        try {
            run()
            assertTrue("a preview on the screen may still read it", old.exists())
        } finally {
            process.handleLifecycleEvent(Lifecycle.Event.ON_STOP)
        }

        run()

        assertFalse(old.exists())
        assertTrue("another app may still be reading it", recent.exists())
    }

    @Test fun startingTheAppSchedulesItWithoutWaitingForANetwork() {
        // Worker bodies stay paused: only what gets scheduled matters.
        val bodies = Executors.newSingleThreadExecutor().apply { execute { Thread.sleep(Long.MAX_VALUE) } }
        val operations = Executors.newSingleThreadExecutor()
        WorkManagerImpl.setDelegate(WorkManagerImpl(context, Configuration.Builder()
            .setExecutor(bodies).setWorkerCoroutineContext(bodies.asCoroutineDispatcher())
            .setTaskExecutor(operations).build()))
        // onCreate changes these for the whole process.
        val environment = ApiEnvironment.current
        val pinWrap = PinLock.outer
        val threadPolicy = StrictMode.getThreadPolicy()
        val vmPolicy = StrictMode.getVmPolicy()
        try {
            val app = DossierMDApp()
            ReflectionHelpers.callInstanceMethod<Void>(
                ContextWrapper::class.java, app, "attachBaseContext",
                ClassParameter.from(Context::class.java, context),
            )
            app.onCreate()

            val job = WorkManager.getInstance(context).getWorkInfosForUniqueWork("old-files").get(10, TimeUnit.SECONDS).single()
            assertFalse(job.state.isFinished)
            assertEquals(NetworkType.NOT_REQUIRED, job.constraints.requiredNetworkType)
            assertEquals(TimeUnit.HOURS.toMillis(3), job.periodicityInfo?.repeatIntervalMillis)
        } finally {
            ApiEnvironment.set(environment)
            PinLock.outer = pinWrap
            StrictMode.setThreadPolicy(threadPolicy)
            StrictMode.setVmPolicy(vmPolicy)
            WorkManagerImpl.setDelegate(null)
            bodies.shutdownNow()
            operations.shutdownNow()
        }
    }
}
