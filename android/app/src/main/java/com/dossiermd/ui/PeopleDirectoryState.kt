package com.dossiermd.ui

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Group
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.dossiermd.data.Session
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.DossierScreen
import com.dossiermd.ui.design.ScreenHeader
import com.dossiermd.ui.design.TextButton

/** Rendering uses existing seat facts; never changes a plan or infers restrictions on failed usage. */
internal fun canAddDirectoryPerson(session: Session, empty: Boolean): Boolean {
    if (!canEdit(session)) return false
    if (!empty) return true // Populated directory keeps its existing role-only Add behavior.
    val usage = session.usage ?: return true
    val seats = usage.member_seats ?: return true
    return usage.members_used < seats
}

@Composable
internal fun PeopleDirectoryState(
    loading: Boolean,
    failed: Boolean,
    canAdd: Boolean,
    canEdit: Boolean,
    onRetry: () -> Unit,
    onAddPerson: () -> Unit,
    onOpenTree: () -> Unit,
) {
    DossierScreen(
        scrollable = false,
        header = { ScreenHeader("Your household", eyebrow = "People",
            trailing = { TextButton(onClick = onOpenTree) { Text("Family tree") } }) },
    ) {
        BoxWithConstraints(Modifier.fillMaxSize()) {
            val viewportHeight = maxHeight
            Column(
                Modifier.fillMaxSize().verticalScroll(rememberScrollState()).heightIn(min = viewportHeight),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.Center,
            ) {
                Column(Modifier.widthIn(max = 440.dp).fillMaxWidth().padding(16.dp),
                    horizontalAlignment = Alignment.CenterHorizontally,
                    verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    when {
                        loading -> {
                            CircularProgressIndicator()
                            Text("Loading people…", style = MaterialTheme.typography.bodyMedium)
                        }
                        failed -> {
                            EmptyState(Icons.Outlined.Group, "Could not load people")
                            Text("Your family list is unavailable. Try again to load it.", textAlign = TextAlign.Center)
                            Button(onClick = onRetry, modifier = Modifier.fillMaxWidth()) { Text("Try again") }
                        }
                        else -> {
                            // True-empty (first run, nobody added yet) reads warmer than a failed
                            // read — "No people yet" is also EmptyState's generic failure headline
                            // elsewhere, and this is not a failure (frame states/03).
                            EmptyState(Icons.Outlined.Group, "Just you so far")
                            Text(
                                if (canAdd) "Add anyone whose health you keep track of — a parent, a child, yourself. Each person has their own record, and you choose what is shared between them."
                                else if (!canEdit) "No people are available in this family. A family owner or editor can add a person."
                                else "No people are available in this family. Your current person limit does not allow adding another person.",
                                style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                textAlign = TextAlign.Center,
                            )
                            if (canAdd) Button(onClick = onAddPerson, modifier = Modifier.fillMaxWidth()) { Text("Add a person") }
                        }
                    }
                }
            }
        }
    }
}
