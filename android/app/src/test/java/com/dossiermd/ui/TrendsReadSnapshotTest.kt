package com.dossiermd.ui

import org.junit.Assert.*
import org.junit.Test

class TrendsReadSnapshotTest {
    @Test fun loadedRowsRemainAvailableWhileReturningReadIsPending() {
        val snapshot = TrendsReadSnapshot()
        val known = TrackerSummary("Known cycle", hasData = true)
        snapshot.metrics = Result.success(emptyList())
        snapshot.trackers[TrendTracker.CYCLE] = Result.success(known)
        assertEquals(known, snapshot.tracker(TrendTracker.CYCLE, null)?.getOrThrow())
        assertTrue(snapshot.metrics(null)!!.isSuccess)
    }

    @Test fun transportFailureKeepsTheLoadedHubExtent() {
        val snapshot = TrendsReadSnapshot()
        val known = TrackerSummary("Known cycle", hasData = true)
        snapshot.trackers[TrendTracker.CYCLE] = Result.success(known)
        val unreachable = Result.failure<TrackerSummary>(java.net.UnknownHostException("Offline"))
        assertEquals(known, snapshot.tracker(TrendTracker.CYCLE, unreachable)?.getOrThrow())
    }

    @Test fun ordinaryIoFailureStillSurfacesInsteadOfShowingPreviousData() {
        val snapshot = TrendsReadSnapshot()
        snapshot.trackers[TrendTracker.CYCLE] = Result.success(TrackerSummary("Known cycle", hasData = true))
        val localFailure = java.io.IOException("Could not decode local data")
        assertSame(localFailure, snapshot.tracker(TrendTracker.CYCLE, Result.failure(localFailure))?.exceptionOrNull())
    }

    @Test fun completedReadReplacesSnapshotAndFailureRemainsAnError() {
        val snapshot = TrendsReadSnapshot()
        snapshot.trackers[TrendTracker.CYCLE] = Result.success(TrackerSummary("Known cycle", hasData = true))
        val newResult = Result.success(TrackerSummary("No days logged", hasData = false))
        assertFalse(snapshot.tracker(TrendTracker.CYCLE, newResult)!!.getOrThrow().hasData)
        val failed = Result.failure<TrackerSummary>(IllegalStateException("Unavailable"))
        assertTrue(snapshot.tracker(TrendTracker.CYCLE, failed)!!.isFailure)
    }
}
