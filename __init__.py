"""
Picard 3 entry point for the Last.fm.ng plugin.

Picard 3 installs a plugin by cloning its git repository and expects
``MANIFEST.toml`` and ``__init__.py`` at the top level of that repository.
The plugin itself lives in the ``lastfmng`` package, which is also the folder
Picard 2 users copy into their plugins directory, so this module only forwards
Picard's ``enable()`` and ``disable()`` calls to it.
"""
from .lastfmng import disable, enable

__all__ = ['disable', 'enable']
