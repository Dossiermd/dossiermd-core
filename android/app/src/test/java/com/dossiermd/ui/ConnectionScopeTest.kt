package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.google.gson.JsonParser
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.io.File

/**
 * The consent copy for connecting families, read from the ONE fixture shared with web
 * `ConnectionScopeNotice.test.tsx` and iOS `ConnectionScopeTests.swift`, and its place in move-out.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ConnectionScopeTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    @Before fun setup() { OfflineState.markOnline(); api = FakeApi() }
    @After fun teardown() { api.stop(); OfflineState.markOnline() }

    @Test fun theCopyMatchesTheSharedFixture() {
        val file = listOf("../tests/fixtures", "../../tests/fixtures").map { File(it, "connection_scope_v1.json") }.first { it.exists() }
        val copy = JsonParser.parseString(file.readText()).asJsonObject
        val link = copy["link"].asString
        assertEquals(copy["connect"].asString, connectionScopeText(ConnectionScopeStage.CONNECT))
        assertEquals(link.replace("{family}", "Smith family"), connectionScopeText(ConnectionScopeStage.LINK, "Smith family"))
        assertEquals(link.replace("{family}", copy["link_family_fallback"].asString), connectionScopeText(ConnectionScopeStage.LINK))
    }

    @Test fun moveOutShowsTheLinkNoticeWhileKeepConnectedIsOn() {
        val repo = api.repository()
        compose.renderScreen { MoveOutDialog(repo, FAMILY_ID, "mem-2", "Maya", {}, {}) }
        val notice = connectionScopeText(ConnectionScopeStage.LINK, "their new family")
        compose.onNodeWithText(notice).assertExists()
        compose.onNode(androidx.compose.ui.test.isToggleable()).performScrollTo().performClick()
        compose.onNodeWithText(notice).assertDoesNotExist()
    }

    @Test fun movingYourselfOutNamesTheFamilyYouLeave() {
        val repo = api.repository()
        compose.renderScreen { MoveOutDialog(repo, FAMILY_ID, "mem-1", "Robert", {}, {}, me = testSession().me, movingSelf = true) }
        compose.onNodeWithText(connectionScopeText(ConnectionScopeStage.LINK, "Ellison household")).assertExists()
    }
}
