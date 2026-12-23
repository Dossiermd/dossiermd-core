package com.dossiermd

/**
 * How much of a screenshot may differ from its committed golden, as a share of its pixels. The one definition, compiled
 * into the tests of both `:app` and `:wear`.
 *
 * 0.01% is 37 pixels of a 412×900 phone frame. Changing one word of small text moves 200 pixels or more, and the same
 * tree recorded twice moves none. Raising this hides stale goldens; a capture that needs more is not settled yet.
 */
const val SCREENSHOT_CHANGE_THRESHOLD = 0.0001f
