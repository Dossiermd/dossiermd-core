package com.dossiermd.ui

import org.junit.Assert.assertEquals
import org.junit.Test

class NutritionServingUnitTest {
    @Test fun missingServingUnitDoesNotInventOrConvertUnits() {
        assertEquals(2.5 to "", convertServing(2.5, null, false))
        assertEquals(2.5 to "", convertServing(2.5, null, true))
    }
    @Test fun knownUnitsKeepTheirExistingConversion() {
        assertEquals(1.0 to "oz", convertServing(28.3495, "g", true))
        assertEquals(29.6 to "ml", convertServing(1.0, "fl oz", false))
        assertEquals(2.0 to "slice", convertServing(2.0, "slice", true))
    }
}
