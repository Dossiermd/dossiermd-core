package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.ClipboardManager
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.error
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import com.dossiermd.ui.theme.HankenGrotesk
import com.dossiermd.ui.theme.ThemeMode
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

// Twins: web DecimalInput.test.tsx ↔ iOS DecimalFieldTests.swift.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class DecimalFieldTest {
    @get:Rule val compose = createComposeRule()

    @Test fun fieldAssociatesHintAndErrorWithItsEditableNode() {
        val error = mutableStateOf<String?>(null)
        compose.renderScreen {
            DecimalField(value = "6,2", label = "Amount", error = error.value, onChange = { _, _ -> })
        }
        val input = compose.onNode(hasSetTextAction())
        input.assertContentDescriptionEquals("Amount")
        input.assert(SemanticsMatcher.expectValue(SemanticsProperties.EditableText, AnnotatedString("6,2")))
        input.assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, DECIMAL_HINT))
        compose.onNodeWithText(DECIMAL_HINT, useUnmergedTree = true).assertDoesNotExist()
        compose.runOnIdle { error.value = DECIMAL_HINT }
        input.assert(SemanticsMatcher.expectValue(SemanticsProperties.Error, DECIMAL_HINT))
        input.assert(SemanticsMatcher("No duplicate hint state") { !it.config.contains(SemanticsProperties.StateDescription) })
    }

    @Test fun hintIsDrawnOnlyUnderAnEntryThatCannotBeRead() {
        val text = mutableStateOf("")
        compose.renderScreen {
            DecimalField(text.value, "Amount", { _, _ -> }, modifier = Modifier.testTag("field"))
        }
        fun height(raw: String): Float {
            compose.runOnIdle { text.value = raw }
            compose.onNode(hasSetTextAction()).assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, DECIMAL_HINT))
            return compose.onNodeWithTag("field").getUnclippedBoundsInRoot().let { (it.bottom - it.top).value }
        }
        val calm = height("")
        assertEquals(calm, height("6,"), 0.5f)
        org.junit.Assert.assertTrue(height("1,200.5") > calm + 10f)
        assertEquals(calm, height("1200.5"), 0.5f)
    }

    @Test fun forwardsTheKeyboardNextActionWithoutRewritingText() {
        var next = 0
        compose.renderScreen {
            DecimalField("6,", "Amount", { _, _ -> },
                imeAction = androidx.compose.ui.text.input.ImeAction.Next,
                keyboardActions = androidx.compose.foundation.text.KeyboardActions(onNext = { next++ }))
        }
        compose.onNode(hasSetTextAction()).performImeAction()
        compose.onNode(hasSetTextAction()).assertTextContains("6,")
        compose.runOnIdle { assertEquals(1, next) }
    }

    @Test fun groupedFieldsKeepTheSpokenHintAndTheirOwnError() {
        val error = mutableStateOf<String?>(null)
        compose.renderScreen {
            DecimalField("6,", "kg", { _, _ -> }, compact = true, showHint = false, error = error.value)
        }
        val field = compose.onNode(hasSetTextAction())
        field.assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, DECIMAL_HINT))
        compose.runOnIdle { error.value = "Enter a number." }
        field.assert(SemanticsMatcher.expectValue(SemanticsProperties.Error, "Enter a number."))
        field.assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, DECIMAL_HINT))
    }

    @Test fun heroKeepsCallerOwnedSharedErrorSemantics() {
        compose.renderScreen {
            DecimalField("6,", "Value", { _, _ -> }, hero = true, showHint = false,
                fieldModifier = Modifier.semantics { error(DECIMAL_HINT) })
        }
        val field = compose.onNode(hasSetTextAction())
        field.assert(SemanticsMatcher.expectValue(SemanticsProperties.Error, DECIMAL_HINT))
        field.assert(SemanticsMatcher.keyNotDefined(SemanticsProperties.StateDescription))
    }

    @Test fun compactSelectsAllAndKeepsIncompleteRawTextThroughNext() {
        val raw = mutableStateOf("6,")
        var next = 0
        compose.renderScreen {
            DecimalField(raw.value, "kg", { text, _ -> raw.value = text }, compact = true, selectAllOnFocus = true,
                imeAction = androidx.compose.ui.text.input.ImeAction.Next,
                keyboardActions = androidx.compose.foundation.text.KeyboardActions(onNext = { next++ }))
        }
        val field = compose.onNode(hasSetTextAction())
        field.performClick()
        field.assert(SemanticsMatcher.expectValue(SemanticsProperties.TextSelectionRange, androidx.compose.ui.text.TextRange(0, 2)))
        field.performImeAction()
        field.assertTextContains("6,")
        compose.runOnIdle { assertEquals(1, next) }
        field.performTextReplacement("6,2")
        field.assertTextContains("6,2")
        // Selection can still be moved within the same focus session; editing must not reselect all.
        field.performSemanticsAction(SemanticsActions.SetSelection) { it(1, 1, false) }
        field.assert(SemanticsMatcher.expectValue(SemanticsProperties.TextSelectionRange, androidx.compose.ui.text.TextRange(1, 1)))
    }

    @Test fun clipboardPastePreservesDecimalAndInvalidText() {
        val text = mutableStateOf("")
        var raw: String? = null
        var parsed: Double? = null
        lateinit var clipboard: ClipboardManager
        compose.renderScreen {
            clipboard = LocalClipboardManager.current
            DecimalField(value = text.value, label = "Value", onChange = { next, value ->
                text.value = next
                raw = next
                parsed = value
            })
        }
        val input = compose.onNode(hasSetTextAction())
        for ((pasted, expected) in listOf("6,2" to 6.2, "5," to 5.0, "6,,2" to null)) {
            input.performTextClearance()
            compose.runOnIdle { clipboard.setText(AnnotatedString(pasted)) }
            input.performClick().performSemanticsAction(SemanticsActions.PasteText) { it() }
            input.assert(SemanticsMatcher.expectValue(SemanticsProperties.EditableText, AnnotatedString(pasted)))
            compose.runOnIdle {
                assertEquals(pasted, text.value)
                assertEquals(pasted, raw)
                assertEquals(expected, parsed)
            }
        }
        compose.onNode(hasSetTextAction()).assert(SemanticsMatcher.expectValue(SemanticsProperties.StateDescription, DECIMAL_HINT))
    }

    @Test fun disabledFieldKeepsItsTextAndDoesNotAcceptEdits() {
        var callbacks = 0
        compose.renderScreen {
            DecimalField(value = "6,2", label = "Value", enabled = false, onChange = { _, _ -> callbacks++ })
        }
        compose.onNodeWithText("6,2").assert(hasSetTextAction().not())
        compose.runOnIdle { assertEquals(0, callbacks) }
    }

    @Test fun callerPlaceholderIsShownOnlyForAnEmptyDraft() {
        val text = mutableStateOf("")
        compose.renderScreen {
            DecimalField(value = text.value, label = "Value", placeholder = "Tap to enter",
                onChange = { raw, _ -> text.value = raw })
        }
        compose.onNode(hasSetTextAction()).assertTextContains("Tap to enter")
        compose.onNode(hasSetTextAction()).performTextInput("-0,5")
        compose.onNodeWithText("Tap to enter").assertDoesNotExist()
        compose.onNode(hasSetTextAction()).assertTextContains("-0,5")
        compose.onNode(hasSetTextAction()).performTextClearance()
        compose.onNode(hasSetTextAction()).assertTextContains("Tap to enter")
    }

    @Test fun heroKeepsTheRedesignValueTypographyWithoutAFieldHint() = heroTypography(false)

    @Test fun darkLargeHeroKeepsTheRedesignValueTypography() = heroTypography(true)

    private fun heroTypography(large: Boolean) {
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            DecimalField(value = "138", label = "Systolic", hero = true, showHint = false, onChange = { _, _ -> })
        }
        compose.onNodeWithText("Systolic").assertExists()
        compose.onNodeWithText(DECIMAL_HINT).assertDoesNotExist()
        val layouts = mutableListOf<TextLayoutResult>()
        compose.onNode(hasSetTextAction()).performSemanticsAction(SemanticsActions.GetTextLayoutResult) { it(layouts) }
        val style = layouts.single().layoutInput.style
        assertEquals(if (large) 36f else 50f, style.fontSize.value, 0f)
        assertEquals(FontWeight.SemiBold, style.fontWeight)
        assertEquals(HankenGrotesk, style.fontFamily)
        assertEquals(TextAlign.Center, style.textAlign)
    }

    @Test fun heroPreservesRawPastesAndUsesTheStrictDecimalParser() {
        val text = mutableStateOf("")
        var parsed: Double? = null
        lateinit var clipboard: ClipboardManager
        compose.renderScreen {
            clipboard = LocalClipboardManager.current
            DecimalField(value = text.value, label = "Value", hero = true, showHint = false, placeholder = "Tap to enter",
                onChange = { raw, value -> text.value = raw; parsed = value })
        }
        val input = compose.onNode(hasSetTextAction())
        input.assertTextContains("Tap to enter")
        for ((pasted, expected) in listOf("6,2" to 6.2, "5," to 5.0, "1e3" to null, "1.234,5" to null, "-0,5" to -0.5)) {
            input.performTextClearance()
            compose.runOnIdle { clipboard.setText(AnnotatedString(pasted)) }
            input.performClick().performSemanticsAction(SemanticsActions.PasteText) { it() }
            input.assert(SemanticsMatcher.expectValue(SemanticsProperties.EditableText, AnnotatedString(pasted)))
            compose.onNodeWithText("Tap to enter").assertDoesNotExist()
            compose.runOnIdle {
                assertEquals(pasted, text.value)
                assertEquals(expected, parsed)
            }
        }
        input.performTextClearance()
        input.assertTextContains("Tap to enter")
        compose.onNodeWithText(DECIMAL_HINT).assertDoesNotExist()
    }
}
