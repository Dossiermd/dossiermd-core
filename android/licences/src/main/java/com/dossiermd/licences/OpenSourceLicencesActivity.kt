package com.dossiermd.licences

import android.app.Activity
import android.os.Bundle
import android.os.Build
import android.view.WindowInsets
import android.widget.ArrayAdapter
import android.widget.LinearLayout
import android.widget.ListView
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONObject
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** Offline reader for the phone's build-generated notices. */
class OpenSourceLicencesActivity : Activity() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var loadJob: Job? = null

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        title = "Third-party licences"
        val id = resources.getIdentifier("aboutlibraries", "raw", packageName)
        showNotices(id, resources.getIdentifier("dossiermd_notice", "raw", packageName))
    }

    /** [noticeId] is the app's copy of the repository NOTICE (licence, Required Notice and the
     *  clinical and data notices); it leads the list. 0 when the resource is missing. */
    internal fun showNotices(resourceId: Int, noticeId: Int = 0) {
        loadJob?.cancel()
        val inset = (24 * resources.displayMetrics.density).toInt()
        val layout = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(inset, inset, inset, inset)
            setOnApplyWindowInsetsListener { view, windowInsets ->
                if (Build.VERSION.SDK_INT >= 30) {
                    val bars = windowInsets.getInsets(WindowInsets.Type.systemBars())
                    view.setPadding(inset + bars.left, inset + bars.top, inset + bars.right, inset + bars.bottom)
                } else {
                    view.setPadding(inset + windowInsets.systemWindowInsetLeft,
                        inset + windowInsets.systemWindowInsetTop, inset + windowInsets.systemWindowInsetRight,
                        inset + windowInsets.systemWindowInsetBottom)
                }
                windowInsets
            }
        }
        layout.addView(TextView(this).apply { text = title; textSize = 20f })
        setContentView(layout)
        layout.requestApplyInsets()
        if (resourceId == 0) {
            layout.addView(TextView(this).apply { text = "Licence notices are unavailable." })
            return
        }
        loadJob = scope.launch {
            val notices = loadLibraryNotices {
                resources.openRawResource(resourceId).bufferedReader().use { it.readText() }
            }.let { libraries ->
                if (noticeId == 0) libraries else listOf(withContext(Dispatchers.IO) {
                    LibraryNotice(DOSSIERMD_NOTICE, "",
                        resources.openRawResource(noticeId).bufferedReader().use { it.readText() })
                }) + libraries
            }
            layout.addView(ListView(this@OpenSourceLicencesActivity).apply {
                adapter = ArrayAdapter(this@OpenSourceLicencesActivity, android.R.layout.simple_list_item_1,
                    notices.map { "${it.name} ${it.version}".trim() })
                setOnItemClickListener { _, _, position, _ ->
                    val notice = notices[position]
                    val text = TextView(this@OpenSourceLicencesActivity).apply {
                        this.text = "${"${notice.name} ${notice.version}".trim()}\n\n${notice.text}"
                        textSize = 16f
                        setTextIsSelectable(true)
                        val inset = (24 * resources.displayMetrics.density).toInt()
                        setPadding(inset, inset, inset, inset)
                    }
                    // A dialog keeps the list's scroll position and supplies a labelled close action.
                    android.app.AlertDialog.Builder(this@OpenSourceLicencesActivity)
                        .setTitle(notice.name)
                        .setView(ScrollView(this@OpenSourceLicencesActivity).apply { addView(text) })
                        .setPositiveButton(android.R.string.ok, null)
                        .show()
                }
            })
        }
    }
}

/** The list entry for the repository NOTICE. */
const val DOSSIERMD_NOTICE = "DossierMD licence and notices"

/** Resource I/O and JSON parsing share the background dispatcher. */
internal suspend fun loadLibraryNotices(readSource: () -> String): List<LibraryNotice> =
    withContext(Dispatchers.IO) { libraryNotices(readSource()) }

data class LibraryNotice(val name: String, val version: String, val text: String)

/** AboutLibraries' build-generated schema; no network lookups on the device. */
fun libraryNotices(source: String): List<LibraryNotice> {
    val json = JSONObject(source)
    val licences = json.getJSONObject("licenses")
    val libraries = json.getJSONArray("libraries")
    return (0 until libraries.length()).map { index ->
        val library = libraries.getJSONObject(index)
        val ids = library.optJSONArray("licenses")
        val texts = (0 until (ids?.length() ?: 0)).map { licenceIndex ->
            val licence = licences.getJSONObject(ids!!.getString(licenceIndex))
            listOf(licence.getString("name"), licence.optString("content"),
                licence.optString("url")).filter { it.isNotBlank() }.joinToString("\n\n")
        }
        val developers = library.optJSONArray("developers")
        val owners = (0 until (developers?.length() ?: 0)).map { developerIndex ->
            developers!!.getJSONObject(developerIndex).optString("name")
        }.filter { it.isNotBlank() }
        LibraryNotice(library.optString("name", library.getString("uniqueId")),
            library.optString("artifactVersion"), (owners + texts).joinToString("\n\n"))
    }.sortedWith(compareBy({ it.name }, { it.version }))
}
