package com.dossiermd.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/** An invite hands records to someone else, so every caller goes through the sharing step-up.
 *  The onboarding invite step once called `inviteMember` bare. TWIN: web `src/lib/sharingSites.test.ts`. */
class SharingCallSitesTest {
    @Test fun everyInviteMemberCallRunsThroughRunSharingWithItsReceipt() {
        val calls = File(moduleDir(), "src/main/java").walkTopDown()
            .filter { it.isFile && it.extension == "kt" && it.name != "ApiService.kt" }
            .flatMap { file -> file.readLines().mapIndexedNotNull { i, line ->
                if (Regex("""\.inviteMember\(""").containsMatchIn(line)) "${file.name}:${i + 1}: ${line.trim()}" else null
            } }
            .toList()
        assertTrue("expected inviteMember callers", calls.isNotEmpty())
        val bare = calls.filterNot { Regex("""runSharing \{ stepUp ->.*\.inviteMember\(.*\bstepUp\)""").containsMatchIn(it) }
        assertEquals(emptyList<String>(), bare)
    }

    /** An AI-assistant token hands the family's records to an outside assistant: the mint is a share.
     *  TWIN: web sharingSites.test.ts ADAPTERS `createMcpToken`. */
    @Test fun everyCreateMcpTokenCallRunsThroughRunSharingWithItsReceipt() {
        val calls = callers("createMcpToken")
        assertTrue("expected createMcpToken callers", calls.isNotEmpty())
        val bare = calls.filterNot { Regex("""runSharing \{ stepUp ->.*\.createMcpToken\(.*\bstepUp\)""").containsMatchIn(it) }
        assertEquals(emptyList<String>(), bare)
    }

    /** A new emergency link opens a person's records. TWIN: web sharingSites.test.ts `reissueBreakGlass`. */
    @Test fun everyReissueBreakGlassCallRunsThroughRunSharingWithItsReceipt() {
        val calls = callers("reissueBreakGlass")
        assertTrue("expected reissueBreakGlass callers", calls.isNotEmpty())
        val bare = calls.filterNot { Regex("""runSharing \{ stepUp ->.*\.reissueBreakGlass\(.*\bstepUp\)""").containsMatchIn(it) }
        assertEquals(emptyList<String>(), bare)
    }

    private fun callers(method: String): List<String> = File(moduleDir(), "src/main/java").walkTopDown()
        .filter { it.isFile && it.extension == "kt" && it.name != "ApiService.kt" }
        .flatMap { file -> file.readLines().mapIndexedNotNull { i, line ->
            if (Regex("""\.$method\(""").containsMatchIn(line)) "${file.name}:${i + 1}: ${line.trim()}" else null
        } }
        .toList()

    private fun moduleDir(): File {
        var dir = File(".").absoluteFile
        repeat(8) {
            if (File(dir, "src/main/AndroidManifest.xml").isFile) return dir
            dir = dir.parentFile ?: return@repeat
        }
        error("could not find the :app module dir from ${File(".").absolutePath}")
    }
}
