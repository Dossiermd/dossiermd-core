package com.dossiermd

import android.app.Application
import android.content.Context
import androidx.test.runner.AndroidJUnitRunner

/** The fixture-only tests must never start DossierMDApp's configured API or workers. */
class DossierMDTestRunner : AndroidJUnitRunner() {
    override fun newApplication(cl: ClassLoader?, className: String?, context: Context?): Application =
        super.newApplication(cl, Application::class.java.name, context)
}
