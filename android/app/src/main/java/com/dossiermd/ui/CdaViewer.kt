package com.dossiermd.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Card
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.ui.design.Dialog
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.SectionLoading
import com.dossiermd.ui.design.WriteError
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.StringReader
import java.nio.ByteBuffer
import java.nio.charset.CharacterCodingException
import java.nio.charset.CodingErrorAction
import javax.xml.parsers.DocumentBuilderFactory
import org.w3c.dom.Element
import org.xml.sax.InputSource

/** Whether a document is an HL7 CDA / NHS CDA (.cdax) we render inline as narrative
 *  (rather than a system download). Mirrors the web `viewerKind` CDA branch. */
fun DocumentOut.isCda(): Boolean {
    val ct = content_type.lowercase()
    return ct == "application/x-cdax" || filename.lowercase().endsWith(".cdax")
}

/** Extract the human-readable narrative from a CDA document — title + each section's
 *  title + narrative text. Returns null if it isn't UTF-8 text ([decodeCdaText]), isn't a CDA
 *  ClinicalDocument, won't parse, or declares a DOCTYPE/ENTITY ([hasXmlDeclarations]). Twin of
 *  the web `cdaToHtml` in `web/src/lib/documents.ts` and iOS `Screens/CdaViewer.swift`. */
internal fun cdaToText(
    bytes: ByteArray,
    newFactory: () -> DocumentBuilderFactory = DocumentBuilderFactory::newInstance,
): String? {
    // Decoded once and parsed from exactly this text, so the refusal below sees what the parser
    // sees: a character stream ignores the XML declaration's encoding.
    val xml = decodeCdaText(bytes) ?: return null
    if (hasXmlDeclarations(xml)) return null
    return try {
        val dbf = newFactory()
        configureCdaFactory(dbf)
        val doc = dbf.newDocumentBuilder().parse(InputSource(StringReader(xml)))
        val root = doc.documentElement ?: return null
        if ((root.localName ?: root.tagName).lowercase() != "clinicaldocument") return null

        val sb = StringBuilder()
        var n = root.firstChild
        while (n != null) {
            if (n is Element && (n.localName ?: n.tagName).lowercase() == "title") {
                val t = n.textContent?.trim()
                if (!t.isNullOrBlank()) sb.append(t).append("\n\n")
            }
            n = n.nextSibling
        }
        val sections = doc.getElementsByTagNameNS("*", "section")
        for (i in 0 until sections.length) {
            val sec = sections.item(i) as? Element ?: continue
            var title = ""
            var body = ""
            var c = sec.firstChild
            while (c != null) {
                if (c is Element) {
                    when ((c.localName ?: c.tagName).lowercase()) {
                        "title" -> title = c.textContent?.trim().orEmpty()
                        "text" -> body = c.textContent?.replace(Regex("\\s+"), " ")?.trim().orEmpty()
                    }
                }
                c = c.nextSibling
            }
            if (title.isNotBlank()) sb.append(title).append("\n")
            if (body.isNotBlank()) sb.append(body).append("\n")
            if (title.isNotBlank() || body.isNotBlank()) sb.append("\n")
        }
        sb.toString().trim().ifBlank { null }
    } catch (_: Exception) {
        null
    }
}

/** A CDA never needs a DTD, and without one no entity can be declared — so refusing any
 *  `<!DOCTYPE`/`<!ENTITY` before parsing is the XXE guard on every parser. Android's built-in
 *  DocumentBuilderFactory supports only the namespace/validation features and throws for the
 *  rest, so parser features can't be that guard. TWIN: web `hasXmlDeclarations`
 *  (`lib/documents.ts`) ↔ iOS `hasXmlDeclarations` (`Screens/CdaViewer.swift`). */
internal fun hasXmlDeclarations(xml: String): Boolean =
    xml.contains("<!DOCTYPE", ignoreCase = true) || xml.contains("<!ENTITY", ignoreCase = true)

/** The one text a CDA preview scans and parses: strict UTF-8 with one leading BOM dropped, or
 *  null — not UTF-8 (an ISO-8859-1 "5 µg" must not render with replacement characters), or
 *  decoded to any U+0000, which is how a BOM-less UTF-16/UTF-32 file reads, its declarations
 *  hidden between NULs from [hasXmlDeclarations]. Null is the "cannot be previewed, download it"
 *  fallback. TWIN: web `decodeCdaText` (`lib/documents.ts`) ↔ iOS `decodeCdaText`
 *  (`Screens/CdaViewer.swift`). */
internal fun decodeCdaText(bytes: ByteArray): String? {
    val text = try {
        Charsets.UTF_8.newDecoder()
            .onMalformedInput(CodingErrorAction.REPORT)
            .onUnmappableCharacter(CodingErrorAction.REPORT)
            .decode(ByteBuffer.wrap(bytes)).toString()
    } catch (_: CharacterCodingException) {
        return null
    }
    return text.removePrefix("\uFEFF").takeUnless { '\u0000' in it }
}

/** Extra depth where the parser supports it (the JVM's); the mandatory guard is [hasXmlDeclarations]. */
private fun configureCdaFactory(factory: DocumentBuilderFactory) {
    for ((feature, value) in listOf(
        "http://apache.org/xml/features/disallow-doctype-decl" to true,
        "http://xml.org/sax/features/external-general-entities" to false,
        "http://xml.org/sax/features/external-parameter-entities" to false,
    )) runCatching { factory.setFeature(feature, value) }
    factory.isExpandEntityReferences = false
    factory.isNamespaceAware = true
}

private sealed class CdaState {
    data object Loading : CdaState()
    data object Unsupported : CdaState()
    data object Failed : CdaState()
    data class Ready(val text: String) : CdaState()
}

/**
 * Inline CDA narrative viewer — the Android mirror of the web CDA preview. Downloads the
 * decrypted bytes, parses the narrative off the main thread, and shows it scrollable. If
 * it can't be parsed as CDA it calls [onUnsupported] so the caller falls back to the
 * system download/intent path.
 */
@Composable
fun CdaViewer(
    repo: DossierMDRepository,
    familyId: String,
    doc: DocumentOut,
    onDismiss: () -> Unit,
    onUnsupported: () -> Unit,
    fallbackError: String? = null,
    onReadFailure: (Throwable) -> Unit = {},
) = androidx.compose.runtime.key(repo, familyId, doc.id) {
    var state by remember { mutableStateOf<CdaState>(CdaState.Loading) }

    var retry by remember { mutableStateOf(0) }
    LaunchedEffect(doc.id, retry) {
        state = CdaState.Loading
        try {
            // A whole document: bounded like one ([boundedDocumentRead]). Unbounded, a link
            // trickling bytes held this spinner for as long as it lasted.
            val bytes = boundedDocumentRead {
                documentsOwnedRequest(onReadFailure) { documentBytes(repo, familyId, doc) }
            }.getOrThrow()
            val text = if (classifyStoredFile(doc.filename, doc.content_type, bytes.copyOfRange(0, minOf(bytes.size, FILE_SIGNATURE_BYTES))).previewKind == "cda") withContext(Dispatchers.Default) { cdaToText(bytes) } else null
            if (text == null) { state = CdaState.Unsupported }
            else state = CdaState.Ready(text)
        } catch (cancelled: kotlinx.coroutines.CancellationException) { throw cancelled }
        catch (_: Exception) { state = CdaState.Failed }
    }

    Dialog(onDismissRequest = onDismiss) {
        Card(Modifier.fillMaxWidth()) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(doc.displayName, style = MaterialTheme.typography.titleMedium)
                fallbackError?.let { WriteError(it) }
                when (val s = state) {
                    CdaState.Failed -> { Text("Couldn't load this document."); TextButton(onClick = { retry++ }) { Text("Retry") } }
                    CdaState.Unsupported -> { Text(UNSUPPORTED_PREVIEW_COPY); TextButton(onClick = onUnsupported, enabled = isFileServable(doc.scan_status)) { Text("Save or share original") } }
                    is CdaState.Loading -> SectionLoading()
                    is CdaState.Ready -> Text(
                        s.text,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(max = 480.dp)
                            .verticalScroll(rememberScrollState()),
                    )
                }
                TextButton(onClick = onDismiss, modifier = Modifier.align(androidx.compose.ui.Alignment.End)) {
                    Text("Close")
                }
            }
        }
    }
}
