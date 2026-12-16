package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode

/**
 * The click a control would run, kept to run AFTER the control has left the screen - the "retired
 * callback" tests ask whether a handler captured from a removed screen is inert.
 *
 * A clickable's semantics action is `performClick()`, which first plays the click sound by reading
 * a CompositionLocal through its modifier node; once that node is detached the read throws
 * ("Cannot read CompositionLocal because the Modifier node is not currently attached") BEFORE the
 * app's handler is reached, so a late call through the semantics action tests nothing. This takes
 * the node's own `onClick` out of the action instead, so the app's handler is what runs late.
 * A control that is not a clickable node has no sound step and its action is returned as is.
 */
internal fun SemanticsNode.retainedOnClick(): () -> Unit {
    val action = config[SemanticsActions.OnClick].action!!
    val node = action.javaClass.declaredFields.asSequence()
        .onEach { it.isAccessible = true }
        .map { it.get(action) }
        .firstOrNull { it != null && it.javaClass.isAbstractClickableNode() }
        ?: return { action() }
    val onClick = generateSequence<Class<*>>(node.javaClass) { it.superclass }
        .first { it.name == ABSTRACT_CLICKABLE_NODE }
        .getDeclaredField("onClick").apply { isAccessible = true }
    @Suppress("UNCHECKED_CAST")
    return onClick.get(node) as () -> Unit
}

private const val ABSTRACT_CLICKABLE_NODE = "androidx.compose.foundation.AbstractClickableNode"

private fun Class<*>.isAbstractClickableNode() =
    generateSequence<Class<*>>(this) { it.superclass }.any { it.name == ABSTRACT_CLICKABLE_NODE }
