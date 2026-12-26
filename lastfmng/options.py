import os

from picard import log
from picard.metadata import Metadata

from . import plugin, settings, unused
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

try:
    from picard.ui.options import OptionsCheckError
except ImportError:
    OptionsCheckError = None

# how many collected tags the "Unused tags" tab lists
UNUSED_LIMIT = 300
# how many tags without a category the preview lists
PREVIEW_UNMATCHED_LIMIT = 25

MANUAL_ENTRY = 'Enter artist and title by hand'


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
    split_artist_credits=None,
    lookup_by_mbid=None,
    cache_ttl_days_empty=None,
    collect_unused=None,
    offline=None,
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
    if split_artist_credits is not None:
        updates['global']['split_artist_credits'] = str(bool(split_artist_credits))
    if lookup_by_mbid is not None:
        updates['global']['lookup_by_mbid'] = str(bool(lookup_by_mbid))
    if cache_ttl_days_empty is not None:
        updates['global']['cache_ttl_days_empty'] = str(max(0, int(cache_ttl_days_empty)))
    if collect_unused is not None:
        updates['global']['collect_unused'] = str(bool(collect_unused))
    if offline is not None:
        updates['global']['offline'] = str(bool(offline))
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


def format_tag_list(text):
    """
    Tidy a list of tags typed with commas or line breaks into ``"a, b, c"``,
    dropping blanks and repeated tags.
    """
    seen = set()
    tags = []
    for part in settings._parse_csv(str(text or '').replace('\n', ',')):
        tag = ' '.join(part.split()).replace(',', '\\,')
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            tags.append(tag)
    return ', '.join(tags)


def literal_tag_pattern(tag):
    """A promoted Last.fm tag is a literal, even if it looks like a glob."""
    tag = ' '.join(tag.split()).replace(',', '\\,')
    if '*' in tag or '?' in tag:
        return tag.replace('[', '[[]').replace('*', '[*]').replace('?', '[?]')
    return tag


def category_state(category):
    """The editable settings of a category, as shown in the category editor."""
    return {
        'limit': min(max(int(category.limit or 0), 0), 2147483647),
        'threshold': int(round(float(category.threshold or 0) * 100)),
        'mode': category.mode,
        'metatag_track': category.get_metatag('track') or '',
        'metatag_album': category.get_metatag('album') or '',
        'separator': category.separator or '',
        'sort': bool(category.sort),
        'titlecase': bool(category.titlecase),
        'album_fallback': bool(category.album_fallback),
        'extra': format_tag_list(
            settings.get_config('searchlist-extra', category.name)
        ),
        'exclude': format_tag_list(category.category_config('exclude')),
        'regexp': category.regexp or '',
    }


def _quote_separator(separator):
    # leading and trailing blanks only survive in the INI file inside quotes
    if separator and separator != separator.strip():
        return f'"{separator}"'
    return separator


_CATEGORY_OPTION_FORMAT = {
    'limit': lambda value: str(int(value)),
    'threshold': lambda value: f'{int(value) / 100:g}',
    'separator': _quote_separator,
    'sort': lambda value: str(bool(value)),
    'titlecase': lambda value: str(bool(value)),
    'album_fallback': lambda value: str(bool(value)),
    'exclude': format_tag_list,
}


def build_category_updates(initial, current):
    """
    Turn the category editor's state into ``{section: {option: value}}``.

    ``initial`` and ``current`` map category names to ``category_state()``
    dicts. Only what differs between the two is returned, so a category the
    user did not touch contributes nothing.
    """
    updates = {}
    for name, state in current.items():
        before = initial.get(name, {})
        for key, value in state.items():
            if before.get(key) == value:
                continue
            if key == 'extra':
                updates.setdefault('searchlist-extra', {})[name] = format_tag_list(value)
                continue
            formatter = _CATEGORY_OPTION_FORMAT.get(key, lambda v: str(v).strip())
            updates.setdefault(f'category-{name}', {})[key] = formatter(value)
    return updates


def merge_updates(*parts):
    merged = {}
    for part in parts:
        for section, options in (part or {}).items():
            merged.setdefault(section, {}).update(options)
    return merged


def preview_rows(report):
    """
    Describe a tagger report (see ``TaggerBase.filter_and_set_metadata``) as
    rows for the preview: a list of ``(title, result, children)`` where
    ``children`` is a list of ``(tag, share, what happened)``.

    ``share`` is the tag's score relative to the best tag overall.
    """
    all_tags = report['tags']
    top_score = max((score for _tag, score in all_tags), default=0) or 1

    def share(score):
        return f'{score / top_score * 100:.0f}%'

    rows = []
    for entry in report['categories']:
        # the entry records the settings the category was applied with,
        # which need not be the active ones when unsaved changes are previewed
        if not entry['enabled']:
            continue
        name, metatag = entry['name'], entry['metatag']
        if metatag is None:
            continue

        final = ', '.join(str(value) for value in entry.get('final') or [])
        if entry.get('preserved'):
            result = f'{final}  (kept existing value)' if final else '(left empty)'
        elif entry.get('override'):
            result = f'{final}  (override)'
        elif entry.get('from_album'):
            result = f'{final}  (no tags of its own: taken from the album)'
        elif not entry['used']:
            result = '(nothing found, left empty)'
            if final:
                result = f'{final}  (nothing found)'
        else:
            result = final

        matched = dict(entry['matched'])
        used = [tag for tag, _score in entry['used']]
        children = []
        for tag, score in entry['used']:
            note = 'used'
            if tag not in matched:
                note = 'used (moved here from another category)'
            if entry.get('preserved') or entry.get('override'):
                note = 'matched, not written'
            children.append((tag, share(score), note))
        for tag, score in entry['overflow']:
            if tag in used:
                continue
            note = f"over the limit of {entry['limit']}"
            if entry['overflow_to']:
                note += f", passed on to {entry['overflow_to']}"
            children.append((tag, share(score), note))
        for tag, score in entry['dropped']:
            children.append((
                tag, share(score),
                f"too rare: below {entry['share'] * 100:.0f}% of the best {name} tag",
            ))
        rows.append((f'{name}  \u2192  {metatag}', result, children))

    unmatched = report['unmatched']
    if unmatched:
        children = [
            (tag, share(score), 'not on any list')
            for tag, score in unmatched[:PREVIEW_UNMATCHED_LIMIT]
        ]
        more = len(unmatched) - len(children)
        title = f'Tags without a category ({len(unmatched)})'
        rows.append((title, f'{more} more not shown' if more > 0 else '', children))

    sources = report.get('sources') or {}
    labels = (
        ('album', 'album'), ('all_track', 'tracks of the album'),
        ('all_artist', 'artists of the album'), ('track', 'track'),
        ('artist', 'artist'),
    )
    children = [
        (label, '', f'{sources[key]} tags' if sources[key] else 'no tags')
        for key, label in labels
        if key in sources and (sources[key] or key in _scope_sources(report['scope']))
    ]
    rows.append(('Received from Last.fm', '', children))
    return rows


def _scope_sources(scope):
    if scope == 'album':
        return ('album', 'all_track', 'all_artist')
    return ('track', 'artist')


def _enum(owner, scope, name):
    """A Qt enum value by name, with (PyQt6) or without (older PyQt5) its scope."""
    scoped = getattr(owner, scope, None)
    if scoped is not None and hasattr(scoped, name):
        return getattr(scoped, name)
    return getattr(owner, name)


class _PreviewTrack:
    """Stands in for a track when the preview is filled in by hand."""

    def __init__(self, metadata):
        self.metadata = metadata


def _copy_metadata(source):
    metadata = Metadata()
    metadata.copy(source)
    return metadata


if _BaseOptionsPage is not None and QtWidgets is not None:
    class LastFMOptionsPage(_BaseOptionsPage):
        NAME = 'lastfmng'
        TITLE = 'Last.fm.ng'
        PARENT = 'plugins'

        def __init__(self, parent=None):
            super().__init__(parent)
            self._category_boxes = {}
            self._is_loaded = False
            # category editor: name -> category_state() as loaded / as edited
            self._cat_initial = {}
            self._cat_state = {}
            self._cat_shown = None
            # unused tags to drop from the collection when saving
            self._unused_remove = set()
            self._unused_ignore = set()
            self._unused_clear = False
            self._advanced_initial = ''
            self._staged_ini = None
            self._preview_tagger = None
            self._preview_albums = []
            self._preview_tracks = []
            self._build_ui()

        # ------------------------------------------------------------------
        # construction
        # ------------------------------------------------------------------
        def _build_ui(self):
            root = QtWidgets.QVBoxLayout(self)
            self.tabs = QtWidgets.QTabWidget(self)
            root.addWidget(self.tabs)
            self.tabs.addTab(self._build_general_tab(), 'General')
            self.tabs.addTab(self._build_categories_tab(), 'Categories')
            self.tabs.addTab(self._build_unused_tab(), 'Unused tags')
            self.tabs.addTab(self._build_preview_tab(), 'Preview')
            self.tabs.addTab(self._build_advanced_tab(), 'Advanced')
            from . import tools_ui
            tools_ui.install(self)

        def _build_general_tab(self):
            tab = QtWidgets.QWidget(self)
            root = QtWidgets.QVBoxLayout(tab)

            # API section
            api_group = QtWidgets.QGroupBox('Last.fm API', tab)
            api_form = QtWidgets.QFormLayout(api_group)
            self.api_key_edit = QtWidgets.QLineEdit(api_group)
            api_form.addRow('API Key:', self.api_key_edit)
            root.addWidget(api_group)

            # General tagging options
            tag_group = QtWidgets.QGroupBox('Tagging', tab)
            tag_form = QtWidgets.QFormLayout(tag_group)
            self.split_artists_cb = QtWidgets.QCheckBox(
                'Look up each credited artist separately', tag_group
            )
            self.split_artists_cb.setToolTip(
                'A track by "A & B" gets the tags of A and of B instead of '
                'those of an artist called "A & B".'
            )
            self.mbid_cb = QtWidgets.QCheckBox(
                'Look up artists by MusicBrainz ID first, by name second', tag_group
            )
            self.mbid_cb.setToolTip(
                'Finds artists that Last.fm knows under another name than '
                'MusicBrainz. Albums and tracks are always looked up by name.'
            )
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

            tag_form.addRow(self.split_artists_cb)
            tag_form.addRow(self.mbid_cb)
            tag_form.addRow(self.ignore_feat_cb)
            tag_form.addRow(self.soundtrack_cb)
            tag_form.addRow('Default fallback:', self.default_unknown_edit)
            tag_form.addRow('Minimum tag score:', self.min_score_spin)
            tag_form.addRow('Existing tag mode:', self.mode_combo)
            root.addWidget(tag_group)

            # Cache options
            cache_group = QtWidgets.QGroupBox('Disk Cache', tab)
            cache_form = QtWidgets.QFormLayout(cache_group)
            self.cache_enabled_cb = QtWidgets.QCheckBox(
                'Persist Last.fm tag cache to disk', cache_group
            )
            self.offline_cb = QtWidgets.QCheckBox(
                'Work offline using only cached Last.fm results', cache_group
            )
            self.cache_ttl_spin = QtWidgets.QSpinBox(cache_group)
            self.cache_ttl_spin.setRange(0, 3650)
            self.cache_ttl_spin.setSuffix(' days')
            self.cache_ttl_spin.setSpecialValueText('Never expire')
            self.cache_empty_ttl_spin = QtWidgets.QSpinBox(cache_group)
            self.cache_empty_ttl_spin.setRange(0, 3650)
            self.cache_empty_ttl_spin.setSuffix(' days')
            self.cache_empty_ttl_spin.setSpecialValueText('Same as above')
            self.cache_empty_ttl_spin.setToolTip(
                'New releases gain tags over time. Albums, tracks and artists '
                'Last.fm had no tags for are asked for again after this time.'
            )

            cache_btn_row = QtWidgets.QHBoxLayout()
            self.clear_cache_btn = QtWidgets.QPushButton('Clear Cache', cache_group)
            self.clear_cache_btn.clicked.connect(self._on_clear_cache)
            self.cache_status_label = QtWidgets.QLabel('', cache_group)
            cache_btn_row.addWidget(self.clear_cache_btn)
            cache_btn_row.addWidget(self.cache_status_label)
            cache_btn_row.addStretch()

            cache_form.addRow(self.cache_enabled_cb)
            cache_form.addRow(self.offline_cb)
            cache_form.addRow('Cache TTL:', self.cache_ttl_spin)
            cache_form.addRow(
                'Retry items without tags after:', self.cache_empty_ttl_spin
            )
            cache_form.addRow(cache_btn_row)
            root.addWidget(cache_group)

            # Categories
            cat_group = QtWidgets.QGroupBox('Enabled Categories', tab)
            self.cat_grid = QtWidgets.QGridLayout(cat_group)
            root.addWidget(cat_group)
            root.addStretch()
            return tab

        def _build_categories_tab(self):
            tab = QtWidgets.QWidget(self)
            root = QtWidgets.QVBoxLayout(tab)

            pick_row = QtWidgets.QHBoxLayout()
            pick_row.addWidget(QtWidgets.QLabel('Category:', tab))
            self.cat_combo = QtWidgets.QComboBox(tab)
            self.cat_combo.currentIndexChanged.connect(self._on_category_selected)
            pick_row.addWidget(self.cat_combo, 1)
            root.addLayout(pick_row)

            form = QtWidgets.QFormLayout()
            self.cat_limit_spin = QtWidgets.QSpinBox(tab)
            self.cat_limit_spin.setRange(0, 50)
            self.cat_limit_spin.setSpecialValueText('None')
            self.cat_limit_spin.setToolTip('How many tags the category may write.')
            self.cat_threshold_spin = QtWidgets.QSpinBox(tab)
            self.cat_threshold_spin.setRange(0, 100)
            self.cat_threshold_spin.setSuffix(' %')
            self.cat_threshold_spin.setToolTip(
                'A tag is only used if its score reaches this share of the '
                "category's best tag. Higher values drop rarely used tags."
            )
            self.cat_mode_combo = QtWidgets.QComboBox(tab)
            self.cat_mode_combo.addItems(list(settings.VALID_TAG_MODES))
            self.cat_track_tag_edit = QtWidgets.QLineEdit(tab)
            self.cat_album_tag_edit = QtWidgets.QLineEdit(tab)
            self.cat_separator_edit = QtWidgets.QLineEdit(tab)
            self.cat_separator_edit.setPlaceholderText(
                'Empty: write the tags as separate values'
            )
            flags_row = QtWidgets.QHBoxLayout()
            self.cat_sort_cb = QtWidgets.QCheckBox('Sort alphabetically', tab)
            self.cat_titlecase_cb = QtWidgets.QCheckBox('Title Case', tab)
            flags_row.addWidget(self.cat_sort_cb)
            flags_row.addWidget(self.cat_titlecase_cb)
            flags_row.addStretch()
            self.cat_fallback_cb = QtWidgets.QCheckBox(
                "Give tracks without tags of their own the album's tags", tab
            )
            self.cat_extra_edit = QtWidgets.QPlainTextEdit(tab)
            self.cat_extra_edit.setMaximumHeight(70)
            self.cat_extra_edit.setPlaceholderText(
                'Tags to accept in addition to the built-in list, separated by commas'
            )
            self.cat_exclude_edit = QtWidgets.QPlainTextEdit(tab)
            self.cat_exclude_edit.setMaximumHeight(55)
            self.cat_exclude_edit.setPlaceholderText(
                'Tags never to use here, separated by commas (* and ? allowed)'
            )
            self.cat_regexp_edit = QtWidgets.QLineEdit(tab)
            self.cat_regexp_edit.setPlaceholderText(
                'Regular expression; replaces the built-in list when set'
            )
            self.cat_list_label = QtWidgets.QLabel('', tab)
            self.cat_list_label.setWordWrap(True)

            form.addRow('Maximum tags:', self.cat_limit_spin)
            form.addRow('Minimum share of best tag:', self.cat_threshold_spin)
            form.addRow('Existing tag mode:', self.cat_mode_combo)
            form.addRow('Track tag:', self.cat_track_tag_edit)
            form.addRow('Album tag:', self.cat_album_tag_edit)
            form.addRow('Separator:', self.cat_separator_edit)
            form.addRow('', flags_row)
            form.addRow('', self.cat_fallback_cb)
            form.addRow('Additional tags:', self.cat_extra_edit)
            form.addRow('Excluded tags:', self.cat_exclude_edit)
            form.addRow('Pattern:', self.cat_regexp_edit)
            form.addRow('', self.cat_list_label)
            root.addLayout(form)
            root.addStretch()
            return tab

        def _build_unused_tab(self):
            tab = QtWidgets.QWidget(self)
            root = QtWidgets.QVBoxLayout(tab)

            self.collect_unused_cb = QtWidgets.QCheckBox(
                'Collect the Last.fm tags that match no category while tagging', tab
            )
            root.addWidget(self.collect_unused_cb)
            self.unused_info_label = QtWidgets.QLabel('', tab)
            self.unused_info_label.setWordWrap(True)
            root.addWidget(self.unused_info_label)

            self.unused_table = QtWidgets.QTableWidget(0, 2, tab)
            self.unused_table.setHorizontalHeaderLabels(['Tag', 'Score'])
            self.unused_table.setSelectionBehavior(
                _enum(QtWidgets.QAbstractItemView, 'SelectionBehavior', 'SelectRows')
            )
            self.unused_table.setSelectionMode(
                _enum(QtWidgets.QAbstractItemView, 'SelectionMode', 'ExtendedSelection')
            )
            self.unused_table.setEditTriggers(
                _enum(QtWidgets.QAbstractItemView, 'EditTrigger', 'NoEditTriggers')
            )
            self.unused_table.verticalHeader().setVisible(False)
            self.unused_table.horizontalHeader().setSectionResizeMode(
                0, _enum(QtWidgets.QHeaderView, 'ResizeMode', 'Stretch')
            )
            root.addWidget(self.unused_table, 1)

            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel('Add selected to:', tab))
            self.unused_target_combo = QtWidgets.QComboBox(tab)
            row.addWidget(self.unused_target_combo)
            self.unused_add_btn = QtWidgets.QPushButton('Add', tab)
            self.unused_add_btn.clicked.connect(self._on_unused_add)
            row.addWidget(self.unused_add_btn)
            row.addStretch()
            self.unused_ignore_btn = QtWidgets.QPushButton('Ignore', tab)
            self.unused_ignore_btn.setToolTip(
                'Remove the selected tags and never collect them again.'
            )
            self.unused_ignore_btn.clicked.connect(self._on_unused_ignore)
            row.addWidget(self.unused_ignore_btn)
            self.unused_clear_btn = QtWidgets.QPushButton('Clear list', tab)
            self.unused_clear_btn.clicked.connect(self._on_unused_clear)
            row.addWidget(self.unused_clear_btn)
            root.addLayout(row)
            return tab

        def _build_preview_tab(self):
            tab = QtWidgets.QWidget(self)
            root = QtWidgets.QVBoxLayout(tab)

            intro = QtWidgets.QLabel(
                'Shows the tags an album or track would get with the settings '
                'in this dialog, including changes that are not saved yet, '
                'and what happened to every Last.fm tag on the way.', tab
            )
            intro.setWordWrap(True)
            root.addWidget(intro)

            form = QtWidgets.QFormLayout()
            self.preview_album_combo = QtWidgets.QComboBox(tab)
            self.preview_album_combo.currentIndexChanged.connect(
                self._on_preview_album_selected
            )
            self.preview_scope_combo = QtWidgets.QComboBox(tab)
            self.preview_artist_edit = QtWidgets.QLineEdit(tab)
            self.preview_album_edit = QtWidgets.QLineEdit(tab)
            self.preview_album_edit.setPlaceholderText('Optional')
            self.preview_title_edit = QtWidgets.QLineEdit(tab)
            self.preview_title_edit.setPlaceholderText(
                'Leave empty to preview the album tags'
            )
            form.addRow('Album:', self.preview_album_combo)
            form.addRow('Show tags of:', self.preview_scope_combo)
            form.addRow('Artist:', self.preview_artist_edit)
            form.addRow('Album title:', self.preview_album_edit)
            form.addRow('Track title:', self.preview_title_edit)
            self._preview_form = form
            root.addLayout(form)

            row = QtWidgets.QHBoxLayout()
            self.preview_btn = QtWidgets.QPushButton('Preview', tab)
            self.preview_btn.clicked.connect(self._on_preview)
            self.preview_status_label = QtWidgets.QLabel('', tab)
            self.preview_status_label.setWordWrap(True)
            row.addWidget(self.preview_btn)
            row.addWidget(self.preview_status_label, 1)
            root.addLayout(row)

            self.preview_tree = QtWidgets.QTreeWidget(tab)
            self.preview_tree.setHeaderLabels(['Category / tag', 'Score', 'After', 'Before'])
            self.preview_tree.setRootIsDecorated(True)
            header = self.preview_tree.header()
            fit = _enum(QtWidgets.QHeaderView, 'ResizeMode', 'ResizeToContents')
            header.setSectionResizeMode(0, fit)
            header.setSectionResizeMode(1, fit)
            header.setSectionResizeMode(
                2, _enum(QtWidgets.QHeaderView, 'ResizeMode', 'Stretch')
            )
            header.setSectionResizeMode(
                3, _enum(QtWidgets.QHeaderView, 'ResizeMode', 'Stretch')
            )
            header.setStretchLastSection(False)
            root.addWidget(self.preview_tree, 1)
            return tab

        def _build_advanced_tab(self):
            tab = QtWidgets.QWidget(self)
            root = QtWidgets.QVBoxLayout(tab)

            intro = QtWidgets.QLabel(
                'Your settings in the format of defaults.ini. Whatever the '
                'other tabs save is written here; everything else, such as '
                '[translations], [weights], complete [searchlist] entries or '
                'new [category-...] sections, can be added by hand.', tab
            )
            intro.setWordWrap(True)
            root.addWidget(intro)
            self.advanced_location_label = QtWidgets.QLabel('', tab)
            self.advanced_location_label.setWordWrap(True)
            root.addWidget(self.advanced_location_label)

            self.advanced_edit = QtWidgets.QPlainTextEdit(tab)
            self.advanced_edit.setLineWrapMode(
                _enum(QtWidgets.QPlainTextEdit, 'LineWrapMode', 'NoWrap')
            )
            try:
                self.advanced_edit.setFont(QtGui.QFontDatabase.systemFont(
                    _enum(QtGui.QFontDatabase, 'SystemFont', 'FixedFont')
                ))
            except (AttributeError, TypeError):
                pass
            root.addWidget(self.advanced_edit, 1)

            transfer = QtWidgets.QHBoxLayout()
            self.import_btn = QtWidgets.QPushButton('Import settings…', tab)
            self.import_btn.clicked.connect(self._on_import)
            self.export_btn = QtWidgets.QPushButton('Export settings…', tab)
            self.export_btn.clicked.connect(self._on_export)
            self.restore_btn = QtWidgets.QPushButton('Restore previous settings', tab)
            self.restore_btn.clicked.connect(self._on_restore)
            self.restore_btn.setToolTip(
                'Review the previous saved settings before accepting changes.'
            )
            for button in (self.import_btn, self.export_btn, self.restore_btn):
                transfer.addWidget(button)
            transfer.addStretch()
            root.addLayout(transfer)

            # Config file utilities
            util_row = QtWidgets.QHBoxLayout()
            self.open_defaults_btn = QtWidgets.QPushButton('Open defaults.ini', tab)
            self.open_defaults_btn.setToolTip(
                'Shows every option and its default. Do not edit that file: '
                'it is replaced when the plugin is updated.'
            )
            self.open_defaults_btn.clicked.connect(self._on_open_defaults)
            self.open_cfg_btn = QtWidgets.QPushButton('Open config.ini', tab)
            self.open_cfg_btn.clicked.connect(self._on_open_config)
            self.reload_cfg_btn = QtWidgets.QPushButton('Reload config', tab)
            self.reload_cfg_btn.setToolTip(
                'Reads the settings again and discards unsaved changes in this dialog.'
            )
            self.reload_cfg_btn.clicked.connect(self._on_reload_config)
            util_row.addWidget(self.open_defaults_btn)
            util_row.addWidget(self.open_cfg_btn)
            util_row.addWidget(self.reload_cfg_btn)
            util_row.addStretch()
            root.addLayout(util_row)
            # on Picard 3 the settings are not in a file of their own
            self.open_cfg_btn.setVisible(not self._uses_picard_config())
            return tab

        # ------------------------------------------------------------------
        # Picard access
        # ------------------------------------------------------------------
        @staticmethod
        def _uses_picard_config():
            return settings._USER_STORE is not None

        def _picard_tagger(self):
            api = getattr(self, 'api', None)
            tagger = getattr(api, 'tagger', None) if api is not None else None
            if tagger is None:
                tagger = getattr(self, 'tagger', None)
            return tagger

        def _picard_webservice(self):
            api = getattr(self, 'api', None)
            webservice = getattr(api, 'web_service', None) if api is not None else None
            if webservice is None:
                webservice = getattr(self._picard_tagger(), 'webservice', None)
            return webservice

        def _loaded_albums(self):
            """Albums that are loaded in Picard, the selected ones first."""
            tagger = self._picard_tagger()
            try:
                albums = [
                    album for album in dict(tagger.albums).values()
                    if getattr(album, 'loaded', False) and getattr(album, 'tracks', None)
                ]
                selected = list(tagger.window.selected_objects or [])
            except Exception:
                return []
            selected_albums = []
            for obj in selected:
                album = obj if hasattr(obj, 'tracks') else getattr(obj, 'album', None)
                if any(album is known for known in albums):
                    if not any(album is known for known in selected_albums):
                        selected_albums.append(album)
            others = [
                album for album in albums
                if not any(album is known for known in selected_albums)
            ]
            return selected_albums + others

        # ------------------------------------------------------------------
        # general tab
        # ------------------------------------------------------------------
        def _update_cache_status(self):
            mem_count, disk_count = plugin.TAG_CACHE.stats()
            self.cache_status_label.setText(
                f'Memory: {mem_count}, Disk: {disk_count}'
            )

        def _on_clear_cache(self):
            plugin.TAG_CACHE.clear(clear_disk=True)
            self._update_cache_status()

        def _open_file(self, path):
            if QtGui is not None and QtCore is not None:
                QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))

        def _on_open_config(self):
            self._open_file(ensure_user_config_file())

        def _on_open_defaults(self):
            self._open_file(os.path.join(settings.get_config_dir(), 'defaults.ini'))

        def _on_reload_config(self):
            try:
                settings.Overrides(user_text=settings.get_user_config_text())
                settings.reload_config()
            except Exception as exc:
                # e.g. a typo in config.ini; keep the previous settings active
                log.error('Failed to reload Last.fm.ng configuration: %s', exc)
                self.cache_status_label.setText(f'Reload failed: {exc}')
                self.advanced_location_label.setText(f'Reload failed: {exc}')
                return
            self.load()

        # ------------------------------------------------------------------
        # category editor
        # ------------------------------------------------------------------
        def _read_category_widgets(self):
            return {
                'limit': self.cat_limit_spin.value(),
                'threshold': self.cat_threshold_spin.value(),
                'mode': self.cat_mode_combo.currentText(),
                'metatag_track': self.cat_track_tag_edit.text().strip(),
                'metatag_album': self.cat_album_tag_edit.text().strip(),
                'separator': self.cat_separator_edit.text(),
                'sort': self.cat_sort_cb.isChecked(),
                'titlecase': self.cat_titlecase_cb.isChecked(),
                'album_fallback': self.cat_fallback_cb.isChecked(),
                'extra': format_tag_list(self.cat_extra_edit.toPlainText()),
                'exclude': format_tag_list(self.cat_exclude_edit.toPlainText()),
                'regexp': self.cat_regexp_edit.text().strip(),
            }

        def _refresh_categories(self):
            names = [category.name for category in settings.CATEGORIES]
            if list(self._category_boxes) == names:
                return
            current = self.cat_combo.currentText()
            self.cat_combo.blockSignals(True)
            self.cat_combo.clear()
            self.cat_combo.addItems(names)
            self.cat_combo.setCurrentIndex(max(0, self.cat_combo.findText(current)))
            self.cat_combo.blockSignals(False)
            for box in self._category_boxes.values():
                self.cat_grid.removeWidget(box)
                box.hide()
                box.deleteLater()
            self._category_boxes.clear()
            for index, name in enumerate(names):
                box = QtWidgets.QCheckBox(name, self.cat_grid.parentWidget())
                self._category_boxes[name] = box
                self.cat_grid.addWidget(box, index // 3, index % 3)

        @staticmethod
        def _set_spin_value(spin, value, default_max):
            # Keep larger legacy values intact, even on a page saved untouched.
            value = min(max(int(value), 0), 2147483647)
            spin.setMaximum(max(value, default_max))
            spin.setValue(value)

        def _show_category(self, name):
            state = self._cat_state.get(name)
            if state is None:
                return
            self._cat_shown = None   # do not store while the widgets change
            self._set_spin_value(self.cat_limit_spin, state['limit'], 50)
            self.cat_threshold_spin.setValue(state['threshold'])
            idx = self.cat_mode_combo.findText(state['mode'])
            self.cat_mode_combo.setCurrentIndex(max(0, idx))
            self.cat_track_tag_edit.setText(state['metatag_track'])
            self.cat_album_tag_edit.setText(state['metatag_album'])
            self.cat_separator_edit.setText(state['separator'])
            self.cat_sort_cb.setChecked(state['sort'])
            self.cat_titlecase_cb.setChecked(state['titlecase'])
            self.cat_fallback_cb.setChecked(state['album_fallback'])
            self.cat_extra_edit.setPlainText(state['extra'])
            self.cat_exclude_edit.setPlainText(state['exclude'])
            self.cat_regexp_edit.setText(state['regexp'])
            self.cat_list_label.setText(self._describe_searchlist(name))
            self._cat_shown = name

        @staticmethod
        def _describe_searchlist(name):
            words = settings.get_config('searchlist', name) or ''
            count = len([word for word in words.split(',') if word.strip()])
            if count:
                return (
                    f'The built-in list for {name} has {count} tags. Replace '
                    f'it as a whole with a [searchlist] entry on the Advanced tab.'
                )
            return f'{name} has no built-in list of tags.'

        def _store_shown_category(self):
            if self._cat_shown is not None:
                self._cat_state[self._cat_shown] = self._read_category_widgets()

        def _on_category_selected(self, _index=None):
            self._store_shown_category()
            self._show_category(self.cat_combo.currentText())

        def _category_updates(self):
            self._store_shown_category()
            return build_category_updates(self._cat_initial, self._cat_state)

        # ------------------------------------------------------------------
        # unused tags
        # ------------------------------------------------------------------
        def _load_unused(self):
            hidden = self._unused_remove | self._unused_ignore
            rows = [] if self._unused_clear else [
                (tag, score)
                for tag, score in settings.unmatched_tags(unused.top(UNUSED_LIMIT))
                if tag not in hidden
            ]
            self.unused_table.setRowCount(len(rows))
            for index, (tag, score) in enumerate(rows):
                for column, text in enumerate((tag, str(score))):
                    self.unused_table.setItem(
                        index, column, QtWidgets.QTableWidgetItem(text)
                    )
            if rows:
                text = (
                    f'{len(rows)} tags that were found on Last.fm but are on no '
                    f"category's list, most used first. Add the useful ones to "
                    f'a category; they take effect when you save.'
                )
            elif settings.ENABLE_COLLECT_UNUSED:
                text = 'Nothing collected yet. Load some albums and come back.'
            else:
                text = (
                    'Nothing collected. Tick the box above and load some '
                    'albums to see which Last.fm tags your categories miss.'
                )
            self.unused_info_label.setText(text)

        def _selected_unused_tags(self):
            rows = sorted({index.row() for index in self.unused_table.selectedIndexes()})
            return [self.unused_table.item(row, 0).text() for row in rows]

        def _on_unused_add(self):
            target = self.unused_target_combo.currentText()
            tags = self._selected_unused_tags()
            if not tags or target not in self._cat_state:
                return
            self._store_shown_category()
            state = self._cat_state[target]
            additions = [literal_tag_pattern(tag) for tag in tags]
            state['extra'] = format_tag_list(', '.join([state['extra']] + additions))
            if self._cat_shown == target:
                self._show_category(target)
            self._unused_remove.update(tags)
            self._load_unused()

        def _on_unused_ignore(self):
            self._unused_ignore.update(self._selected_unused_tags())
            self._load_unused()

        def _on_unused_clear(self):
            self._unused_clear = True
            self._load_unused()

        def _apply_unused_changes(self):
            if self._unused_clear:
                unused.clear()
            if self._unused_ignore:
                unused.ignore(sorted(self._unused_ignore))
            if self._unused_remove:
                unused.remove(sorted(self._unused_remove))
            self._unused_remove = set()
            self._unused_ignore = set()
            self._unused_clear = False

        # ------------------------------------------------------------------
        # preview
        # ------------------------------------------------------------------
        def _load_preview_sources(self):
            self._preview_albums = self._loaded_albums()
            self.preview_album_combo.blockSignals(True)
            self.preview_album_combo.clear()
            for album in self._preview_albums:
                metadata = album.metadata
                self.preview_album_combo.addItem(
                    f"{metadata['albumartist']} \u2013 {metadata['album']}"
                )
            self.preview_album_combo.addItem(MANUAL_ENTRY)
            self.preview_album_combo.blockSignals(False)
            self.preview_album_combo.setCurrentIndex(0)
            self._on_preview_album_selected()

        def _preview_album(self):
            index = self.preview_album_combo.currentIndex()
            if 0 <= index < len(self._preview_albums):
                return self._preview_albums[index]
            return None

        def _on_preview_album_selected(self, _index=None):
            album = self._preview_album()
            manual = album is None
            self.preview_scope_combo.clear()
            self._preview_tracks = []
            if not manual:
                self._preview_tracks = list(album.tracks)
                self.preview_scope_combo.addItem('The album')
                for track in self._preview_tracks:
                    metadata = track.metadata
                    self.preview_scope_combo.addItem(
                        f"Track {metadata['tracknumber']}: {metadata['title']}"
                    )
            for widget in (
                self.preview_artist_edit,
                self.preview_album_edit,
                self.preview_title_edit,
            ):
                self._set_form_row_visible(widget, manual)
            self._set_form_row_visible(self.preview_scope_combo, not manual)

        def _set_form_row_visible(self, widget, visible):
            widget.setVisible(visible)
            label = self._preview_form.labelForField(widget)
            if label is not None:
                label.setVisible(visible)

        def _preview_subject(self):
            """Return ``(scope, metadata, tracks)`` for what is to be previewed."""
            album = self._preview_album()
            if album is not None:
                index = self.preview_scope_combo.currentIndex()
                if index >= 1 and index - 1 < len(self._preview_tracks):
                    track = self._preview_tracks[index - 1]
                    return 'track', _copy_metadata(track.metadata), []
                return 'album', _copy_metadata(album.metadata), self._preview_tracks

            artist = self.preview_artist_edit.text().strip()
            title = self.preview_title_edit.text().strip()
            metadata = Metadata()
            metadata['artist'] = artist
            metadata['albumartist'] = artist
            metadata['album'] = self.preview_album_edit.text().strip()
            if title:
                metadata['title'] = title
                return 'track', metadata, []
            if not artist:
                return None, metadata, []
            track_metadata = Metadata()
            track_metadata['artist'] = artist
            return 'album', metadata, [_PreviewTrack(track_metadata)]

        def _on_preview(self):
            self.preview_tree.clear()
            try:
                overrides = settings.Overrides(user_text=self._proposed_text())
            except Exception as exc:
                self.preview_status_label.setText(f'These settings would not work: {exc}')
                return

            scope, metadata, tracks = self._preview_subject()
            if scope is None:
                self.preview_status_label.setText('Enter an artist first.')
                return
            webservice = self._picard_webservice()
            if webservice is None:
                self.preview_status_label.setText('Picard is not ready to look up tags.')
                return

            tagger = plugin.LastFMTagger(
                None, metadata, None,
                tracks=tracks, detached=True, webservice=webservice,
            )
            tagger.context = lambda: overrides
            self._preview_tagger = tagger
            self.preview_btn.setEnabled(False)
            self.preview_status_label.setText('Asking Last.fm\u2026')

            with overrides:
                # Work on the copy exactly as it is. Clearing tag values would
                # make append and fill_empty behave like replace.
                if scope == 'album':
                    tagger.before_finalize.append(tagger.process_album_tags)
                    tagger.before_finalize.append(lambda: self._show_preview(tagger))
                    tagger.request_album_toptags()
                    tagger.request_all_track_toptags()
                    tagger.request_all_artist_toptags()
                else:
                    tagger.before_finalize.append(tagger.process_track_tags)
                    tagger.before_finalize.append(lambda: self._show_preview(tagger))
                    tagger.request_track_toptags()
                    tagger.request_artist_toptags()

        def _show_preview(self, tagger):
            if tagger is not self._preview_tagger:
                return   # an older preview that finished late
            try:
                self._fill_preview(tagger)
            except RuntimeError:
                # the options dialog was closed while Last.fm was answering
                self._preview_tagger = None

        def _fill_preview(self, tagger):
            self.preview_btn.setEnabled(True)
            self.preview_tree.clear()
            report = tagger.report
            if not report:
                self.preview_status_label.setText('The preview failed; see the log.')
                return
            before = {
                entry['name']: ', '.join(map(str, entry.get('before') or []))
                for entry in report['categories']
            }
            for title, result, children in preview_rows(report):
                previous = before.get(title.split('  \u2192  ', 1)[0], '')
                item = QtWidgets.QTreeWidgetItem([title, '', result, previous])
                item.setToolTip(2, result)
                item.setToolTip(3, previous)
                for tag, score, note in children:
                    child = QtWidgets.QTreeWidgetItem([tag, score, note])
                    child.setToolTip(2, note)
                    item.addChild(child)
                self.preview_tree.addTopLevelItem(item)
                item.setExpanded(bool(children) and not title.startswith('Tags without'))
            total = len(report['tags'])
            errors = list(dict.fromkeys(report.get('errors') or []))
            if errors:
                error_item = QtWidgets.QTreeWidgetItem(['Lookup problems'])
                for error in errors:
                    child = QtWidgets.QTreeWidgetItem(['', '', error])
                    child.setToolTip(2, error)
                    error_item.addChild(child)
                self.preview_tree.insertTopLevelItem(0, error_item)
                error_item.setExpanded(True)
                self.preview_status_label.setText(
                    f'Incomplete results ({total} tags). {errors[0]}'
                )
                return
            self.preview_status_label.setText(
                f'{total} different tags received. Scores are relative to the '
                f'strongest tag.' if total else
                'Last.fm has no tags for this.'
            )

        # ------------------------------------------------------------------
        # advanced tab
        # ------------------------------------------------------------------
        def _changed_advanced_text(self):
            """The text of the Advanced tab if the user edited it, else None."""
            text = self.advanced_edit.toPlainText()
            if self._staged_ini is not None and text == self._staged_ini[0]:
                # Preserve the exact imported text on restore. QPlainTextEdit
                # normalizes line endings, even when the user touched nothing.
                return self._staged_ini[1]
            if text == self._advanced_initial:
                return None
            if text and not text.endswith('\n'):
                text += '\n'
            return text

        def _proposed_text(self):
            return settings.proposed_user_config(
                self._collect_updates(), self._changed_advanced_text()
            )

        def _stage_settings(self, text):
            """Show an imported or restored configuration without saving it."""
            candidate = settings.Overrides(user_text=text)
            if (self._changed_advanced_text() is not None or self._collect_updates()
                    or self._unused_clear or self._unused_remove or self._unused_ignore):
                yes = _enum(QtWidgets.QMessageBox, 'StandardButton', 'Yes')
                no = _enum(QtWidgets.QMessageBox, 'StandardButton', 'No')
                answer = QtWidgets.QMessageBox.question(
                    self, 'Replace unsaved changes?',
                    'Loading these settings will discard unsaved changes on all Last.fm.ng tabs.',
                    yes | no, no,
                )
                if answer != yes:
                    return
            with candidate:
                self.load()
                self.advanced_edit.setPlainText(text)
                self._staged_ini = self.advanced_edit.toPlainText(), text
            self.advanced_location_label.setText(
                'Review the settings and click OK to apply them. Cancel keeps the saved settings.'
            )

        def _on_import(self):
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, 'Import Last.fm.ng settings', '', 'INI files (*.ini *.bak);;All files (*)'
            )
            if path:
                try:
                    self._stage_settings(settings.import_user_config(path))
                except Exception as exc:
                    QtWidgets.QMessageBox.warning(self, 'Cannot import settings', str(exc))

        def _on_export(self):
            try:
                text = self._proposed_text()
                path, _ = QtWidgets.QFileDialog.getSaveFileName(
                    self, 'Export settings including any custom API key',
                    'lastfmng.ini', 'INI files (*.ini);;All files (*)'
                )
                if path:
                    settings.export_user_config(path, text)
                    self.advanced_location_label.setText(f'Settings exported to {path}')
            except Exception as exc:
                QtWidgets.QMessageBox.warning(self, 'Cannot export settings', str(exc))

        def _on_restore(self):
            try:
                text = settings.get_user_config_backup()
                if text is None:
                    raise ValueError('No previous settings are available.')
                self._stage_settings(text)
            except Exception as exc:
                QtWidgets.QMessageBox.warning(self, 'Cannot restore settings', str(exc))

        # ------------------------------------------------------------------
        # load / check / save
        # ------------------------------------------------------------------
        def load(self):
            self._is_loaded = False
            self._cat_shown = None
            self._refresh_categories()
            self.api_key_edit.setText(settings.LASTFM_KEY)
            self.split_artists_cb.setChecked(settings.ENABLE_SPLIT_ARTISTS)
            self.mbid_cb.setChecked(settings.ENABLE_MBID_LOOKUP)
            self.ignore_feat_cb.setChecked(settings.ENABLE_IGNORE_FEAT_ARTISTS)
            self.soundtrack_cb.setChecked(
                bool(settings.get_config('global', 'soundtrack_is_no_genre', 'boolean'))
            )
            self.default_unknown_edit.setText(settings.DEFAULT_UNKNOWN)
            self._set_spin_value(self.min_score_spin, settings.MIN_SCORE, 100)

            default_mode = (
                settings.get_config('category-defaults', 'mode') or 'replace'
            ).strip().lower()
            idx = self.mode_combo.findText(default_mode)
            if idx >= 0:
                self.mode_combo.setCurrentIndex(idx)

            self.cache_enabled_cb.setChecked(settings.CACHE_ENABLED)
            self.offline_cb.setChecked(settings.OFFLINE)
            self._set_spin_value(self.cache_ttl_spin, settings.CACHE_TTL_DAYS, 3650)
            self._set_spin_value(self.cache_empty_ttl_spin, settings.CACHE_TTL_DAYS_EMPTY, 3650)

            by_name = {c.name: c.is_enabled for c in settings.CATEGORIES}
            for name, cb in self._category_boxes.items():
                cb.setChecked(bool(by_name.get(name, False)))
            self._update_cache_status()

            # category editor
            self._cat_initial = {c.name: category_state(c) for c in settings.CATEGORIES}
            self._cat_state = {
                name: dict(state) for name, state in self._cat_initial.items()
            }
            self._show_category(self.cat_combo.currentText())

            # unused tags
            self._unused_remove = set()
            self._unused_ignore = set()
            self._unused_clear = False
            self.collect_unused_cb.setChecked(settings.ENABLE_COLLECT_UNUSED)
            self.unused_target_combo.clear()
            self.unused_target_combo.addItems([
                c.name for c in settings.CATEGORIES if not c.regexp
            ])
            genre = self.unused_target_combo.findText('genre')
            if genre >= 0:
                self.unused_target_combo.setCurrentIndex(genre)
            self._load_unused()

            # preview
            self._preview_tagger = None
            self.preview_btn.setEnabled(True)
            self.preview_tree.clear()
            self.preview_status_label.clear()
            self._load_preview_sources()

            # advanced
            self._staged_ini = None
            self._advanced_initial = settings.get_user_config_text()
            self.advanced_edit.setPlainText(self._advanced_initial)
            # the editor normalises line ends: compare against what it holds
            self._advanced_initial = self.advanced_edit.toPlainText()
            self.advanced_location_label.setText(
                f'Saved in: {settings.user_store_description()}'
            )
            try:
                self.restore_btn.setEnabled(settings.get_user_config_backup() is not None)
            except OSError as exc:
                self.restore_btn.setEnabled(False)
                self.advanced_location_label.setText(f'Cannot read backup: {exc}')
            self._general_initial = self._general_values()
            from . import tools_ui
            tools_ui.load(self)
            self._is_loaded = True

        def _general_values(self):
            return build_config_updates(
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
                split_artist_credits=self.split_artists_cb.isChecked(),
                lookup_by_mbid=self.mbid_cb.isChecked(),
                cache_ttl_days_empty=self.cache_empty_ttl_spin.value(),
                collect_unused=self.collect_unused_cb.isChecked(),
                offline=self.offline_cb.isChecked(),
            )

        def _collect_updates(self):
            """Only widgets changed since load may override the Advanced draft."""
            from . import tools_ui
            general = {}
            for section, fields in self._general_values().items():
                initial = self._general_initial.get(section, {})
                for key, value in fields.items():
                    if initial.get(key) != value:
                        general.setdefault(section, {})[key] = value
            return merge_updates(general, self._category_updates(), tools_ui.updates(self))

        def check(self):
            if not self._is_loaded:
                return
            updates, text = self._collect_updates(), self._changed_advanced_text()
            if not updates and text is None:
                return
            error = settings.check_user_config(updates, user_text=text)
            if error and OptionsCheckError is not None:
                raise OptionsCheckError(
                    'Last.fm.ng', f'These settings would not work:\n\n{error}'
                )

        def save(self):
            if not self._is_loaded:
                return
            updates = self._collect_updates()
            text = self._changed_advanced_text()
            if not updates and text is None:
                self._apply_unused_changes()
                return
            error = settings.check_user_config(updates, user_text=text)
            if error:
                log.error('Not saving unusable Last.fm.ng settings: %s', error)
                return
            try:
                settings.save_user_config(updates, user_text=text)
                self._apply_unused_changes()
            except Exception as exc:
                log.error('Failed to save Last.fm.ng configuration: %s', exc)
                if OptionsCheckError is not None:
                    raise OptionsCheckError('Last.fm.ng', f'Cannot save settings:\n\n{exc}') from exc
                raise
            self.load()
else:
    LastFMOptionsPage = None

__all__ = [
    'LastFMOptionsPage',
    'build_category_updates',
    'build_config_updates',
    'category_state',
    'ensure_user_config_file',
    'format_tag_list',
    'preview_rows',
]
