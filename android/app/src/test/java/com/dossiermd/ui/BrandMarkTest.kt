package com.dossiermd.ui

import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertHeightIsEqualTo
import androidx.compose.ui.test.assertWidthIsEqualTo
import androidx.compose.ui.test.assertCountEquals
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.DossierMDTheme
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Pins the mark's variant resolution, its generated path and its accessibility.
 *
 * Twin of `ios/DossierMDTests/BrandMarkTests.swift` (same vectors); the web half is
 * `web/src/components/BrandMark.test.tsx`.
 *
 * Robolectric with native graphics, not plain JUnit: a Compose `Path` on Android is a wrapped
 * `android.graphics.Path`, whose bounds are a stub that returns zeros on the bare JVM. Measuring
 * the real `toPath()` result checks exactly what [BrandMark] draws, rather than a re-derivation
 * from the parser's node list.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class BrandMarkTest {
    @get:Rule val compose = createComposeRule()

    @Test fun autoIsReversedOnADarkBackgroundAndPrimaryOnALightOne() {
        assertEquals(BrandMarkVariant.Reversed, resolveVariant(BrandMarkVariant.Auto, darkBackground = true))
        assertEquals(BrandMarkVariant.Primary, resolveVariant(BrandMarkVariant.Auto, darkBackground = false))
    }

    @Test fun explicitVariantsPassThrough() {
        for (variant in listOf(BrandMarkVariant.Primary, BrandMarkVariant.Reversed, BrandMarkVariant.Ink)) {
            assertEquals(variant, resolveVariant(variant, darkBackground = true))
            assertEquals(variant, resolveVariant(variant, darkBackground = false))
        }
    }

    @Test fun theBodyParsesToTheGeneratedBounds() {
        val path = PathParser().parsePathString(BrandMarkPaths.BODY).toPath()
        assertFalse(path.isEmpty)
        val bounds = path.getBounds()
        assertEquals(BrandMarkPaths.MIN_X, bounds.left, 0.01f)
        assertEquals(BrandMarkPaths.MIN_Y, bounds.top, 0.01f)
        assertEquals(BrandMarkPaths.MIN_X + BrandMarkPaths.WIDTH, bounds.right, 0.01f)
        assertEquals(BrandMarkPaths.MIN_Y + BrandMarkPaths.HEIGHT, bounds.bottom, 0.01f)
    }

    /** The site header's 34 px box draws an 18 px D (the small mark); the sign-in's 44 dp box, 23.3 dp. */
    @Test fun aDDrawnUnder24dpUsesTheSmallMark() {
        assertTrue(usesSmallMark(34.dp * (BrandMarkPaths.BOX_MARK_HEIGHT / 100f)))
        assertTrue(usesSmallMark(44.dp * (BrandMarkPaths.BOX_MARK_HEIGHT / 100f)))
        assertFalse(usesSmallMark(46.dp * (BrandMarkPaths.BOX_MARK_HEIGHT / 100f)))
        assertTrue(usesSmallMark(23.9.dp))
        assertFalse(usesSmallMark(24.dp))
    }

    @Test fun theSmallBodyKeepsTheSilhouette() {
        val bounds = PathParser().parsePathString(BrandMarkPaths.BODY_SMALL).toPath().getBounds()
        assertEquals(BrandMarkPaths.MIN_X, bounds.left, 0.01f)
        assertEquals(BrandMarkPaths.MIN_Y, bounds.top, 0.01f)
        assertEquals(BrandMarkPaths.MIN_X + BrandMarkPaths.WIDTH, bounds.right, 0.01f)
        assertEquals(BrandMarkPaths.MIN_Y + BrandMarkPaths.HEIGHT, bounds.bottom, 0.01f)
    }

    @Test fun aBoxedMarkIsAHeightSquare() {
        compose.setContent {
            DossierMDTheme { BrandMark(height = 44.dp, boxed = true, contentDescription = "Boxed") }
        }
        compose.onNodeWithContentDescription("Boxed").assertWidthIsEqualTo(44.dp).assertHeightIsEqualTo(44.dp)
    }

    @Test fun anUnnamedMarkIsDecorativeAndANamedOneIsAnImage() {
        compose.setContent {
            DossierMDTheme {
                BrandMark()
                BrandMark(boxed = true, contentDescription = "DossierMD")
            }
        }
        compose.onAllNodes(SemanticsMatcher.keyIsDefined(SemanticsProperties.Role)).assertCountEquals(1)
        compose.onNodeWithContentDescription("DossierMD")
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Image))
    }

    /** The sign-in mark sits above the "DossierMD" wordmark, so TalkBack must not hear the name twice. */
    @Test fun theSignInMarkDoesNotRepeatTheWordmark() {
        val api = FakeApi()
        try {
            val vm = testViewModel(api.repository())
            compose.renderScreen { LoginScreen(vm) }
            compose.onAllNodesWithText("DossierMD", substring = false).assertCountEquals(1)
            compose.onAllNodesWithContentDescription("DossierMD", substring = true).assertCountEquals(0)
        } finally {
            api.stop()
        }
    }
}
