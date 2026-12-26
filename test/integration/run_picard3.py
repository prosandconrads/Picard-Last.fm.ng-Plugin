"""
Run the plugin inside real Picard 3 code.

Usage: python run_picard3.py <picard-source-dir> [--record] [--work DIR]
                             [--screenshots DIR]

``<picard-source-dir>`` is a checkout of https://github.com/metabrainz/picard
at a 3.x release tag, with Picard's requirements installed. The script uses
Picard's own plugin loader, PluginApi, WebService and Album; only the main
window is a mock. Last.fm is replaced by ``lastfm_mock.py`` (``--record``
talks to the real service and updates the fixtures).
"""
import argparse
import logging
import os
from pathlib import Path
import shutil
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

parser = argparse.ArgumentParser()
parser.add_argument('picard_source')
parser.add_argument('--record', action='store_true')
parser.add_argument('--work')
parser.add_argument('--screenshots')
args = parser.parse_args()

work_dir = os.path.abspath(args.work or tempfile.mkdtemp(prefix='lastfmng-picard3-'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
# keep every Picard data directory inside the work dir, and start clean
for name in ('CONFIG', 'CACHE', 'PLUGIN'):
    directory = os.path.join(work_dir, name.lower())
    shutil.rmtree(directory, ignore_errors=True)
    os.makedirs(directory, exist_ok=True)
    os.environ[f'PICARD_{name}_DIR'] = directory

sys.path.insert(0, os.path.abspath(args.picard_source))

from unittest.mock import MagicMock  # noqa: E402

from PyQt6 import QtCore, QtWidgets  # noqa: E402

from lastfm_mock import LastFmMock  # noqa: E402
import scenario  # noqa: E402


class App(QtWidgets.QApplication):
    """Like picard.tagger.Tagger: run functions posted with thread.to_main()."""

    def event(self, event):
        from picard.util.thread import ProxyToMainEvent
        if isinstance(event, ProxyToMainEvent):
            event.run()
            return True
        return super().event(event)


app = App(sys.argv[:1])
# With no main window, closing the first modal dialog must not quit Qt.
app.setQuitOnLastWindowClosed(False)
unhandled = []


def _excepthook(etype, value, tb):
    unhandled.append(value)
    print('  UNHANDLED EXCEPTION IN QT CALLBACK:', flush=True)
    traceback.print_exception(etype, value, tb, file=sys.stdout)


sys.excepthook = _excepthook

from picard import config, log  # noqa: E402

config.setup_config(app, os.path.join(work_dir, 'config', 'Picard.ini'))

from picard.i18n import setup_i18n  # noqa: E402
from picard.options import init_options  # noqa: E402

init_options()
setup_i18n(None, 'C')

# The run must not depend on other services: MusicBrainz and Last.fm are
# replaced below, and Picard does not need to fetch cover art for this.
config.setting['save_images_to_tags'] = False
config.setting['save_images_to_files'] = False

log.set_verbosity(getattr(logging, os.environ.get('HARNESS_LOG', 'ERROR')))
_handler = logging.StreamHandler(sys.stdout)
_handler.setFormatter(logging.Formatter('  [%(levelname).1s] %(message)s'))
log.main_logger.addHandler(_handler)

from picard.album import Album  # noqa: E402
from picard.releasegroup import ReleaseGroup  # noqa: E402
from picard.tagger import Tagger  # noqa: E402
from picard.webservice import WebService, ratecontrol  # noqa: E402
from picard.webservice.api_helpers import MBAPIHelper  # noqa: E402

tagger = MagicMock(spec=Tagger)
tagger.webservice = WebService()
tagger.mb_api = MBAPIHelper(tagger.webservice)
tagger.window = MagicMock()
tagger.window.selected_objects = []
tagger.thread_pool = QtCore.QThreadPool()
tagger.priority_thread_pool = QtCore.QThreadPool()
tagger.albums = {}
tagger.nats = None
tagger.stopping = False
tagger.files = {}
tagger.mbid_redirects = {}
tagger.get_release_group_by_id = lambda rg_id: ReleaseGroup(rg_id)
Tagger.instance = staticmethod(lambda: tagger)


def _get_release_by_id(releaseid, handler, inc=None, **kwargs):
    """Serve MusicBrainz release data from the fixtures."""
    document = scenario.release_json(releaseid)

    def deliver():
        try:
            handler(document, None, None)
        except BaseException:
            traceback.print_exc()

    QtCore.QTimer.singleShot(0, deliver)
    return MagicMock(name='PendingRequest')


tagger.mb_api.get_release_by_id = _get_release_by_id

# the stand-in answers at once: do not wait between requests to it
_set_minimum_delay = ratecontrol.set_minimum_delay
ratecontrol.set_minimum_delay = lambda hostkey, delay: _set_minimum_delay(
    hostkey, 0 if hostkey[0] == '127.0.0.1' and not args.record else delay
)

mock = LastFmMock(record=args.record)
port = mock.start()

plugin_dir = os.path.join(work_dir, 'plugin', 'lastfmng_checkout')
package_dir = scenario.export_plugin(plugin_dir)
scenario.point_plugin_at(package_dir, port)

print(f'=== load the plugin from {plugin_dir}', flush=True)
from picard.extension_points import set_plugin_uuid  # noqa: E402
from picard.plugin3.plugin import Plugin  # noqa: E402

plugin_path = Path(plugin_dir)
plugin = Plugin(plugin_path.parent, plugin_path.name)
try:
    plugin.read_manifest()
    print('  ok    manifest accepted:', plugin.manifest.name(), plugin.manifest.version)
    # what Picard's plugin manager does when the user enables a plugin
    set_plugin_uuid(plugin.uuid, plugin.plugin_id)
    config.setting['plugins3_enabled_plugins'] = [plugin.uuid]
    plugin.load_module()
    plugin.enable(tagger)
    print('  ok    plugin enabled')
except Exception:
    traceback.print_exc(file=sys.stdout)
    print('\nRESULT: FAIL (the plugin does not load)')
    sys.exit(1)


class Env:
    major = 3
    screenshot_dir = args.screenshots

    def __init__(self):
        self.mock = mock
        self.tagger = tagger
        self.package_dir = package_dir

    @staticmethod
    def pump(condition, timeout):
        import time
        deadline = time.time() + timeout
        while not condition() and time.time() < deadline:
            app.processEvents(QtCore.QEventLoop.ProcessEventsFlag.AllEvents, 50)
            time.sleep(0.002)
        return condition()

    @staticmethod
    def new_album(mbid):
        album = Album(mbid)
        album.ui_item = None
        tagger.albums[mbid] = album
        return album

    @staticmethod
    def options_pages():
        from picard.extension_points.options_pages import ext_point_options_pages
        return [page for page in ext_point_options_pages
                if getattr(page, 'TITLE', '') == 'Last.fm.ng']

    @staticmethod
    def actions(kind):
        from picard.extension_points import item_actions
        return list(getattr(item_actions, f'ext_point_{kind}_actions'))

    @staticmethod
    def script_function_names():
        from picard.extension_points.script_functions import ext_point_script_functions
        return {name for name, _function in ext_point_script_functions}

    @staticmethod
    def plugin_module(name):
        suffix = f'.lastfmng.{name}'
        return [module for key, module in sys.modules.items() if key.endswith(suffix)][0]

    @staticmethod
    def picard_config_text():
        from picard.config import get_config
        return get_config().value(f'plugin.{plugin.uuid}/user_config') or ''


problems = scenario.Scenario(Env()).run()
mock.stop()
if unhandled:
    problems.append(f'{len(unhandled)} unhandled exceptions')
print('\nRESULT:', 'PASS' if not problems else f'FAIL {problems}')
sys.exit(1 if problems else 0)
