package com.dossiermd

import android.graphics.Canvas
import android.graphics.drawable.RippleDrawable
import org.robolectric.annotation.Implementation
import org.robolectric.annotation.Implements
import org.robolectric.shadows.ShadowDrawable

/**
 * Tap ripples draw nothing in tests. Compose draws them with the platform's [RippleDrawable], whose animation runs on
 * wall-clock time, so a screenshot taken after a tap caught a phase set by the machine's speed. Compose's own focus and
 * hover highlights are drawn elsewhere and still show. On for every test through `robolectric.properties`; pinned by
 * `ScreenshotComparisonTest`.
 */
@Implements(RippleDrawable::class)
class NoTapRipple : ShadowDrawable() {
    @Implementation
    protected fun draw(@Suppress("UNUSED_PARAMETER") canvas: Canvas) = Unit
}
