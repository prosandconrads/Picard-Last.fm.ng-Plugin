"""
Run the plugin inside real Picard 2 code.

Usage: python run_picard2.py <picard-source-dir> [--record] [--work DIR]
                             [--screenshots DIR]

``<picard-source-dir>`` is a checkout of https://github.com/metabrainz/picard
at a 2.x release tag, with Picard's requirements installed. The script uses
Picard's own PluginManager, WebService and Album; only the main window is a
mock. Last.fm is replaced by ``lastfm_mock.py`` (``--record`` talks to the
real service and updates the fixtures).
"""
import argparse
import faulthandler
import logging
import os
import shutil
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# exit code when the run got stuck, so the caller can tell it from a failure
STUCK = 3

parser = argparse.ArgumentParser()
parser.add_argument('picard_source')
parser.add_argument('--record', action='store_true')
parser.add_argument('--work')
parser.add_argument('--screenshots')
args = parser.parse_args()


def _watchdog(seconds, what):
    import threading

    def bark():
        print(f'\nRESULT: STUCK ({what} took more than {seconds:.0f}s)', flush=True)
        faulthandler.dump_traceback(file=sys.stdout)
        os._exit(STUCK)

    timer = threading.Timer(seconds, bark)
    timer.daemon = True
    timer.start()
    return timer


# Creating a headless PyQt5 application occasionally never returns (seen on
# Windows). Give up quickly then, so the caller can simply try again.
_startup = _watchdog(float(os.environ.get('HARNESS_STARTUP_LIMIT', '30')), 'starting Qt')

work_dir = os.path.abspath(args.work or tempfile.mkdtemp(prefix='lastfmng-picard2-'))
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.abspath(args.picard_source))

from unittest.mock import MagicMock  # noqa: E402

from PyQt5 import QtCore, QtWidgets  # noqa: E402

from lastfm_mock import LastFmMock  # noqa: E402
import scenario  # noqa: E402

app = QtWidgets.QApplication(sys.argv[:1])
app.setQuitOnLastWindowClosed(False)
_startup.cancel()
_watchdog(float(os.environ.get('HARNESS_TIME_LIMIT', '300')), 'the run')
unhandled = []


def _excepthook(etype, value, tb):
    # Picard installs its own excepthook; without one PyQt5 aborts the process
    unhandled.append(value)
    print('  UNHANDLED EXCEPTION IN QT CALLBACK:', flush=True)
    traceback.print_exception(etype, value, tb, file=sys.stdout)


sys.excepthook = _excepthook

# keep every Picard data directory inside the work dir, and start clean
from picard.const import appdirs  # noqa: E402

for name in ('config', 'cache', 'plugin'):
    directory = os.path.join(work_dir, name)
    shutil.rmtree(directory, ignore_errors=True)
    os.makedirs(directory, exist_ok=True)
    setattr(appdirs, f'{name}_folder', lambda directory=directory: directory)

import picard.const  # noqa: E402

plugins_dir = os.path.join(work_dir, 'plugin')
picard.const.USER_PLUGIN_DIR = plugins_dir

from picard import config, log  # noqa: E402

config.setup_config(app, os.path.join(work_dir, 'config', 'Picard.ini'))

from picard.i18n import setup_gettext  # noqa: E402

setup_gettext(None, 'C')

import picard.ui.options.dialog  # noqa: E402,F401  (registers all option defaults)
import picard.tagger  # noqa: E402,F401

# The run must not depend on other services: MusicBrainz and Last.fm are
# replaced below, and Picard does not need to fetch cover art for this.
config.setting['save_images_to_tags'] = False
config.setting['save_images_to_files'] = False

log.set_level(getattr(logging, os.environ.get('HARNESS_LOG', 'ERROR')))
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
tagger.albums = {}
tagger.stopping = False
tagger.files = {}
tagger.mbid_redirects = {}
tagger.get_release_group_by_id = lambda rg_id: ReleaseGroup(rg_id)
QtCore.QObject.tagger = tagger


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

# Picard 2 users copy the "lastfmng" folder into their plugins directory
checkout = os.path.join(work_dir, 'checkout')
shutil.move(scenario.export_plugin(checkout), os.path.join(plugins_dir, 'lastfmng'))
package_dir = os.path.join(plugins_dir, 'lastfmng')
scenario.point_plugin_at(package_dir, port)

print(f'=== load the plugin from {plugins_dir}', flush=True)
from picard.pluginmanager import PluginManager  # noqa: E402

manager = PluginManager(plugins_directory=plugins_dir)
errors = []
manager.plugin_errored.connect(lambda name, error, *rest: errors.append((name, error)))
manager.load_plugins_from_directory(plugins_dir)
loaded = [(p.module_name, p.version.to_string(short=True), p.compatible) for p in manager.plugins]
print('  loaded plugins:', loaded, 'errors:', errors)
if not any(name == 'lastfmng' and compatible for name, _version, compatible in loaded):
    print('\nRESULT: FAIL (the plugin does not load)')
    sys.exit(1)
config.setting['enabled_plugins'] = ['lastfmng']


class Env:
    major = 2
    screenshot_dir = args.screenshots

    def __init__(self):
        self.mock = mock
        self.tagger = tagger
        self.package_dir = package_dir

    @staticmethod
    def pump(condition, timeout):
        deadline = time.time() + timeout
        while not condition() and time.time() < deadline:
            app.processEvents(QtCore.QEventLoop.AllEvents, 50)
            time.sleep(0.002)
        return condition()

    @staticmethod
    def new_album(mbid):
        album = Album(mbid)
        album.item = MagicMock()
        tagger.albums[mbid] = album
        return album

    @staticmethod
    def options_pages():
        from picard.ui.options import _pages
        return [page for page in _pages if getattr(page, 'TITLE', '') == 'Last.fm.ng']

    @staticmethod
    def actions(kind):
        from picard.ui import itemviews
        return list(getattr(itemviews, f'_{kind}_actions'))

    @staticmethod
    def script_function_names():
        from picard.script import ScriptParser
        return {name for name, _function in ScriptParser._function_registry}

    @staticmethod
    def plugin_module(name):
        return sys.modules[f'picard.plugins.lastfmng.{name}']

    @staticmethod
    def picard_config_text():
        return ''


problems = scenario.Scenario(Env()).run()
mock.stop()
if unhandled:
    problems.append(f'{len(unhandled)} unhandled exceptions')
print('\nRESULT:', 'PASS' if not problems else f'FAIL {problems}', flush=True)
# skip interpreter teardown: PyQt5 can crash while destroying Picard's objects
sys.stdout.flush()
os._exit(1 if problems else 0)
