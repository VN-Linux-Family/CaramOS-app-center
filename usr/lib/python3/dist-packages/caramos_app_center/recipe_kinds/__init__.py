"""Recipe kinds: recipes written as data. An app of one of these kinds is a spec file,
usr/share/caramos-app-center/recipes/specs/<recipe>.json, instead of a script of its own. The helper runs it as root
with usr/lib/caramos-app-center/caramos-app-center-recipe <spec> install|remove, which does what the spec's kind does.
docs/recipes.md says how to add an app.

    spec.py     reads and checks a spec (the runner, the tests and the update check all read specs through it)
    latest.py   finds the newest release a spec downloads, its version and its checksum
    system.py   the steps the kinds share, as root: downloads, keys, files, menu entries, the state file
    install.py  install and remove of each kind
    run.py      the runner's main
"""
