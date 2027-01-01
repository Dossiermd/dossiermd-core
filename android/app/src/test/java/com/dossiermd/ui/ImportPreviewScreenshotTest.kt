package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.requiredHeight
import androidx.compose.foundation.layout.width
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.graphics.toPixelMap
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.height
import androidx.compose.ui.unit.sp
import androidx.compose.ui.unit.width
import com.dossiermd.data.ImportIssue
import com.dossiermd.data.ImportLimits
import com.dossiermd.data.ImportPreviewOut
import com.dossiermd.data.ImportSeriesSummary
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.Space
import com.dossiermd.ui.theme.ThemeMode
import com.dossiermd.ui.theme.Tone
import com.google.gson.Gson
import com.google.gson.JsonParser
import kotlin.math.roundToInt
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Actual dialog windows; twins: ImportPreviewCard.test.tsx and the Apple owner walkthrough. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ImportPreviewScreenshotTest {
    @get:Rule val compose = createComposeRule()
    private val pair = ImportSeriesSummary(
        metric_type = "blood_pressure", label = "Blood pressure", unit = "mmHg", count = 1,
        min_value = 128.0, max_value = 128.0, first_at = "2026-10-16T12:00:00Z",
        last_at = "2026-10-16T12:00:00Z", min_value2 = 82.0, max_value2 = 82.0, value2_count = 1,
    )
    private val issue = ImportIssue(8, "Value", "not_number", "abc", "Row 8: 'abc' isn't a number.")
    private val generic = "We couldn't read this file. Check its format and try again."
    private val warningPreviewJSON = """{
  "run_id": "11111111-1111-1111-1111-111111111111",
  "member_id": "22222222-2222-2222-2222-222222222222",
  "format": "csv", "detection": "unknown", "filename": "fixture.csv",
  "rows": 10000, "staged": 10000, "duplicates": 0, "skipped": 0, "truncated": 10000,
  "rejected": [], "normalised_units": {}, "span_start": null, "span_end": null,
  "series": [],
  "warnings": [
    "stopped after 20000 readings (very large export)",
    "Additional input was not counted; split the file to import the rest.",
    "only the first 10000 new readings will be imported (10000 more are ready for a second import)"
  ],
  "errors": [],
  "limits": {"max_import_rows": 10000, "max_parse_rows": 20000, "max_upload_mb": 25},
  "expires_at": "2026-10-17T12:00:00Z"
}"""
    private val people = listOf(MemberDto("member-1", "Maya Rivera"), MemberDto("member-2", "Leo Rivera"))
    private fun preview() = ImportPreviewOut(
        run_id = "run-1", member_id = "member-1", format = "csv", detection = "unknown", filename = "fixture.csv",
        rows = 1, staged = 1, series = listOf(pair), issues = emptyList(),
        limits = ImportLimits(10000, 20000, 25), expires_at = "2026-10-17T12:00:00Z",
    )

    private fun assertDeviceAndDialog(widthDp: Int, heightDp: Int, fontScale: Float) {
        compose.waitForIdle()
        val resources = RuntimeEnvironment.getApplication().resources
        assertEquals(widthDp, resources.configuration.screenWidthDp)
        assertEquals(heightDp, resources.configuration.screenHeightDp)
        assertEquals(fontScale, resources.configuration.fontScale, 0.01f)
        val metrics = resources.displayMetrics
        assertEquals(widthDp, (metrics.widthPixels / metrics.density).roundToInt())
        assertEquals(heightDp, (metrics.heightPixels / metrics.density).roundToInt())
        compose.onAllNodes(isDialog()).assertCountEquals(1)
        val bounds = compose.onNode(isDialog()).getUnclippedBoundsInRoot()
        assertTrue(bounds.width > 0.dp && bounds.width <= widthDp.dp)
        assertTrue(bounds.height > 0.dp && bounds.height <= heightDp.dp)
        assertTrue(bounds.left >= 0.dp && bounds.top >= 0.dp)
        assertTrue(bounds.right <= widthDp.dp && bounds.bottom <= heightDp.dp)
    }

    private fun renderPreview(
        preview: ImportPreviewOut,
        widthDp: Int,
        heightDp: Int,
        fontScale: Float,
        theme: ThemeMode,
        highContrast: Boolean = false,
        onCommit: () -> Unit = {},
    ) {
        compose.renderScreen(theme = theme, widthDp = widthDp, heightDp = heightDp, fontScale = fontScale) {
            DossierMDTheme(mode = theme, highContrast = highContrast) {
                ImportPreviewDialog(preview, false, onCommit, {}, members = people)
            }
        }
        assertDeviceAndDialog(widthDp, heightDp, fontScale)
    }

    private fun assertTextFits(text: String, scroll: Boolean = true): TextLayoutResult {
        // onNodeWithText requires ONE match; never silently inspect a first/hidden copy.
        val node = compose.onNodeWithText(text, useUnmergedTree = true)
        if (scroll) node.performScrollTo()
        node.assertIsDisplayed()
        val semantics = node.fetchSemanticsNode()
        val layouts = mutableListOf<TextLayoutResult>()
        semantics.config[SemanticsActions.GetTextLayoutResult].action!!(layouts)
        val layout = layouts.single()
        val visible = semantics.boundsInRoot
        val origin = semantics.positionInRoot
        val details = "Text must wrap without clipping: $text; size=${layout.size}, " +
            "paragraph=${layout.multiParagraph.width}x${layout.multiParagraph.height}, " +
            "maxLines=${layout.layoutInput.maxLines}, softWrap=${layout.layoutInput.softWrap}, " +
            "visible=$visible, origin=$origin"
        assertEquals(details, text, layout.layoutInput.text.text)
        assertTrue(details, layout.lineCount > 0)
        assertFalse("$details; omitted lines", layout.multiParagraph.didExceedMaxLines)
        assertEquals(
            "$details; omitted characters", text.trimEnd().length,
            layout.getLineEnd(layout.lineCount - 1, visibleEnd = true),
        )
        // Compose 1.12.1's ParagraphLayoutCache recreates the semantics MultiParagraph with
        // the parent's maxWidth, but retains the narrower measured text size. Its
        // hasVisualOverflow therefore flags unused paragraph space even for "New".
        // Check occupied lines, not paragraph width; allow only 1 physical pixel of rounding.
        val tolerance = 1f
        repeat(layout.lineCount) { line ->
            val left = layout.getLineLeft(line)
            val right = layout.getLineRight(line)
            val top = layout.getLineTop(line)
            val bottom = layout.getLineBottom(line)
            val lineDetails = "$details; line=$line, extents=[$left,$top,$right,$bottom]"
            assertFalse("$lineDetails; ellipsis", layout.isLineEllipsized(line))
            assertTrue("$lineDetails; horizontal clip", left >= -tolerance && right <= layout.size.width + tolerance)
            assertTrue("$lineDetails; vertical clip", top >= -tolerance && bottom <= layout.size.height + tolerance)
            assertTrue(
                "$lineDetails; parent clip",
                origin.x + left >= visible.left - tolerance &&
                    origin.x + right <= visible.right + tolerance &&
                    origin.y + top >= visible.top - tolerance &&
                    origin.y + bottom <= visible.bottom + tolerance,
            )
        }
        return layout
    }

    private fun assertBreaksAtWordBoundaries(layout: TextLayoutResult) {
        for (line in 0 until layout.lineCount - 1) {
            val end = layout.getLineEnd(line, visibleEnd = true)
            if (end == layout.getLineStart(line)) continue
            val word = layout.getWordBoundary(end - 1)
            assertTrue(
                "Figure label breaks inside a word: ${layout.layoutInput.text.text}; " +
                    "line=$line, break=$end, word=$word",
                end >= word.end,
            )
        }
    }

    private fun assertFigures() {
        for (label in listOf("New", "Already there", "Unreadable", "In file")) {
            assertBreaksAtWordBoundaries(assertTextFits(label))
        }
    }

    private fun assertFooter(p: ImportPreviewOut) {
        val footer = compose.onNodeWithText(importCommitLabel(p))
        footer.assertIsDisplayed().assertIsEnabled()
        assertTextFits(importCommitLabel(p), scroll = false)
        val dialog = compose.onNode(isDialog()).getUnclippedBoundsInRoot()
        val bounds = footer.getUnclippedBoundsInRoot()
        assertTrue(bounds.left >= dialog.left && bounds.right <= dialog.right)
        assertTrue(bounds.top >= dialog.top && bounds.bottom <= dialog.bottom)
    }

    /** The status vocabulary the preview used to show beside a series' range. */
    private val statusChips = listOf("High", "Low", "Within reference range")

    private fun assertNoStatusChip() {
        for (chip in statusChips) compose.onNodeWithText(chip).assertDoesNotExist()
    }

    private fun renderTextFixture(content: @Composable () -> Unit) {
        compose.renderScreen(widthDp = 320, heightDp = PHONE_HEIGHT_DP, fontScale = 2f) {
            DossierMDTheme(mode = ThemeMode.LIGHT) {
                Box(Modifier.width(120.dp)) { content() }
            }
        }
    }

    @Test fun textFitAcceptsShortTrackedText() {
        renderTextFixture { Text("New", letterSpacing = 2.sp) }
        assertTextFits("New", scroll = false)
    }

    @Test fun figureLabelAcceptsWrappingBetweenWords() {
        renderTextFixture { MutedText("Already there") }
        val layout = assertTextFits("Already there", scroll = false)
        assertTrue("Control must wrap between its words", layout.lineCount > 1)
        assertBreaksAtWordBoundaries(layout)
    }

    @Test fun figureLabelRejectsMidWordWrappingEvenWhenTextFits() {
        renderTextFixture { Box(Modifier.width(60.dp)) { MutedText("Unreadable") } }
        val layout = assertTextFits("Unreadable", scroll = false)
        assertTrue("Control must split the single word", layout.lineCount > 1)
        assertThrows(AssertionError::class.java) { assertBreaksAtWordBoundaries(layout) }
    }

    @Test fun textFitAcceptsSingleLineStatus() {
        renderTextFixture { StatusTag("High", Tone.OCHRE) }
        assertTextFits("HIGH", scroll = false)
    }

    @Test fun textFitAcceptsWrappedStatus() {
        renderTextFixture {
            StatusTag("Within reference range", Tone.SAGE, maxLines = Int.MAX_VALUE)
        }
        assertTrue(assertTextFits("WITHIN REFERENCE RANGE", scroll = false).lineCount > 1)
    }

    @Test fun wrappedStatusDoesNotMaskLettersAtCapsuleCorners() {
        var foreground = Color.Unspecified
        renderTextFixture {
            foreground = MaterialTheme.colorScheme.onSurface
            Column {
                StatusTag("Within reference range", Tone.SAGE, maxLines = Int.MAX_VALUE)
                // Same glyphs and inner width, without a capsule mask. Compare solid glyph ink,
                // not antialiasing against the different backgrounds or a hand-authored golden.
                Text(
                    "WITHIN REFERENCE RANGE",
                    Modifier.width(120.dp - Space.pillPaddingH * 2).testTag("unmasked-status-text"),
                    style = MaterialTheme.typography.bodySmall.copy(
                        letterSpacing = MaterialTheme.typography.labelSmall.letterSpacing,
                    ),
                    fontWeight = FontWeight.SemiBold,
                    color = foreground,
                )
            }
        }
        fun ink(node: SemanticsNodeInteraction): Int {
            val pixels = node.captureToImage().toPixelMap()
            return (0 until pixels.height).sumOf { y ->
                (0 until pixels.width).count { x -> pixels[x, y].toArgb() == foreground.toArgb() }
            }
        }
        val expected = ink(compose.onNodeWithTag("unmasked-status-text"))
        assertTrue("Reference must contain visible glyphs", expected > 0)
        assertEquals(expected, ink(compose.onNodeWithText("Within reference range")))
    }

    @Test fun textFitRejectsEllipsizedStatus() {
        renderTextFixture { StatusTag("Within reference range", Tone.SAGE) }
        assertThrows(AssertionError::class.java) {
            assertTextFits("WITHIN REFERENCE RANGE", scroll = false)
        }
    }

    @Test fun textFitRejectsUnwrappedClippedWords() {
        renderTextFixture { Text("Import 10,000 readings", softWrap = false) }
        assertThrows(AssertionError::class.java) {
            assertTextFits("Import 10,000 readings", scroll = false)
        }
    }

    @Test fun textFitRejectsOmittedLinesWithoutEllipsis() {
        renderTextFixture { Text("Within reference range", maxLines = 1, overflow = TextOverflow.Clip) }
        assertThrows(AssertionError::class.java) {
            assertTextFits("Within reference range", scroll = false)
        }
    }

    @Test fun textFitRejectsClippedHeight() {
        renderTextFixture { Text("File problem", Modifier.height(5.dp)) }
        assertThrows(AssertionError::class.java) { assertTextFits("File problem", scroll = false) }
    }

    @Test fun textFitRejectsClippingByParent() {
        renderTextFixture {
            Box(Modifier.height(8.dp).clipToBounds()) {
                Text("File problem", Modifier.requiredHeight(80.dp))
            }
        }
        assertThrows(AssertionError::class.java) { assertTextFits("File problem", scroll = false) }
    }

    // (import preview): a reference-range verdict needs a delivered,
    // server-resolved policy, and the import preview carries none, so it shows NO High/Low/Within chip -
    // whatever the reading. The gap is accepted; do not restore a locally derived chip.
    // Twins: web ImportPreviewCard.test.tsx; iOS ImportDataScreen device walkthrough.
    private fun assertPairedReadingShowsNoStatus(sys: Double, dia: Double, theme: ThemeMode) {
        val p = preview().copy(series = listOf(pair.copy(
            min_value = sys, max_value = sys, min_value2 = dia, max_value2 = dia,
        )))
        renderPreview(p, 412, PHONE_HEIGHT_DP, 1f, theme)
        assertTextFits("${sys.toInt()}/${dia.toInt()} mmHg")
        assertNoStatusChip()
        assertFooter(p)
    }

    @Test fun aHighReadingShowsNoStatusChipInLight() = assertPairedReadingShowsNoStatus(118.0, 95.0, ThemeMode.LIGHT)
    @Test fun aHighReadingShowsNoStatusChipInDark() = assertPairedReadingShowsNoStatus(118.0, 95.0, ThemeMode.DARK)
    @Test fun aLowReadingShowsNoStatusChipInLight() = assertPairedReadingShowsNoStatus(85.0, 55.0, ThemeMode.LIGHT)
    @Test fun aLowReadingShowsNoStatusChipInDark() = assertPairedReadingShowsNoStatus(85.0, 55.0, ThemeMode.DARK)
    @Test fun aNormalReadingShowsNoStatusChipInLight() = assertPairedReadingShowsNoStatus(118.0, 75.0, ThemeMode.LIGHT)
    @Test fun aNormalReadingShowsNoStatusChipInDark() = assertPairedReadingShowsNoStatus(118.0, 75.0, ThemeMode.DARK)

    @Test fun aNormalReadingAtLargeTextStillShowsNoStatusChip() {
        val p = preview().copy(series = listOf(pair.copy(
            min_value = 118.0, max_value = 118.0, min_value2 = 75.0, max_value2 = 75.0,
        )))
        renderPreview(p, 320, PHONE_HEIGHT_DP, 2f, ThemeMode.LIGHT, highContrast = true)
        assertNoStatusChip()
        assertFooter(p)
    }

    @Test fun pairedBpPhoneLight() {
        val p = preview()
        var commits = 0
        renderPreview(p, 412, PHONE_HEIGHT_DP, 1f, ThemeMode.LIGHT, onCommit = { commits++ })
        assertFigures()
        assertTextFits("128/82 mmHg")
        // No delivered policy, no verdict: a 128/82 reading carries no High/Low/Within chip.
        assertNoStatusChip()
        assertFooter(p)
        assertDeviceAndDialog(412, 900, 1f)
        compose.captureDialog("import-preview-paired-bp-phone-light")
        compose.onNodeWithText(importCommitLabel(p)).performClick()
        assertEquals(1, commits)
    }

    @Test fun issuesPhoneDark() {
        val p = preview().copy(skipped = 812, issues = listOf(issue), errors = listOf("ValueError PHI_SENTINEL /srv/patient.csv"))
        renderPreview(p, 412, PHONE_HEIGHT_DP, 1f, ThemeMode.DARK)
        assertFigures()
        compose.onNodeWithText(importErrorsLabel(p)).performScrollTo().performClick()
        for (text in listOf("Value", issue.message, importIssueAction(issue.code), "Showing the first 1.")) assertTextFits(text)
        compose.onNodeWithText("PHI_SENTINEL", substring = true).assertDoesNotExist()
        compose.onNodeWithText("ValueError", substring = true).assertDoesNotExist()
        compose.onNodeWithText("/srv/", substring = true).assertDoesNotExist()
        assertFooter(p)
        assertDeviceAndDialog(412, 900, 1f)
        compose.captureDialog("import-preview-issues-phone-dark")
    }

    @Test fun rangesPhoneLargeHighContrast() {
        // Independent extrema of 128/90 and 140/82, with one primary-only reading.
        val p = preview().copy(rows = 3, staged = 3, series = listOf(pair.copy(
            count = 3, max_value = 140.0, max_value2 = 90.0, value2_count = 2,
        )))
        var commits = 0
        renderPreview(p, 320, PHONE_HEIGHT_DP, 2f, ThemeMode.LIGHT, highContrast = true, onCommit = { commits++ })
        assertFigures()
        val texts = listOf("Systolic 128–140 mmHg", "Diastolic 82–90 mmHg", "2 of 3 readings have both values")
        for (text in texts) assertTextFits(text)
        // All three must fit together in the scrolled viewport at capture time.
        for (text in texts) compose.onNodeWithText(text).assertIsDisplayed()
        assertNoStatusChip()
        assertFooter(p)
        assertDeviceAndDialog(320, 900, 2f)
        compose.captureDialog("import-preview-ranges-phone-large-high-contrast")
        compose.onNodeWithText(importCommitLabel(p)).performClick()
        assertEquals(1, commits)
    }

    @Test fun narrowLargeTextFiguresUseOneValueAndLabelRowEach() {
        val p = preview().copy(rows = 3, staged = 1, duplicates = 2, skipped = 4)
        renderPreview(p, 300, PHONE_HEIGHT_DP, 2f, ThemeMode.LIGHT, highContrast = true)
        assertFigures()
        for ((label, value) in importFigureRow(p)) {
            compose.onNodeWithText(label).performScrollTo()
            val labelBounds = compose.onNodeWithText(label).getUnclippedBoundsInRoot()
            val valueBounds = compose.onNodeWithText(value).assertIsDisplayed().getUnclippedBoundsInRoot()
            assertTrue("Value must be beside $label", valueBounds.right <= labelBounds.left)
            assertEquals(
                "Value must share $label's row",
                (labelBounds.top.value + labelBounds.bottom.value) / 2,
                (valueBounds.top.value + valueBounds.bottom.value) / 2,
                1f,
            )
        }
        assertFooter(p)
    }

    @Test fun widerLargeTextFiguresKeepMultipleColumnsWhenWordsFit() {
        renderPreview(preview(), 840, 1200, 2f, ThemeMode.DARK)
        assertFigures()
        compose.onNodeWithText("New").performScrollTo()
        val newBounds = compose.onNodeWithText("New").getUnclippedBoundsInRoot()
        val alreadyBounds = compose.onNodeWithText("Already there").getUnclippedBoundsInRoot()
        assertEquals(newBounds.top.value, alreadyBounds.top.value, 1f)
        assertTrue(newBounds.right <= alreadyBounds.left)
    }

    @Test fun singleColumnLeavesRoomForLargeValuesByWrappingLabelsBetweenWords() {
        val p = preview().copy(rows = 20000, staged = 9999, duplicates = 10001, skipped = 5)
        renderPreview(p, 320, PHONE_HEIGHT_DP, 2f, ThemeMode.LIGHT, highContrast = true)
        assertFigures()
        for ((_, value) in importFigureRow(p)) {
            assertEquals("Figure values must stay intact", 1, assertTextFits(value).lineCount)
        }
        assertFooter(p)
    }

    @Test fun pairedBpTabletDark() {
        val p = preview()
        renderPreview(p, 840, 1200, 1f, ThemeMode.DARK)
        assertFigures()
        assertTextFits("128/82 mmHg")
        assertFooter(p)
        assertDeviceAndDialog(840, 1200, 1f)
        compose.captureDialog("import-preview-paired-bp-tablet-dark")
    }

    private fun warningOnly(state: String, malicious: Boolean = false) {
        val wire = JsonParser.parseString(warningPreviewJSON).asJsonObject
        if (state != "absent") wire.add("issues", JsonParser.parseString(if (state == "null") "null" else "[]"))
        if (malicious) wire.getAsJsonArray("warnings").add("ValueError PHI_SENTINEL /srv/patient.xml")
        val p = Gson().fromJson(wire, ImportPreviewOut::class.java)
        renderPreview(p, 412, PHONE_HEIGHT_DP, 1f, ThemeMode.LIGHT)
        assertFigures()
        for (warning in p.warnings.take(3)) assertTextFits(warning)
        assertEquals("0", importFigureRow(p).first { it.first == "Unreadable" }.second)
        compose.onNodeWithText("Show 0 row problem(s)").assertDoesNotExist()
        if (malicious) {
            assertTextFits("File problem")
            assertTextFits(generic)
            compose.onAllNodesWithText(generic).assertCountEquals(1)
        } else {
            compose.onNodeWithText("File problem").assertDoesNotExist()
            compose.onNodeWithText(generic).assertDoesNotExist()
            compose.onNodeWithText("Replace this with a number and import the file again.").assertDoesNotExist()
            compose.onNodeWithText("Choose the matching export format and try again.").assertDoesNotExist()
        }
        for (forbidden in listOf("PHI_SENTINEL", "ValueError", "/srv/")) {
            compose.onNodeWithText(forbidden, substring = true).assertDoesNotExist()
        }
        assertFooter(p)
    }

    @Test fun warningOnlyAbsentIssues() = warningOnly("absent")
    @Test fun warningOnlyNullIssues() = warningOnly("null")
    @Test fun warningOnlyEmptyIssues() = warningOnly("empty")
    @Test fun maliciousLegacyWarningKeepsSafeNotices() = warningOnly("absent", malicious = true)

    @Test fun legacyErrorsNeverDisplayRawDiagnostics() {
        val p = preview().copy(issues = null, errors = listOf("ValueError PHI_SENTINEL /srv/patient.xml", "<Record PHI_SENTINEL/>"))
        renderPreview(p, 412, PHONE_HEIGHT_DP, 1f, ThemeMode.LIGHT)
        assertTextFits("File problem")
        assertTextFits(generic)
        compose.onAllNodesWithText(generic).assertCountEquals(1)
        for (forbidden in listOf("PHI_SENTINEL", "ValueError", "/srv/", "<Record")) {
            compose.onNodeWithText(forbidden, substring = true).assertDoesNotExist()
        }
    }
}
