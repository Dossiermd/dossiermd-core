package com.dossiermd.ui

import org.junit.Assert.assertEquals

/** The `Idempotency-Key` of every request to [path], in send order. FakeApi records a request here
 *  only when it carried one, so an unkeyed send shows up as a missing entry. */
internal fun FakeApi.createKeys(path: String): List<String> =
    requestIdempotencyKeys.filter { it.first == path }.map { it.second }

/**
 * [sends] POSTs of [path] were made, every one keyed, and all with ONE key: one form, retried.
 * A retry that sends no key, or a fresh one, files a second copy when the
 * first answer was lost after the server committed. Returns that key, for comparing against the
 * next form's.
 */
internal fun FakeApi.assertOneCreateKey(path: String, sends: Int = 2): String {
    assertEquals("every send of $path must be made", sends, requests.count { it == "POST $path" })
    val sent = createKeys(path)
    assertEquals("every send of $path must carry an Idempotency-Key", sends, sent.size)
    assertEquals("a retry must re-send the form's key: $sent", 1, sent.distinct().size)
    return sent.first()
}
