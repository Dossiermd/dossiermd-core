package com.dossiermd

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Loads every class the app compiles, the way a device does the first time a screen opens.
 *
 * The Kotlin compiler has written a class with a method named `<anonymous>`, which compiles and
 * then fails with `ClassFormatError` on first load. `scripts/check_kotlin_sources.py` refuses the
 * two source shapes seen to do that; this test looks at the compiled result, whatever the shape.
 * Nothing is initialised, so no app code runs.
 */
class ClassLoadingTest {

    private val loader = javaClass.classLoader!!

    @Test
    fun every_compiled_class_can_be_loaded() {
        val output = File(DevLog::class.java.protectionDomain.codeSource.location.toURI())
        val names = if (output.isDirectory) {
            output.walkTopDown().filter { it.isFile }.map { it.relativeTo(output).invariantSeparatorsPath }.toList()
        } else {
            java.util.jar.JarFile(output).use { jar -> jar.entries().asSequence().map { it.name }.toList() }
        }.filter { it.startsWith("com/dossiermd/") && it.endsWith(".class") }
        assertTrue("only ${names.size} classes found in $output", names.size > 1_000)

        val broken = names.mapNotNull { name ->
            try {
                Class.forName(name.removeSuffix(".class").replace('/', '.'), false, loader)
                null
            } catch (e: LinkageError) {
                "$name: $e"
            }
        }
        assertEquals("classes that would crash the app when first loaded", emptyList<String>(), broken)
    }

    /** The control: the JVM refuses the name the compiler wrote, so the test above can fail. */
    @Test
    fun a_method_named_anonymous_does_not_load() {
        val name = Sample::class.java.name
        val bytes = loader.getResourceAsStream(name.replace('.', '/') + ".class")!!.use { it.readBytes() }
        val broken = String(bytes, Charsets.ISO_8859_1).replace("elevenchars", "<anonymous>")
            .toByteArray(Charsets.ISO_8859_1)
        val direct = object : ClassLoader(loader) {
            fun define(code: ByteArray): Class<*> = defineClass(name, code, 0, code.size)
        }
        assertThrows(ClassFormatError::class.java) { direct.define(broken) }
    }

    private class Sample {
        @Suppress("unused")
        fun elevenchars() = Unit
    }
}
