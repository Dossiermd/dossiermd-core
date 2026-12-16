package com.dossiermd.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.RoundRect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathFillType
import androidx.compose.ui.graphics.drawscope.withTransform
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

/**
 * The DossierMD mark — the one logo composable on Android.
 * Twins: web `shared/src/brand/BrandMark.tsx` ↔ iOS `ios/DossierMD/UI/BrandMark.swift` (same
 * variants; all three draw the paths `scripts/build_brand.py` generates from
 * `brand/source/mark.svg`, here [BrandMarkPaths]).
 *
 * - `boxed` draws the D in its rounded box, the logo in every header; without it the bare D.
 * - [Auto] (default) is [Primary] on a light background and [Reversed] on a dark one.
 * - [Primary] / [Reversed] / [Ink] are the kit's three colourways: boxed, a teal box with a paper
 *   D / a cream box with a teal D / one colour with the D cut out of the box.
 *
 * Colours are fixed brand colours, never `MaterialTheme.colorScheme.primary`: the kit forbids
 * recolouring the logo, so the accent picker must not reach it. [Ink] alone follows
 * `LocalContentColor`.
 */
enum class BrandMarkVariant { Auto, Primary, Reversed, Ink }

/** [BrandMarkVariant.Auto] → Reversed on a dark background, else Primary; others pass through. */
internal fun resolveVariant(variant: BrandMarkVariant, darkBackground: Boolean): BrandMarkVariant =
    when (variant) {
        BrandMarkVariant.Auto -> if (darkBackground) BrandMarkVariant.Reversed else BrandMarkVariant.Primary
        else -> variant
    }

/** Whether a D drawn [markHeight] tall uses the purpose-made small mark (under 24 dp). */
internal fun usesSmallMark(markHeight: Dp): Boolean = markHeight < BrandMarkPaths.SMALL_MARK_BELOW.dp

/**
 * Draws the mark. A bare mark crops to the mark, so [height] is its height and the width follows
 * its aspect; a [boxed] mark is a [height] square. Without [contentDescription] the mark carries no
 * semantics (the wordmark or control beside it names it); with one it is an image named by it.
 */
@Composable
fun BrandMark(
    modifier: Modifier = Modifier,
    height: Dp = 28.dp,
    variant: BrandMarkVariant = BrandMarkVariant.Auto,
    boxed: Boolean = false,
    contentDescription: String? = null,
) {
    val resolved = resolveVariant(variant, MaterialTheme.colorScheme.background.luminance() < 0.5f)
    val content = LocalContentColor.current
    val teal = Color(BrandMarkPaths.TEAL)
    val paper = Color(BrandMarkPaths.PAPER)
    val mint = Color(BrandMarkPaths.MINT)
    val cream = Color(BrandMarkPaths.CREAM)
    val small = usesSmallMark(if (boxed) height * (BrandMarkPaths.BOX_MARK_HEIGHT / 100f) else height)
    val bodyData = if (small) BrandMarkPaths.BODY_SMALL else BrandMarkPaths.BODY
    val body = remember(bodyData) { brandPath(bodyData).apply { fillType = PathFillType.EvenOdd } }
    val highlight = remember { brandPath(BrandMarkPaths.HIGHLIGHT) }
    val width = if (boxed) height else height * (BrandMarkPaths.WIDTH / BrandMarkPaths.HEIGHT)
    val named = if (contentDescription == null) Modifier else Modifier.semantics {
        this.contentDescription = contentDescription
        role = Role.Image
    }
    Canvas(modifier.then(named).size(width, height)) {
        if (boxed) {
            // Drawn in the mark's own frame (centred on 50,50): the box is the 0..100 square mapped
            // back through the D's scale, so ink can cut the D out of it in one even-odd path.
            val scale = BrandMarkPaths.BOX_MARK_HEIGHT / BrandMarkPaths.HEIGHT
            val edge = 50f - 50f / scale
            val side = 100f / scale
            val corner = CornerRadius(BrandMarkPaths.BOX_RADIUS / scale)
            withTransform({
                scale(size.height / 100f, size.height / 100f, pivot = Offset.Zero)
                translate(50f, 50f)
                scale(scale, scale, pivot = Offset.Zero)
                translate(-50f, -50f)
            }) {
                val (box, d) = when (resolved) {
                    BrandMarkVariant.Reversed -> cream to teal
                    BrandMarkVariant.Ink -> content to null
                    else -> teal to paper
                }
                if (d == null) {
                    val cut = Path().apply {
                        addRoundRect(RoundRect(edge, edge, edge + side, edge + side, corner))
                        addPath(body)
                        fillType = PathFillType.EvenOdd
                    }
                    drawPath(cut, box)
                } else {
                    drawRoundRect(box, Offset(edge, edge), Size(side, side), corner)
                    drawPath(body, d)
                    drawPath(highlight, mint)
                }
            }
            return@Canvas
        }
        val (bodyColor, highlightColor) = when (resolved) {
            BrandMarkVariant.Reversed -> paper to mint
            BrandMarkVariant.Ink -> content to content
            else -> teal to mint
        }
        withTransform({
            scale(size.height / BrandMarkPaths.HEIGHT, size.height / BrandMarkPaths.HEIGHT, pivot = Offset.Zero)
            translate(-BrandMarkPaths.MIN_X, -BrandMarkPaths.MIN_Y)
        }) {
            drawPath(body, bodyColor)
            drawPath(highlight, highlightColor)
        }
    }
}

private fun brandPath(d: String): Path = PathParser().parsePathString(d).toPath()
