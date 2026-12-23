# What R8 (the release build's code shrinker) must leave alone in the phone app. The libraries bring
# their own rules; these are only for what this app reaches by reflection.

# The source is public, so renaming would hide nothing. It would only make crash reports unreadable
# and break names that are stored on the device (WorkManager's worker classes, enum names).
-dontobfuscate

# AppGson (data/AppGson.kt) reads our data classes through their constructor and their Kotlin
# metadata, and writes them field by field. Drafts saved on the device live outside data/ too.
-keepattributes RuntimeVisibleAnnotations,Signature,InnerClasses,EnclosingMethod
-keep class kotlin.Metadata { *; }
-keep class kotlin.jvm.internal.DefaultConstructorMarker
-keep class com.dossiermd.** {
    <fields>;
    <init>(...);
}

# ML Kit (the barcode scanner) creates these by name. Its own rules keep the classes, but not the
# constructors, and without them opening the scanner crashes.
-keep class * implements com.google.firebase.components.ComponentRegistrar { <init>(); }
