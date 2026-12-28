package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.MonitorHeart
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.DossierScreen
import com.dossiermd.ui.design.LocalScreenTrailing
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.ScreenHeader

/** Successful lifetime-empty state, centered when space permits and scrollable at enlarged text. */
@Composable
internal fun MeasurementsEmptyState(editable: Boolean, onAdd: () -> Unit, onDevices: () -> Unit,
    /** The day sheet + importer links, offered for an empty history too. */
    backEntry: (@Composable () -> Unit)? = null) {
    val personChip = LocalScreenTrailing.current
    DossierScreen(scrollable=false, header={
        ScreenHeader("Measurements", eyebrow="Track · Measurements", trailing=personChip)
    }) {
        BoxWithConstraints(Modifier.fillMaxWidth().weight(1f)) {
            val minimumHeight = maxHeight
            Column(Modifier.fillMaxWidth().verticalScroll(rememberScrollState())
                .heightIn(min=minimumHeight).padding(horizontal=16.dp, vertical=24.dp),
                horizontalAlignment=Alignment.CenterHorizontally, verticalArrangement=Arrangement.Center) {
                Box(Modifier.size(52.dp).background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(16.dp)), contentAlignment=Alignment.Center) {
                    Icon(Icons.Outlined.MonitorHeart, contentDescription=null, tint=MaterialTheme.colorScheme.onSurfaceVariant)
                }
                Spacer(Modifier.height(16.dp))
                Text("No readings yet", style=MaterialTheme.typography.headlineSmall, textAlign=TextAlign.Center)
                Spacer(Modifier.height(8.dp))
                Text(if (editable) "Blood pressure, weight, glucose and anything else you measure. Log one by hand, speak it, or connect a device that sends them automatically."
                    else "Blood pressure, weight, glucose and anything else measured. Readings appear here when someone with editing access adds them.",
                    color=MaterialTheme.colorScheme.onSurfaceVariant, textAlign=TextAlign.Center)
                if (editable) {
                    Spacer(Modifier.height(18.dp))
                    Button(onClick=onAdd, modifier=Modifier.fillMaxWidth()) { Text("Log a reading") }
                    Spacer(Modifier.height(8.dp))
                    OutlinedButton(onClick=onDevices, modifier=Modifier.fillMaxWidth()) { Text("Connect a device") }
                    backEntry?.let { Spacer(Modifier.height(8.dp)); it() }
                }
            }
        }
    }
}
