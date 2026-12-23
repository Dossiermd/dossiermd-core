package com.dossiermd.ui

import androidx.compose.runtime.staticCompositionLocalOf

/** The shared dialogs (`ui/design/AppWindows.kt`) hide while this is true. Here the lock closes every
 *  screen with its dialogs, so it never is. */
internal val LocalAppLocked = staticCompositionLocalOf { false }
