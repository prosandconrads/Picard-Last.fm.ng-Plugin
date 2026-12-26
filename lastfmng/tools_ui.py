"""Options tabs for manual corrections, lookup diagnostics and batch results."""
import csv
import json

from . import overrides, plugin, reports, settings
from .compat import import_qt

QtCore, QtWidgets = import_qt('QtCore', 'QtWidgets')
W = QtWidgets


def _paragraph(text):
    label = W.QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(getattr(QtCore.Qt, 'TextFormat', QtCore.Qt).PlainText)
    return label


def _button(layout, title, slot):
    button = W.QPushButton(title)
    button.setAutoDefault(False)
    button.clicked.connect(lambda _checked=False: slot())
    layout.addWidget(button)
    return button


def _tree(layout, headings):
    tree = W.QTreeWidget()
    tree.setHeaderLabels(headings)
    tree.setRootIsDecorated(False)
    tree.setAlternatingRowColors(True)
    tree.setUniformRowHeights(True)
    layout.addWidget(tree, 1)
    return tree


def _tab(page, title):
    widget = W.QWidget()
    layout = W.QVBoxLayout(widget)
    page.tabs.addTab(widget, title)
    return layout


def install(page):
    rules = _tab(page, 'Overrides')
    rules.addWidget(_paragraph(
        'Set category values for a specific artist or release. Album rules take priority. '
        'The category’s write mode and limit still apply. Preview includes unsaved rules.'
    ))
    page.rules_tree = _tree(rules, ['Artist', 'Album', 'Category', 'Values'])
    buttons = W.QHBoxLayout()
    rules.addLayout(buttons)
    _button(buttons, 'Add…', lambda: edit_rule(page))
    edit = _button(buttons, 'Edit…', lambda: edit_rule(page, selected=True))
    remove = _button(buttons, 'Remove', lambda: remove_rule(page))
    buttons.addStretch()

    def select_rule():
        selected = bool(page.rules_tree.selectedItems())
        edit.setEnabled(selected)
        remove.setEnabled(selected)

    page.rules_tree.itemSelectionChanged.connect(select_rule)
    page.rules_tree.itemDoubleClicked.connect(lambda *_: edit_rule(page, selected=True))
    select_rule()

    batch = _tab(page, 'Batch report')
    page.report_summary = _paragraph('')
    batch.addWidget(page.report_summary)
    filters = W.QHBoxLayout()
    batch.addLayout(filters)
    page.report_filter = W.QComboBox()
    page.report_filter.addItems(['All results', 'Failed lookups', 'Missing tags', 'Low confidence'])
    filters.addWidget(page.report_filter)
    page.report_search = W.QLineEdit()
    page.report_search.setPlaceholderText('Filter by artist, track or album')
    filters.addWidget(page.report_search, 1)
    page.report_tree = _tree(batch, [label for _, label in COLUMNS])
    page.report_tree.setSortingEnabled(False)
    batch.addWidget(_paragraph(
        'Newest first, up to 2,000 albums and tracks this session. Low confidence means '
        'a tag outside the limit scored at least 90% as high as the last selected tag.'
    ))
    buttons = W.QHBoxLayout()
    batch.addLayout(buttons)
    _button(buttons, 'Update report', lambda: show_report(page))
    _button(buttons, 'Export CSV…', lambda: export_report(page))
    buttons.addStretch()
    _button(buttons, 'Clear history', lambda: clear_report(page))
    page.report_filter.currentIndexChanged.connect(lambda *_: show_report(page))
    page.report_search.textChanged.connect(lambda *_: show_report(page))

    diagnostics = _tab(page, 'Diagnostics')
    diagnostics.addWidget(_paragraph(
        'Test the key entered on General with one Last.fm artist lookup. '
        'The test bypasses the tag cache and leaves your music unchanged.'
    ))
    buttons = W.QHBoxLayout()
    diagnostics.addLayout(buttons)
    page.test_key_btn = _button(buttons, 'Test API key', lambda: test_connection(page))
    buttons.addStretch()
    page.connection_status = _paragraph('')
    diagnostics.addWidget(page.connection_status)
    page.diagnostic_summary = _paragraph('')
    diagnostics.addWidget(page.diagnostic_summary)
    buttons = W.QHBoxLayout()
    diagnostics.addLayout(buttons)
    _button(buttons, 'Update statistics', lambda: show_stats(page))
    _button(buttons, 'Reset counters', lambda: reset_stats(page))
    buttons.addStretch()
    diagnostics.addStretch()

    def update_tab(*_):
        if page.report_tree.isVisible():
            show_report(page)
        if page.diagnostic_summary.isVisible():
            show_stats(page)

    page.tabs.currentChanged.connect(update_tab)


def load(page):
    page._initial_rules = list(settings.OVERRIDES)
    page._rules = list(page._initial_rules)
    _show_rules(page)
    page.connection_status.clear()
    show_stats(page)
    show_report(page)


def updates(page):
    if page._rules == page._initial_rules:
        return {}
    return {'overrides': {'rules': json.dumps(page._rules, ensure_ascii=False)}}


def _show_rules(page):
    page.rules_tree.clear()
    for rule in page._rules:
        page.rules_tree.addTopLevelItem(W.QTreeWidgetItem([
            rule['artist'], rule['album'] or 'All albums', rule['category'],
            ', '.join(rule['tags']),
        ]))


def remove_rule(page):
    index = page.rules_tree.indexOfTopLevelItem(page.rules_tree.currentItem())
    if index >= 0:
        del page._rules[index]
        _show_rules(page)


def edit_rule(page, selected=False):
    index = page.rules_tree.indexOfTopLevelItem(page.rules_tree.currentItem()) if selected else -1
    if selected and index < 0:
        return
    initial = page._rules[index] if selected else {}
    dialog = W.QDialog(page)
    dialog.setWindowTitle('Edit override' if selected else 'Add override')
    layout = W.QFormLayout(dialog)
    artist = W.QLineEdit(initial.get('artist', ''))
    album = W.QLineEdit(initial.get('album', ''))
    album.setPlaceholderText('Leave blank for an artist rule')
    category = W.QComboBox()
    category.addItems(list(page._cat_state))
    selected_category = initial.get('category', 'genre')
    if category.findText(selected_category) < 0:
        category.addItem(selected_category)
    category.setCurrentText(selected_category)
    tags = W.QPlainTextEdit()
    tags.setPlainText('\n'.join(initial.get('tags', [])))
    tags.setPlaceholderText('Enter one value per line')
    layout.addRow(_paragraph(
        'Enter the exact artist credit. For an album, enter its album artist and title. '
        'Capitalization is ignored when matching names.'
    ))
    layout.addRow('Artist', artist)
    layout.addRow('Album', album)
    layout.addRow('Category', category)
    layout.addRow('Values', tags)
    buttons = W.QDialogButtonBox
    flags = getattr(buttons, 'StandardButton', buttons)
    controls = buttons(flags.Ok | flags.Cancel)
    layout.addRow(controls)

    def accept():
        rule = dict(artist=artist.text(), album=album.text(), category=category.currentText(),
                    tags=[t for t in tags.toPlainText().splitlines() if t.strip()])
        proposed = list(page._rules)
        if selected:
            proposed[index] = rule
        else:
            proposed.append(rule)
        try:
            page._rules = overrides.parse_rules(proposed)
        except ValueError as exc:
            W.QMessageBox.warning(dialog, 'Check override', str(exc))
            return
        _show_rules(page)
        dialog.accept()

    controls.accepted.connect(accept)
    controls.rejected.connect(dialog.reject)
    (getattr(dialog, 'exec', None) or dialog.exec_)()


def show_stats(page):
    stats = plugin.diagnostics_stats()
    page.diagnostic_summary.setText(
        'Session statistics\n\n'
        'Network requests    {network}      Pending    {pending}      Retries    {retries}\n'
        'Cache hits    {cache}      Stale results    {stale}      Offline misses    {offline}\n'
        'Errors    {errors}      Rate limit wait    {cooldown_seconds} s\n\n'
        'Last error    {last_error}'.format(**dict(stats, last_error=stats['last_error'] or 'None'))
    )


def reset_stats(page):
    plugin.reset_diagnostics()
    show_stats(page)


def test_connection(page):
    if page.offline_cb.isChecked() or settings.OFFLINE:
        page.connection_status.setText('Turn off offline mode and save before testing the connection.')
        return
    page.test_key_btn.setEnabled(False)
    page.connection_status.setText('Testing the connection…')

    def finished(success, message):
        try:
            page.test_key_btn.setEnabled(True)
            page.connection_status.setText(('Connected. ' if success else 'Test failed. ') + message)
            show_stats(page)
        except RuntimeError:
            pass  # Picard closed the dialog while the request was in flight.

    plugin.test_api_key(page.api_key_edit.text().strip(), finished, webservice=page._picard_webservice())


COLUMNS = (
    ('time', 'Time'), ('scope', 'Type'), ('artist', 'Artist'), ('title', 'Title'),
    ('errors', 'Lookup errors'), ('missing', 'Missing tags'), ('close', 'Low confidence'),
    ('changed', 'Changed fields'), ('fallback', 'From album'), ('sources', 'Sources'),
    ('album', 'Album'),
)


def show_report(page):
    rows = list(reports.HISTORY)
    view = ('', 'errors', 'missing', 'close')[page.report_filter.currentIndex()]
    search = page.report_search.text().casefold().strip()
    page._report_rows = [
        r for r in rows if (not view or r[view])
        and any(search in r[key].casefold() for key in ('artist', 'album', 'title'))
    ]
    page.report_summary.setText(
        f'Showing {len(page._report_rows)} of {len(rows)} results. '
        f'{sum(bool(r["errors"]) for r in rows)} with lookup errors, '
        f'{sum(bool(r["missing"]) for r in rows)} with missing tags, '
        f'{sum(bool(r["close"]) for r in rows)} with low confidence.'
    )
    page.report_tree.clear()
    for row in page._report_rows:
        values = [row[key] for key, _ in COLUMNS]
        item = W.QTreeWidgetItem(values)
        for index, text in enumerate(values):
            if text:
                item.setToolTip(index, text)
        page.report_tree.addTopLevelItem(item)


def clear_report(page):
    reports.HISTORY.clear()
    show_report(page)


def export_report(page):
    path, _ = W.QFileDialog.getSaveFileName(page, 'Export shown results', 'lastfm-report.csv', 'CSV (*.csv)')
    if not path:
        return

    def cell(text):
        # Spreadsheet readers can interpret artist and title text as formulas.
        return "'" + text if text.lstrip().startswith(('=', '+', '-', '@')) else text

    try:
        with open(path, 'w', newline='', encoding='utf-8-sig') as fh:
            writer = csv.writer(fh)
            writer.writerow([label for _, label in COLUMNS])
            for row in page._report_rows:
                writer.writerow([cell(row[key]) for key, _ in COLUMNS])
    except OSError as exc:
        W.QMessageBox.warning(page, 'Could not export report', str(exc))
