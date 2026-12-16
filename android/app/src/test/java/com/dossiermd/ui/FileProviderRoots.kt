package com.dossiermd.ui

import androidx.core.content.FileProvider
import org.junit.rules.ExternalResource

/**
 * androidx `FileProvider` caches each authority's path roots in a static map (`sCache`), resolved
 * once against the cache directory of whichever test touched it first, while Robolectric gives every
 * test method a fresh data directory in the same class loader. Every later test then gets "Failed to
 * find configured root" for a file under its own, correctly declared `cache/docs` or `cache/exports`:
 * a false red that reads exactly like the real defect AuditExportTest guards, and one that depends on
 * which class ran first.
 *
 * Every test class that resolves a FileProvider uri applies this rule, so the roots are recomputed
 * for its own data directory.
 */
class FileProviderRootsRule : ExternalResource() {
    override fun before() {
        val cache = FileProvider::class.java.getDeclaredField("sCache").apply { isAccessible = true }.get(null) as MutableMap<*, *>
        synchronized(cache) { cache.clear() }
    }
}
