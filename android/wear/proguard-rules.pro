# What R8 (the release build's code shrinker) must leave alone in the watch app. It reaches nothing
# of its own by reflection, so the libraries' own rules are enough.

# Same as the phone app: the source is public, so renaming would only make crash reports unreadable.
-dontobfuscate
