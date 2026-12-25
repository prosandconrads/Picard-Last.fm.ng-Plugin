"""
Compatibility helpers for running under Picard 2.x (PyQt5) and Picard 3.x (PyQt6).

The Qt binding has to be the one Picard itself runs on. Both bindings can be
installed side by side (common on Linux), so "try one, fall back to the other"
may pick the wrong one and mix two Qt versions in a single process.
"""
try:
    import picard.plugin3  # noqa: F401
    IS_PICARD_V3 = True
except ImportError:
    IS_PICARD_V3 = False

_BINDINGS = ('PyQt6', 'PyQt5') if IS_PICARD_V3 else ('PyQt5', 'PyQt6')


def import_qt(*names):
    """
    Import Qt modules (e.g. ``'QtCore'``) from the binding Picard uses.
    Returns a tuple of modules in the order requested.
    """
    last_error = None
    for binding in _BINDINGS:
        try:
            package = __import__(binding, fromlist=list(names))
            return tuple(getattr(package, name) for name in names)
        except (ImportError, AttributeError) as exc:
            last_error = exc
    raise ImportError(f'No usable Qt binding for {", ".join(names)}: {last_error}')


QtCore, QtNetwork = import_qt('QtCore', 'QtNetwork')
