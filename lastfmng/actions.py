"""
Context menu actions for albums and tracks.
"""
from . import settings
from .compat import import_qt
from .refresh import is_refreshing, refresh_albums

try:
    from picard.plugin3.api import BaseAction as _BaseAction
except ImportError:
    try:
        from picard.ui.itemviews import BaseAction as _BaseAction
    except ImportError:
        _BaseAction = None

REFRESH_TITLE = 'Refresh Last.fm tags'
SELECTIVE_TITLE = 'Refresh selected Last.fm tags\u2026'


def _select_categories():
    """The dialog is created only when this action is invoked."""
    QtWidgets, = import_qt('QtWidgets')
    dialog = QtWidgets.QDialog(QtWidgets.QApplication.activeWindow())
    dialog.setWindowTitle(SELECTIVE_TITLE.rstrip('\u2026'))
    layout = QtWidgets.QVBoxLayout(dialog)
    layout.addWidget(QtWidgets.QLabel('Choose which categories to update.'))
    area = QtWidgets.QScrollArea()
    area.setWidgetResizable(True)
    contents = QtWidgets.QWidget()
    categories = QtWidgets.QVBoxLayout(contents)
    boxes = {}
    for category in settings.CATEGORIES:
        if category.is_enabled:
            box = QtWidgets.QCheckBox(category.name)
            box.setChecked(True)
            categories.addWidget(box)
            boxes[category.name] = box
    categories.addStretch()
    area.setWidget(contents)
    layout.addWidget(area)
    artists = QtWidgets.QCheckBox('Refresh only artist lookups')
    artists.setToolTip('Use only cached results for albums and tracks. '
                       'Missing results are skipped.')
    layout.addWidget(artists)
    button_class = QtWidgets.QDialogButtonBox
    standard = getattr(button_class, 'StandardButton', button_class)
    buttons = button_class(standard.Ok | standard.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    ok = buttons.button(standard.Ok)
    ok.setText('Refresh')

    def selected():
        return {name for name, box in boxes.items() if box.isChecked()}

    def enable_refresh():
        ok.setEnabled(bool(selected()))

    for box in boxes.values():
        box.toggled.connect(enable_refresh)
    enable_refresh()
    run = getattr(dialog, 'exec', None) or dialog.exec_
    if run():
        return selected(), artists.isChecked()
    return None


if _BaseAction is not None:
    class RefreshLastFmTags(_BaseAction):
        NAME = REFRESH_TITLE   # Picard 2
        TITLE = REFRESH_TITLE  # Picard 3

        def callback(self, objs):
            refresh_albums(objs, api=getattr(self, 'api', None))


    class RefreshSelectedLastFmTags(_BaseAction):
        NAME = SELECTIVE_TITLE
        TITLE = SELECTIVE_TITLE

        def callback(self, objs):
            selected = _select_categories()
            if selected:
                names, artists = selected
                refresh_albums(objs, only_categories=names, artist_only=artists,
                               api=getattr(self, 'api', None))
else:
    RefreshLastFmTags = None
    RefreshSelectedLastFmTags = None


__all__ = ['RefreshLastFmTags', 'RefreshSelectedLastFmTags', 'is_refreshing', 'refresh_albums']
