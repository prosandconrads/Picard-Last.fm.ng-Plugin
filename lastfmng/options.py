import os

from picard import log

from . import plugin, settings
from .compat import import_qt

try:
    QtCore, QtGui, QtWidgets = import_qt('QtCore', 'QtGui', 'QtWidgets')
except ImportError:
    QtCore = None
    QtGui = None
    QtWidgets = None

try:
    from picard.plugin3.api import OptionsPage as _BaseOptionsPage
except ImportError:
    try:
        from picard.ui.options import OptionsPage as _BaseOptionsPage
    except ImportError:
        _BaseOptionsPage = None


def build_config_updates(
    lastfm_key,
    ignore_feat_artists,
    soundtrack_is_no_genre,
    default_unknown,
    min_score,
    default_mode,
    cache_enabled,
    cache_ttl_days,
    category_states,
):
    """Build a ``{section: {option: value}}`` dict for ``settings.save_user_config``."""
    updates = {
        'global': {
            'lastfm_key': lastfm_key.strip(),
            'ignore_feat_artists': str(bool(ignore_feat_artists)),
            'soundtrack_is_no_genre': str(bool(soundtrack_is_no_genre)),
            'default_unknown': default_unknown.strip(),
            'min_score': str(max(0, int(min_score))),
            'cache_enabled': str(bool(cache_enabled)),
            'cache_ttl_days': str(max(0, int(cache_ttl_days))),
        },
        'category-defaults': {
            'mode': (
                default_mode
                if default_mode in settings.VALID_TAG_MODES
                else 'replace'
            ),
        },
    }
    for cat_name, enabled in category_states.items():
        updates[f'category-{cat_name}'] = {'enabled': str(bool(enabled))}
    return updates


def ensure_user_config_file():
    """Ensure ``config.ini`` exists with a helpful header and return its path."""
    path = settings.get_user_config_path()
    if not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(
                '; Last.fm.ng user overrides (see defaults.ini for all options)\n'
                '[global]\n'
            )
    return path


if _BaseOptionsPage is not None and QtWidgets is not None:
    class LastFMOptionsPage(_BaseOptionsPage):
        NAME = 'lastfmng'
        TITLE = 'Last.fm.ng'
        PARENT = 'plugins'

        def __init__(self, parent=None):
            super().__init__(parent)
            self._category_boxes = {}
            self._build_ui()

        def _build_ui(self):
            root = QtWidgets.QVBoxLayout(self)

            # API section
            api_group = QtWidgets.QGroupBox('Last.fm API', self)
            api_form = QtWidgets.QFormLayout(api_group)
            self.api_key_edit = QtWidgets.QLineEdit(api_group)
            api_form.addRow('API Key:', self.api_key_edit)
            root.addWidget(api_group)

            # General tagging options
            tag_group = QtWidgets.QGroupBox('Tagging', self)
            tag_form = QtWidgets.QFormLayout(tag_group)
            self.ignore_feat_cb = QtWidgets.QCheckBox(
                'Ignore featured artists when looking up tags', tag_group
            )
            self.soundtrack_cb = QtWidgets.QCheckBox(
                "Exclude 'soundtrack' from searchlists", tag_group
            )
            self.default_unknown_edit = QtWidgets.QLineEdit(tag_group)
            self.default_unknown_edit.setPlaceholderText(
                'Leave empty to keep unmatched tags unset'
            )
            self.min_score_spin = QtWidgets.QSpinBox(tag_group)
            self.min_score_spin.setRange(0, 100)
            self.mode_combo = QtWidgets.QComboBox(tag_group)
            self.mode_combo.addItems(list(settings.VALID_TAG_MODES))

            tag_form.addRow(self.ignore_feat_cb)
            tag_form.addRow(self.soundtrack_cb)
            tag_form.addRow('Default fallback:', self.default_unknown_edit)
            tag_form.addRow('Minimum tag score:', self.min_score_spin)
            tag_form.addRow('Existing tag mode:', self.mode_combo)
            root.addWidget(tag_group)

            # Cache options
            cache_group = QtWidgets.QGroupBox('Disk Cache', self)
            cache_form = QtWidgets.QFormLayout(cache_group)
            self.cache_enabled_cb = QtWidgets.QCheckBox(
                'Persist Last.fm tag cache to disk', cache_group
            )
            self.cache_ttl_spin = QtWidgets.QSpinBox(cache_group)
            self.cache_ttl_spin.setRange(0, 3650)
            self.cache_ttl_spin.setSuffix(' days')
            self.cache_ttl_spin.setSpecialValueText('Never expire')

            cache_btn_row = QtWidgets.QHBoxLayout()
            self.clear_cache_btn = QtWidgets.QPushButton('Clear Cache', cache_group)
            self.clear_cache_btn.clicked.connect(self._on_clear_cache)
            self.cache_status_label = QtWidgets.QLabel('', cache_group)
            cache_btn_row.addWidget(self.clear_cache_btn)
            cache_btn_row.addWidget(self.cache_status_label)
            cache_btn_row.addStretch()

            cache_form.addRow(self.cache_enabled_cb)
            cache_form.addRow('Cache TTL:', self.cache_ttl_spin)
            cache_form.addRow(cache_btn_row)
            root.addWidget(cache_group)

            # Categories
            cat_group = QtWidgets.QGroupBox('Enabled Categories', self)
            cat_grid = QtWidgets.QGridLayout(cat_group)
            for idx, category in enumerate(settings.CATEGORIES):
                cb = QtWidgets.QCheckBox(category.name, cat_group)
                self._category_boxes[category.name] = cb
                cat_grid.addWidget(cb, idx // 3, idx % 3)
            root.addWidget(cat_group)

            # Config file utilities
            util_row = QtWidgets.QHBoxLayout()
            self.open_cfg_btn = QtWidgets.QPushButton('Open config.ini', self)
            self.open_cfg_btn.clicked.connect(self._on_open_config)
            self.reload_cfg_btn = QtWidgets.QPushButton('Reload config', self)
            self.reload_cfg_btn.clicked.connect(self._on_reload_config)
            util_row.addWidget(self.open_cfg_btn)
            util_row.addWidget(self.reload_cfg_btn)
            util_row.addStretch()
            root.addLayout(util_row)
            root.addStretch()

        def _update_cache_status(self):
            mem_count, disk_count = plugin.TAG_CACHE.stats()
            self.cache_status_label.setText(
                f'Memory: {mem_count}, Disk: {disk_count}'
            )

        def _on_clear_cache(self):
            plugin.TAG_CACHE.clear(clear_disk=True)
            self._update_cache_status()

        def _on_open_config(self):
            path = ensure_user_config_file()
            if QtGui is not None and QtCore is not None:
                QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))

        def _on_reload_config(self):
            try:
                settings.reload_config()
            except Exception as exc:
                # e.g. a typo in config.ini; keep the previous settings active
                log.error('Failed to reload Last.fm.ng configuration: %s', exc)
                self.cache_status_label.setText(f'Reload failed: {exc}')
                return
            self.load()

        def load(self):
            self.api_key_edit.setText(settings.LASTFM_KEY)
            self.ignore_feat_cb.setChecked(settings.ENABLE_IGNORE_FEAT_ARTISTS)
            self.soundtrack_cb.setChecked(
                bool(settings.get_config('global', 'soundtrack_is_no_genre', 'boolean'))
            )
            self.default_unknown_edit.setText(settings.DEFAULT_UNKNOWN)
            self.min_score_spin.setValue(settings.MIN_SCORE)

            default_mode = (
                settings.get_config('category-defaults', 'mode') or 'replace'
            ).strip().lower()
            idx = self.mode_combo.findText(default_mode)
            if idx >= 0:
                self.mode_combo.setCurrentIndex(idx)

            self.cache_enabled_cb.setChecked(settings.CACHE_ENABLED)
            self.cache_ttl_spin.setValue(settings.CACHE_TTL_DAYS)

            by_name = {c.name: c.is_enabled for c in settings.CATEGORIES}
            for name, cb in self._category_boxes.items():
                cb.setChecked(bool(by_name.get(name, False)))
            self._update_cache_status()

        def save(self):
            updates = build_config_updates(
                lastfm_key=self.api_key_edit.text(),
                ignore_feat_artists=self.ignore_feat_cb.isChecked(),
                soundtrack_is_no_genre=self.soundtrack_cb.isChecked(),
                default_unknown=self.default_unknown_edit.text(),
                min_score=self.min_score_spin.value(),
                default_mode=self.mode_combo.currentText(),
                cache_enabled=self.cache_enabled_cb.isChecked(),
                cache_ttl_days=self.cache_ttl_spin.value(),
                category_states={
                    name: cb.isChecked()
                    for name, cb in self._category_boxes.items()
                },
            )
            # Picard calls save() on every page whenever the dialog is
            # accepted. Only write what the user actually changed, so an
            # untouched page never creates or rewrites config.ini.
            updates = settings.changed_only(updates)
            if not updates:
                return
            try:
                settings.save_user_config(updates)
            except Exception as exc:
                log.error('Failed to save Last.fm.ng configuration: %s', exc)
else:
    LastFMOptionsPage = None
