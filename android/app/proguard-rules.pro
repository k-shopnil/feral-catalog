# Shrink only: no renaming, so stack traces and Python -> Kotlin calls by name keep working.
-dontobfuscate
# Python calls these by name (listener callbacks, RunState.PyListener, Engine): keep the app's own code whole.
-keep class app.feral.catalog.** { *; }
-keep class com.chaquo.python.** { *; }
# Tink (EncryptedSharedPreferences) references annotation-only classes that aren't shipped.
-dontwarn com.google.errorprone.annotations.**
-dontwarn javax.annotation.**
