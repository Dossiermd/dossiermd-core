package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.GraphicsMode
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36],application=android.app.Application::class)
class SupportPlainTextTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api:FakeApi
    private val ticket="""{"id":"t1","subject":"<strong>Account help</strong>","category":"account","status":"open","priority":"normal","created_at":"2026-09-01T12:00:00Z","last_message_at":"2026-09-01T12:00:00Z","message_count":1}"""
    @Before fun setup(){api=FakeApi().on("support/tickets","[$ticket]")}
    @After fun teardown(){api.stop()}
    @Test fun listDisplaysPlainSubjectAndRetainsTicketNavigation(){
        var opened:String?=null
        val repo=api.repository()
        compose.renderScreen { SupportScreen(repo,testSession()){opened=it} }
        compose.awaitText("Account help")
        compose.onNodeWithText("<strong>Account help</strong>").assertDoesNotExist()
        compose.onNodeWithText("Account help").performClick()
        Assert.assertEquals("t1",opened)
    }
    @Test fun detailUsesInertTextAndKeepsInternalMessagesHidden(){
        api.on("support/tickets/t1",ticket.dropLast(1)+""","messages":[{"id":"m1","author_type":"admin","body":"<p>Use <strong>Settings</strong> &amp; retry.</p>","internal":false,"created_at":"2026-09-01T12:00:00Z"},{"id":"m2","author_type":"admin","body":"<b>Private operator note</b>","internal":true,"created_at":"2026-09-01T12:00:00Z"}]}""")
        val repo=api.repository()
        compose.renderScreen { SupportTicketScreen(repo,testSession(),"t1") }
        compose.awaitText("Use Settings & retry.")
        compose.onNodeWithText("Account help").assertExists()
        compose.onNodeWithText("Private operator note",substring=true).assertDoesNotExist()
    }
    @Test fun ordinaryComparisonsAndLiteralCodeRemainIntact(){
        val plain="Value < 3 and x > 1; <custom_tag> is a literal identifier."
        Assert.assertEquals(plain,supportPlainText(plain))
        Assert.assertEquals("Help & advice",supportPlainText("<strong>Help &amp; advice</strong>"))
        Assert.assertEquals("Open settings",supportPlainText("<a href='javascript:alert(1)'>Open settings</a>"))
    }
}
