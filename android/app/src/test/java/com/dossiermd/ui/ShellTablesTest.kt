package com.dossiermd.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ShellTablesTest {
    @Test fun trendsDestsDissolveReproductiveHealthAndDropCalendar() {
        assertEquals(
            listOf(
                Dest.Measurements, Dest.AllEntries, Dest.Sleep, Dest.NutritionHub, Dest.Journal, Dest.MedsHub,
                Dest.ExerciseHub, Dest.Assessments, Dest.Episodes,
                Dest.Cycle, Dest.Pregnancy, Dest.Newborn, Dest.Growth, Dest.Intimacy,
            ),
            trendsDests,
        )
    }

    @Test fun everyTrendsDestinationHasALibraryGroup() {
        trendsDests.forEach { assertNotNull("${it.route} has no Trends group", trendsGroupOf[it]) }
        assertEquals(TrendsGroup.LIFE_STAGES, trendsGroupOf[Dest.Newborn])
        assertEquals(TrendsGroup.HISTORY, trendsGroupOf[Dest.AllEntries])
    }

    @Test fun recordsGroupsHoldEveryRecordsDestinationExactlyOnce() {
        val grouped = recordsGroups.flatMap { it.dests }
        assertEquals(grouped.size, grouped.toSet().size)
        assertEquals(recordsDests.toSet(), grouped.toSet())
        val routes = recordsGroups.first { it.title == "Results & files" }.dests.map { it.route }
        assertEquals("inbox", routes[routes.indexOf("documents") + 1])
        assertEquals(listOf("Clinical", "Results & files", "Family & care"), recordsGroups.map { it.title })
    }

    @Test fun moreIsHouseholdScheduleSharingDataSystem() {
        assertEquals(listOf("Household", "Schedule", "Sharing", "Data", "System"), moreGroups.map { it.title })
        assertEquals(listOf(Dest.People, Dest.FamilyTree, Dest.Caregiver), moreGroups.first().dests)
        assertTrue(Dest.Calendar in moreGroups[1].dests)
        assertTrue(listOf(Dest.Me, Dest.Assistant, Dest.Search).all { it in moreGroups.last().dests })
    }

    @Test fun noDestinationSitsInTwoTabs() {
        val trends = trendsDests.toSet()
        val records = recordsDests.toSet()
        val more = moreGroups.flatMap { it.dests }.toSet()
        assertTrue((trends intersect records).isEmpty())
        assertTrue((trends intersect more).isEmpty())
        assertTrue((records intersect more).isEmpty())
    }

    @Test fun everyNavGroupDestinationHasATab() {
        val covered = trendsDests.toSet() + recordsDests + moreGroups.flatMap { it.dests } +
            Dest.Home + Dest.ReproHub
        navGroups.flatMap { it.dests }.forEach { assertTrue("${it.route} has no tab", it in covered) }
    }
}
