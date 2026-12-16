package com.dossiermd.ui

import com.dossiermd.data.DeviceOut
import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

// Twins: web/src/lib/deviceIdentity.test.ts ↔ ios/DossierMDTests/DeviceIdentityTests.swift.
class DeviceIdentityTest {
    @Test fun deviceProvenanceCopy() {
        val vectors = listOf(
            Triple("203.0.113.7", "direct", "IP 203.0.113.7"),
            Triple("2001:db8:1:2::7", "caddy", "IP 2001:db8:1:2::7"),
            Triple("203.0.113.8", "app_platform", "IP 203.0.113.8"),
            Triple("100.101.102.103", "tailnet", "Tailnet IP 100.101.102.103"),
            Triple(null, "unavailable", "IP unavailable"),
            Triple("172.18.0.9", null, "IP unavailable"),
            Triple("172.18.0.9", "future-source", "IP unavailable"),
            Triple("", "direct", "IP unavailable"),
        )
        vectors.forEach { (ip, source, line) -> assertEquals(line, deviceIpLine(ip, source)) }
    }

    @Test fun deviceHistoryCopyAndDuplicateReferences() {
        assertEquals("abcdef01", deviceReference("00000000-0000-4000-8000-1234ABCDEF01"))
        assertEquals("Firefox on Linux", deviceSoftwareLine("Linux", "Firefox"))
        assertEquals("Safari", deviceSoftwareLine(null, "Safari"))
        assertEquals("Android", deviceSoftwareLine("Android", null))
        assertEquals("OS/browser unavailable", deviceSoftwareLine(null, null))
        val rows = listOf(
            DeviceOut(id = "00000000-0000-4000-8000-1234ABCDEF01", label = "Laptop", created_at = "", last_seen_at = ""),
            DeviceOut(id = "00000000-0000-4000-8000-1234ABCDEF02", label = "Laptop", created_at = "", last_seen_at = ""),
            DeviceOut(id = "00000000-0000-4000-8000-1234ABCDEF03", label = "laptop", created_at = "", last_seen_at = ""),
        )
        assertEquals(listOf("abcdef01", "abcdef02", null), rows.map { deviceRowReference(it, rows) })
        assertEquals(listOf("abcdef01", "abcdef02", null), rows.map { deviceRowReference(it, rows.reversed()) })
        val collision = rows[0].copy(id = "11111111-0000-4000-8000-1234ABCDEF01")
        val colliding = rows + collision
        assertEquals(rows[0].id.lowercase(), deviceRowReference(rows[0], colliding))
        assertEquals(collision.id.lowercase(), deviceRowReference(collision, colliding))
        assertEquals("abcdef02", deviceRowReference(rows[1], colliding))
    }

    @Test fun oldAndNewDeviceResponsesDecode() {
        val old = """{"id":"d1","label":"Laptop","created_at":"2026-10-01T10:00:00Z","last_seen_at":"2026-10-17T10:00:00Z","last_ip":"172.18.0.9","current":true}"""
        val legacy = Gson().fromJson(old, DeviceOut::class.java)
        assertNull(legacy.ip_source)
        assertEquals("IP unavailable", deviceIpLine(legacy.last_ip, legacy.ip_source))
        val current = Gson().fromJson(old.dropLast(1) + ""","ip_source":"direct"}""", DeviceOut::class.java)
        assertEquals("direct", current.ip_source)
        assertEquals("IP 172.18.0.9", deviceIpLine(current.last_ip, current.ip_source))
    }
}
