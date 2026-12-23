package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp
import com.dossiermd.ui.theme.LocalHighContrast
import com.dossiermd.ui.theme.SystemBarAppearance

/** The cover's own colours, the ones the homepage opens with. They never follow the accent. */
internal object Cover {
    val forest = Color(0xFF102F2D)
    val forestDark = Color(0xFF0B1F1D)
    val glow = Color(0xFF1F4F49)
    val glowDark = Color(0xFF163D39)
    val raised = Color(0xFF1C3F3B)
    val raisedDark = Color(0xFF152F2C)
    val cream = Color(0xFFF3EFE7)
    val paper = Color(0xFFF5F1E7)
    val muted = Color(0xFFC6D4CC)
    val sand = Color(0xFFE8D6AE)
    val mint = Color(0xFFA6D9CB)
    val ink = Color(0xFF221F1A)
    val error = Color(0xFFF6B3A1)
}

/** True inside [SignInCover], where fields and buttons are larger and the main button is cream. */
internal val LocalOnCover = staticCompositionLocalOf { false }

/**
 * The look of every signed-out screen: the deep green, paper lettering and cream button the homepage
 * opens with, in both themes. It is a colour scheme of its own, so everything drawn on it (fields,
 * checkboxes, pickers, dialogs) follows. It fills the window and keeps [content] between the system
 * bars, the camera cut-out and the keyboard: Android 15 and later draw the app behind them.
 */
@Composable
internal fun SignInCover(content: @Composable () -> Unit) {
    val outer = MaterialTheme.colorScheme
    val dark = outer.background.luminance() < 0.5f
    val contrast = LocalHighContrast.current
    val base = if (dark) Cover.forestDark else Cover.forest
    val raised = if (dark) Cover.raisedDark else Cover.raised
    val glow = if (dark) Cover.glowDark else Cover.glow
    val soft = if (contrast) Color.White else Cover.muted
    val line = Cover.cream.copy(alpha = if (contrast) 0.85f else 0.46f).compositeOver(base)
    val type = MaterialTheme.typography
    SystemBarAppearance(base, restore = outer.background)
    MaterialTheme(
        colorScheme = outer.copy(
            primary = Cover.mint, onPrimary = Cover.ink, secondary = Cover.mint,
            background = base, onBackground = Cover.paper,
            surface = raised, onSurface = Cover.paper, surfaceVariant = raised, onSurfaceVariant = soft,
            surfaceContainerLowest = raised, surfaceContainerLow = raised, surfaceContainer = raised,
            surfaceContainerHigh = raised, surfaceContainerHighest = raised,
            outline = line, outlineVariant = line, error = Cover.error, onError = Cover.ink,
        ),
        typography = type.copy(
            headlineMedium = type.headlineMedium.copy(fontSize = 34.sp, lineHeight = 38.sp),
            titleMedium = type.titleMedium.copy(fontSize = 17.sp, lineHeight = 22.sp),
            bodyMedium = type.bodyMedium.copy(fontSize = 15.sp, lineHeight = 22.sp),
            bodySmall = type.bodySmall.copy(fontSize = 14.sp, lineHeight = 20.sp),
            labelLarge = type.labelLarge.copy(fontSize = 15.sp, lineHeight = 20.sp),
            labelMedium = type.labelMedium.copy(fontSize = 14.sp, lineHeight = 18.sp, fontWeight = FontWeight.SemiBold),
        ),
    ) {
        CompositionLocalProvider(LocalOnCover provides true, LocalContentColor provides Cover.paper) {
            Box(
                Modifier.fillMaxSize().background(base)
                    .drawBehind {
                        if (!contrast) drawRect(Brush.radialGradient(listOf(glow, Color.Transparent), Offset(size.width * 0.85f, 0f), size.width))
                    }
                    .safeDrawingPadding(),
            ) { content() }
        }
    }
}
