package com.dossiermd.ui

import com.dossiermd.data.MemberDto
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Test

// Twin: web lib/selfRename.test.ts ↔ iOS SelfRenameTests.swift.
class SelfRenameTest {
    @Test
    fun renames_only_the_self_person_whose_name_differs() = runBlocking {
        val members = mapOf(
            "fam_a" to listOf(MemberDto(id = "m1", display_name = "", is_self = true), MemberDto(id = "m2", display_name = "Other")),
            "fam_b" to listOf(MemberDto(id = "m3", display_name = "Sam", is_self = true)),
        )
        val renamed = mutableListOf<Triple<String, String, String>>()
        renameSelfInFamilies(listOf("fam_a", "fam_b"), "Sam", { members.getValue(it) }) { f, m, n -> renamed += Triple(f, m, n) }
        assertEquals(listOf(Triple("fam_a", "m1", "Sam")), renamed)
    }

    @Test
    fun a_failing_family_does_not_stop_the_others() = runBlocking {
        val renamed = mutableListOf<String>()
        renameSelfInFamilies(listOf("fam_a", "fam_b"), "Sam", { f ->
            if (f == "fam_a") error("offline")
            listOf(MemberDto(id = "m3", display_name = "Old", is_self = true))
        }) { f, _, _ -> renamed += f }
        assertEquals(listOf("fam_b"), renamed)
    }
}
