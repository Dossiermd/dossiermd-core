package com.dossiermd.ui

import com.dossiermd.data.NutritionGoalOut
import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Test

class NutritionTargetDefaultsTest {
    private val json = """{"member_id":"mem-1","calorie_target":2100,"protein_g":105,"carbs_g":250,"fat_g":70,"dri_preset":"us"}"""
    @Test fun omittedOverridesMatchTheEmptyBackendDefault() {
        val goal = Gson().fromJson(json, NutritionGoalOut::class.java)
        assertEquals(effectiveTargets(goal.copy(nutrient_targets = emptyMap()), "US"), effectiveTargets(goal, "US"))
    }
    @Test fun explicitNullOverridesKeepPresetAndMacroTargets() {
        val goal = Gson().fromJson(json.dropLast(1) + ",\"nutrient_targets\":null}", NutritionGoalOut::class.java)
        val targets = effectiveTargets(goal, "US")
        assertEquals(2100.0, targets.getValue("calories"), 0.0)
        assertEquals(105.0, targets.getValue("protein_g"), 0.0)
        assertEquals(presetValue("us", "iron_mg"), targets["iron_mg"])
    }
    @Test fun explicitOverrideStillWinsOverThePreset() {
        val goal = Gson().fromJson(json.dropLast(1) + ",\"nutrient_targets\":{\"iron_mg\":23}}", NutritionGoalOut::class.java)
        assertEquals(23.0, effectiveTargets(goal, "US").getValue("iron_mg"), 0.0)
    }
}
