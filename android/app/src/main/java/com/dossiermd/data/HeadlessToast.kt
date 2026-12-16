package com.dossiermd.data

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.widget.Toast

/**
 * The one confirmation channel for a caller with no screen of its own — the home-screen widget's
 * actions and the notification action. Posted to the main looper with the application context,
 * so it is safe from any thread, including the Default dispatcher Glance runs actions on.
 */
internal fun headlessToast(context: Context, text: String, isCurrent: () -> Boolean = { true }) {
    val app = context.applicationContext
    Handler(Looper.getMainLooper()).post {
        if (!isCurrent()) return@post
        Toast.makeText(app, text, Toast.LENGTH_SHORT).show()
    }
}
