package com.dossiermd.wear

import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import androidx.wear.watchface.complications.data.ComplicationType
import androidx.wear.watchface.complications.datasource.ComplicationDataSourceService

/**
 * Fixtures and manifest introspection shared by the Wear tests.
 *
 * Two things live here rather than in one test class, and both for the same reason — a second copy
 * would let the copies drift apart silently:
 *
 *  - [FULL_PAYLOAD] is used by BOTH the behavioural assertions and the goldens, so a golden can
 *    never end up depicting different data from the assertions that claim to describe it.
 *  - the service and type lists are DERIVED FROM THE MERGED MANIFEST, not hand-written. A sixth
 *    complication added to the manifest is swept by the duress and invariant tests automatically;
 *    a hand-maintained list would have let it through unnoticed, which is exactly the slot most
 *    likely to keep showing data after a wipe.
 */

/**
 * A deadline no test run will reach — 2100-01-01T00:00:00Z. A figure dated to it is fresh whatever
 * the clock says, so no assertion (and no golden) depends on the day the suite runs.
 */
internal const val FAR_FUTURE = 4_102_444_800_000L

/** The five figures the phone dates, keyed as `buildWearPayload` keys its `until` map. */
internal val DEADLINE_KEYS = listOf("readiness", "doses", "next", "latestReading", "water")

/** One payload exercising every field the watch can render, every figure dated to [FAR_FUTURE]. */
internal const val FULL_PAYLOAD = """
{"v":3,
 "readiness":{"score":72,"band":"good"},
 "doses":{"taken":2,"target":5},
 "nextReminderTime":"09:00",
 "nextTitle":"Cardiology review",
 "latestReading":"6.1 mmol/L",
 "metricLabel":"Blood glucose",
 "water":{"loggedMl":1200,"targetMl":2000,"display":"1200 ml"},
 "until":{"readiness":4102444800000,"doses":4102444800000,"next":4102444800000,
          "latestReading":4102444800000,"water":4102444800000}}
"""

/** What `clearWidgets` pushes on duress — schema version and nothing else. */
internal const val DURESS_PAYLOAD = """{"v":3}"""

/**
 * [payload] with every figure's deadline set to [until] — the dating the phone applies, added to a
 * hand-written payload. The watch shows no figure that arrives undated, so a fixture that means
 * "this figure is current" has to say so.
 */
internal fun dated(payload: String, until: Long = FAR_FUTURE): String =
    org.json.JSONObject(payload)
        .put("until", org.json.JSONObject().apply { DEADLINE_KEYS.forEach { put(it, until) } })
        .toString()

/** [payload] with its deadlines removed — what a phone built before they existed sends. */
internal fun undated(payload: String): String =
    org.json.JSONObject(payload).apply { remove("until") }.toString()

internal const val SUPPORTED_TYPES_META = "android.support.wearable.complications.SUPPORTED_TYPES"
internal const val UPDATE_PERIOD_META = "android.support.wearable.complications.UPDATE_PERIOD_SECONDS"
internal const val COMPLICATION_UPDATE_ACTION =
    "android.support.wearable.complications.ACTION_COMPLICATION_UPDATE_REQUEST"

/**
 * The complication services the MANIFEST declares, found the way the system finds them: by
 * resolving the update-request action against our own package.
 */
@Suppress("DEPRECATION")
internal fun manifestComplicationServices(context: Context): List<ServiceInfo> =
    context.packageManager.queryIntentServices(
        Intent(COMPLICATION_UPDATE_ACTION).setPackage(context.packageName),
        PackageManager.GET_META_DATA,
    ).map { it.serviceInfo }.sortedBy { it.name }

internal fun manifestComplicationClasses(context: Context): List<Class<*>> =
    manifestComplicationServices(context).map { Class.forName(it.name) }

/** Instantiates each manifest-declared complication, attached and ready to take a request. */
internal fun manifestComplicationInstances(context: Context): List<ComplicationDataSourceService> =
    manifestComplicationClasses(context).map { cls ->
        org.robolectric.Robolectric
            .buildService(cls.asSubclass(ComplicationDataSourceService::class.java))
            .create()
            .get()
    }

/** The types a given service advertises, parsed out of its manifest meta-data. */
internal fun declaredTypesOf(info: ServiceInfo): List<ComplicationType> =
    info.metaData.getString(SUPPORTED_TYPES_META)!!
        .split(",")
        .map { ComplicationType.valueOf(it.trim()) }

internal fun declaredTypesOf(context: Context, cls: Class<*>): List<ComplicationType> =
    declaredTypesOf(serviceInfoOf(context, cls))

@Suppress("DEPRECATION")
internal fun serviceInfoOf(context: Context, cls: Class<*>): ServiceInfo =
    context.packageManager
        .getServiceInfo(ComponentName(context, cls), PackageManager.GET_META_DATA)

/**
 * Guards the derivation itself. Every sweep below is only as exhaustive as this number, so a
 * deleted or unregistered complication has to fail loudly here rather than quietly shrink the
 * sweeps to nothing.
 */
internal const val EXPECTED_COMPLICATION_COUNT = 5
