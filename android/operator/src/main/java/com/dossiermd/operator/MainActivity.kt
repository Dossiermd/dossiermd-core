package com.dossiermd.operator

import android.content.Context
import android.os.Build
import android.os.Bundle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.appcompat.app.AppCompatActivity
import androidx.compose.material3.Surface
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import com.dossiermd.ui.setSecure
import com.dossiermd.ui.theme.DossierMDTheme

class MainActivity : AppCompatActivity() {
    private lateinit var model: OperatorModel

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.setSecure(true)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) setRecentsScreenshotEnabled(false)
        enableEdgeToEdge()
        val factory = viewModelFactory {
            initializer {
                val preferences = applicationContext.getSharedPreferences("paired_console", Context.MODE_PRIVATE)
                OperatorModel(PairedConsoleStore(preferences), KeystorePhoneKeys)
            }
        }
        model = ViewModelProvider(this, factory)[OperatorModel::class.java]
        val prompt = fingerprintPrompt()
        setContent {
            DossierMDTheme {
                Surface { OperatorApp(model, prompt) }
            }
        }
    }

    override fun onStart() {
        super.onStart()
        model.returned()
    }

    override fun onStop() {
        super.onStop()
        if (!isChangingConfigurations) model.left()
    }
}
