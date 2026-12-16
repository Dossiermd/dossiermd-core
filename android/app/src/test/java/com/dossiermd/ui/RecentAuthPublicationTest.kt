package com.dossiermd.ui
import com.dossiermd.data.TokenStore
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.Response
@RunWith(RobolectricTestRunner::class)
@Config(sdk=[36],application=android.app.Application::class)
class RecentAuthPublicationTest {
    @Test fun binaryRefusalsNeverSaveJSONOrEndSession()=runBlocking {
        val context=org.robolectric.RuntimeEnvironment.getApplication()
        val tokens=TokenStore(context);val owner=tokens.sessionOwnerGeneration();val generation=LocalPhi.generation
        val directory=LocalPhi.cacheDir(context,"exports");val before=directory.list()?.toSet()
        for(status in listOf(400,428,429,503)) {
            val body="""{"detail":{"code":"recent_auth_required","purpose":"bulk_egress"}}""".toResponseBody("application/json".toMediaType())
            try{downloadZip(context,"00000000-0000-0000-0000-000000000024",GeneratedFileFormat.ZIP,"Export",tokens,{true}){Response.error<ResponseBody>(status,body)};fail("HTTP$status must not share")}
            catch(error:Exception){if(status==428)assertTrue(recentAuthRequired(error))}
            assertEquals(before,directory.list()?.toSet());assertEquals(owner,tokens.sessionOwnerGeneration());assertEquals(generation,LocalPhi.generation)
        }
    }
    @Test fun staleOwnerAndLocalCleanupPreventFileCreation()=runBlocking {
        val context=org.robolectric.RuntimeEnvironment.getApplication();val tokens=TokenStore(context)
        var current=true
        val directory=LocalPhi.cacheDir(context,"exports");val before=directory.list()?.toSet()
        try{downloadZip(context,"00000000-0000-0000-0000-000000000024",GeneratedFileFormat.ZIP,"Export",tokens,{current}){current=false;Response.success("file".toResponseBody())};fail()}
        catch(_:RecentAuthCancelled){}
        assertEquals(before,directory.list()?.toSet())
        try{downloadZip(context,"00000000-0000-0000-0000-000000000024",GeneratedFileFormat.ZIP,"Export",tokens,{true}){LocalPhi.clearAll(context);Response.success("file".toResponseBody())};fail()}
        catch(_:RecentAuthCancelled){}
        assertTrue(directory.listFiles().orEmpty().isEmpty())
    }
}
