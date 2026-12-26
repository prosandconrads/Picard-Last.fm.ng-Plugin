# Picard Last.fm.ng Plugin

## About

Picard Last.fm.ng is not exactly a rewrite of the other popular last.fm
plugins for MusicBrainz Picard. It was developed as an alternative and with
slightly different design goals.

Initial motivation was more flexible configuration and more predictable
outcomes. It also used the Last.fm API v2.0 from the start.

It might work for you as a drop-in replacement and a lot is possible with
simple configuration changes, but there are as many naming and tagging
schemes as there are music lovers.

Thanks go out to contributors of the original and plus last.fm plugins!
They were invaluable as a starting point.


### Features

 - Last.fm API v2.0 support (JSON with XML fallback)
 - Supports MusicBrainz Picard 2.x (2.0–2.13) and Picard 3.x (Plugin API v3 via `MANIFEST.toml`)
 - Uses both Picard API calls for per-album and per-track Last.fm tags
 - Special `albumgrouping` and `albumgenre` variables for consistent per-album tagging and naming
 - Picard Options page (**Options → Plugins → Last.fm.ng**) with live config reload, plus comprehensive INI-file configuration
 - Per-category tag writing modes (`replace`, `append`, `fill_empty`) and per-category `default_unknown` (leave empty to keep metatags unset)
 - Configurable album/track weights, minimum tag score, wildcard searchlist matching (`*`/`?`), global/per-category tag exclusions, and custom user-defined `[category-*]` sections
 - Persistent SQLite disk cache with configurable TTL to speed up re-tagging; items Last.fm had no tags for are retried after a day
 - Save tags as multiple tags or combined into a string
 - Every credited artist is looked up on their own ("A & B" as A and as B), by MusicBrainz ID first and by name second; featured artists can be ignored
 - Tracks without tags of their own in a category get the album's
 - A category editor, a preview that explains where each tag ended up, and a list of the Last.fm tags your categories miss, all in the options page
 - In-place refresh of albums, selected tracks, standalone recordings or just artist lookups
 - Offline mode, connection diagnostics and automatic fallback to cached answers
 - Artist and album overrides, a before-and-after preview, a batch report and settings backups

Please see the "How it works" section for a better understanding on what
the plugin does.


### FAQ

It's ok to ask questions using github issues, but please check if your
question was already answered before. They are usually labeled with "faq":

https://github.com/fdemmer/Picard-Last.fm.ng-Plugin/issues?utf8=%E2%9C%93&q=is%3Aissue+label%3Afaq+


## Install

### Picard 3

Picard 3 installs plugins straight from their git repository:

1. Open "Options" → "Plugins" and choose "Install Plugin" → "Install from URL".
2. Enter the URL of this repository
   (``https://github.com/prosandconrads/Picard-Last.fm.ng-Plugin``) and confirm.
3. Enable the plugin.

The same from a terminal:

    picard-cli plugins install https://github.com/prosandconrads/Picard-Last.fm.ng-Plugin

Picard reads ``MANIFEST.toml`` and ``__init__.py`` from the top level of the
repository; the plugin code itself is in the ``lastfmng`` folder. Updating is
done from the same "Plugins" page.

On Picard 3 your settings are kept in Picard's own configuration, not in the
plugin folder, so they survive updating, uninstalling and reinstalling the
plugin (unless you tell Picard to remove the plugin's settings as well).

### Picard 2

1. Download [this fork's source archive][0].

2. Extract the "lastfmng" directory in the archive to your user's plugin
   directory.

   To find it use the "Open plugin folder" button in the "Plugins"
   section of Picard's "Options" dialog:
   ![Open plugin folder](img/options_plugin_folder.png)

   Depending on your setup it could be:

   - Windows: ``%APPDATA%\MusicBrainz\Picard\plugins``
   - Linux/MacOS: ``~/.config/MusicBrainz/Picard/plugins``

3. Start or restart Picard to load the plugin and enable it in the "Plugins"
   section of Picard's "Options" dialog.

***
**NOTE**

Do not just put all the files contained inside the "lastfmng" directory
there, *put the whole directory there*!

e.g.: ``~/.config/MusicBrainz/Picard/plugins/lastfmng/...``
***

### Updating (Picard 2)

It is recommended to back up your ``config.ini`` and delete the existing
"lastfmng" directory before extracting a new version to the "plugins" directory.

Then copy the configuration file back in place.

Sorry for the inconvenience.


## Configuration

Everything can be set in Picard under **Options → Plugins → Last.fm.ng**:

- **General**: API key, how artists are looked up, the fallback string, the
  minimum tag score, what happens to existing tags, the disk cache and which
  categories are enabled.
- **Categories**: per category the number of tags, the minimum share of the
  best tag (``threshold``), the tags written for tracks and albums, the
  separator, sorting and title case, whether tracks fall back to the album's
  tags, plus tags to accept in addition to the built-in list and tags to
  exclude.
- **Unused tags**: the Last.fm tags that were found while tagging but are on
  no category's list, most used first. Select some and add them to a
  category, or ignore them for good. Collecting them is off by default.
- **Preview** compares the current metadata with the proposed values, including
  unsaved changes, overrides, album fallback and the selected write mode.
  Select a loaded album or track, or enter a name and title to start with
  blank metadata. Preview leaves the selected item unchanged.
- **Overrides** lets you supply exact category values for an artist or album.
- **Batch report** lists the latest 2,000 album and track results in this
  session. Filter by artist, title, missing tags, lookup errors or low
  confidence. **Export CSV** saves just the visible results. A low-confidence
  flag means that a candidate outside the category limit scored at least 90%
  as much as the last selected tag. The flag does not change any values.
- **Diagnostics** tests the API key currently entered on General, shows request
  and cache counts, and reports errors and rate-limit delays. The test makes
  one real artist lookup when online.
- **Advanced** lets you edit the INI text and import, export or restore
  your configuration.

### Backups and portability

Saving changes keeps one previous copy in Picard's configuration on Picard 3
or in `config.ini.bak` next to `config.ini` on Picard 2. Import and Restore
load a draft across the tabs. Review it, then choose **OK** to save or
**Cancel** to discard. Export saves your current overrides, including a
custom API key if you entered one. Keep exported settings and backups private.
The cache, ignored tags and batch history are separate from these settings.

The options page only writes the settings you actually change and leaves the
rest, including your comments, as it is. Settings that would not work (a
typo in a number, a broken pattern) are refused with a message instead of
being saved.

### Where the settings are

The provided ``defaults.ini`` contains all available settings (including
`[weights]`, `[category-*]`, `[searchlist]` and `[translations]`). Do not
edit it: it is replaced with every update. Your own settings only need to
contain what you want to change.

- **Picard 3** keeps them in Picard's configuration. Edit them on the
  Advanced tab.
- **Picard 2** keeps them in ``config.ini`` next to ``defaults.ini`` in the
  plugin's ``lastfmng`` folder. Edit them on the Advanced tab or in the file
  ("Open config.ini" creates and opens it).

A ``config.ini`` in the plugin folder is read on Picard 3 as well, before the
settings from Picard's configuration, but Picard deletes it when the plugin
is uninstalled.

Changes to ``[translations]``, ``min_score`` or the searchlists apply to tags
that are already in the disk cache as well; the cache stores the tags as
Last.fm returned them.

### Adding tags and categories

To accept more tags in a category without replacing its built-in list, add
them on the Categories tab, or by hand:

    [searchlist-extra]
    genre = phonk, hyperpop

A ``[searchlist]`` entry replaces the built-in list of that category as a
whole. You can also add custom categories by defining a new
`[category-<name>]` section together with a matching entry in `[searchlist]`
(or a `regexp` option). Searchlists and `exclude` lists support `*` and `?`
wildcards.

**If you edit ``config.ini`` in an editor, save it in UTF-8 encoding!**

### Artist and album overrides

On **Overrides**, click **Add**, enter the artist credit and select a category.
Enter one value per line. Leave Album blank to match an artist across albums.
For a release-specific rule use the album artist and album title. That rule
applies to the album and its tracks, taking priority over the artist rule
for the same category. Matching ignores case and repeated spaces.

Overrides bypass score and searchlist filtering and preserve the spelling you
entered. Enabled categories, write modes, sorting, limits and separators still
apply. Check the result on **Preview** before saving. The equivalent Advanced
setting for a release looks like this.

    [overrides]
    rules = [{"artist":"Example Artist","album":"Example Album","category":"genre","tags":["Dream Pop","Shoegaze"]}]

### Refreshing tags

Answers from Last.fm are cached for 14 days (``cache_ttl_days``); albums,
tracks and artists Last.fm had no tags for are asked for again after one day
(``cache_ttl_days_empty``), because new releases gain tags over time.

Select an album or individual tracks and choose **Plugins → Refresh Last.fm
tags** from the context menu. Selecting an album includes all its tracks.
Selecting tracks updates only those tracks. Refresh also works for standalone
recordings. The plugin updates its own fields in place and leaves manual
edits to linked files alone. Picard still controls saving files to disk.

Choose **Refresh selected Last.fm tags…** to restrict which categories
are written. **Refresh only artist lookups** requests fresh artist scores
and reuses available cached album and track results.

### Offline mode and service failures

Turn on offline mode in **General** or set `offline = True` in `[global]`.
The plugin then uses cached results without contacting Last.fm, including
during manual refresh. The setting affects this plugin only.

After a short-lived connection failure, the plugin retries once. A rate
limit pauses new requests for 30 seconds. Positive cached answers can be used
for up to 30 days after they expire when a fresh answer is unavailable.
The preview and batch report flag incomplete results. An incomplete lookup
keeps existing fields and leaves unmatched fields blank. A successful empty
answer still follows your configured fallback rules.


### Naming rules

This plugin is supposed to be used with the following naming rules:

    $rreplace(%subdirectory%/$if2(%albumgrouping%,Unknown)/$if2(%albumartist%,%artist%) - $if($if2(%originalyear%,%originaldate%,%date%),$left($if2(%originalyear%,%originaldate%,%date%),4),0000) - $replace(%album%,...,…)/$replace(%album%,...,…) - $if($ne(1,%totaldiscs%),%discnumber%,)$num(%tracknumber%,2) - %artist% - %title%,[*|:"<>?],~)

It builds a basic directory structure using the ``%subdirectory%`` and
``%albumgrouping%`` variables. The ``%albumgrouping%`` is configured to only
one last.fm-tag by default and guaranteed to be consistent per album.

Set this script, to generate the ``%subdirectory%``:

```
$set(subdirectory,Archive Albums)
$if($in(%releasetype%,soundtrack),
    $set(subdirectory,Archive Soundtracks)
    $set(genre,Soundtrack)
)
$if($in(%releasetype%,compilation),
    $if($eq(%albumartist%,Various Artists),
        $set(subdirectory,Archive Compilations))
)
```

It puts all albums, that look like soundtracks or compilations in a different
top-level directory, than "normal" albums. Also, it adds a tag called
"Soundtrack" to the "genre" metatag of all tracks that are soundtracks.


### Last.fm API

The plugin should work out of the box with the shipped API key.

However, please use your own Last.fm API key and set it using ``lastfm_key``.
You don't need to change ``lastfm_host`` or ``lastfm_port``, but by setting
``lastfm_port`` to ``443`` https will be used.

If you want you can put the Last.fm related settings in an extra file called
``lastfm.ini``.


## How it works

The basic concept is this:

1. Download _last.fm-tags_ for the album, the artist of the album (if there
   is one) or each artist of each track and each track.
   A "last.fm-tag" is just words users have assigned; it can be anything like
   "my favourite", "heard last night", "sucks" or terms we are more interested
   in like "classic", "80s" or "death metal".
2. This step filters and separate all the last.fm-tags into categories
   (like "grouping", "genre", "mood", "country", ...)
3. Then sort the last.fm-tag by popularity in each category.
   Last.fm provides a numeric popularity _score_ for each tag.
4. Assign the most popular last.fm-tag in each category to a variable,
   that can be used in a script, naming rule or by Picard directly to
   assign to a metatag of a file (e.g. the "genre" id3 tag).


### Step 1

Last.fm provides "tags" for artists, albums and tracks.

This plugin is triggered via two Picard plugin API calls:

- ``register_track_metadata_processor``
- ``register_album_metadata_processor``

So the collection of last.fm-tags also happens in two steps: once for the
album and for each track.

- In the per-track call for each track the last.fm-tags for the track's
  artists and the track itself is fetched from last.fm.

- In the per-album call the last.fm-tags for album title is fetched.
  To cover both compilations and single artist albums, all artists appearing
  on any track of the album are looked up. In addition, all last.fm-tags of the
  tracks are considered again.

  In other words: the tags of each track count towards the tagging of the
  album.

Data fetched from last.fm is cached to avoid redundant API requests.

#### How things are looked up

- **Artists**: every artist credited by MusicBrainz is looked up on their
  own. A track by "Tim Roth and Amanda Plummer" gets the tags of both people
  instead of those of an artist of that name, who does not exist on Last.fm.
  Together the artists of one track count like a single artist. Set
  ``split_artist_credits = False`` to look up the credit as one name, and
  ``ignore_feat_artists = True`` to leave out artists behind a "feat.".

  Artists are asked for by MusicBrainz ID first, which finds them when
  Last.fm knows them under another name than MusicBrainz, and by name if the
  ID finds nothing (``lookup_by_mbid``). Note that Last.fm keeps one page per
  artist *name*: different artists sharing a name still share their tags.

- **Tracks and albums** are looked up by title and artist name; Last.fm does
  not answer tag requests for them by MusicBrainz ID. If the complete artist
  credit finds nothing, the first credited artist is tried.

- MusicBrainz prefers typographic punctuation (``’``, ``‐``, ``…``), Last.fm
  mostly has the plain forms, so names are sent with ``'``, ``-`` and
  ``...``. "Sweet Child o’ Mine" has no tags on Last.fm, "Sweet Child o'
  Mine" does.


### Step 2

The plugin sorts Last.fm tags into these built-in categories and any
custom categories you define.

 - grouping
 - genre
 - mood
 - occasion
 - category
 - country
 - city
 - decade
 - year

#### Searchlists

For the categories grouping, genre, mood, occasion, category, country and city
so called searchlists are used to find valid terms in the downloaded "tags".

Customize the lists in the ``[searchlist]`` section of the config file to add
or remove valid terms.

Translations of common tag variations are set in the ``[translations]``
section. The first value is replaced with the second one.

**Make sure you add your translation to the searchlist or it will not be used!**


#### Category configuration

For each category there is a section in the config file.

To disable using a specific category set ``enabled`` to False. You will not
get any data for that category/metatag then.

When scores tie, alphabetical order breaks the tie before the limit is applied.

Setting ``sort`` to True will sort the "tags" alphabetically *after* the ones
with the highest popularity have been determined. Set this to False to keep
the one with the highest popularity in front (from left to right)!

Using ``titlecase`` you can switch fixing the case of last.fm-tags off and on.
The ``separator`` is used to combine more than one toptag into a metatag
string and in case not a single toptag was found for a category the value of
``default_unknown`` is set.


### Step 3

Popularity of a last.fm-tag is based on the score received from last.fm.
A higher score indicates a more popular tag. We do not get absolute numbers.

Also, since last.fm tagging is crowd-sourced the quality varies greatly.
It is also possible that different artists share the same name, so you might
get tags that were actually meant for someone else under that name.

People could have also completely different opinions about genres and simply
tag music "wrong".

Nevertheless the plugin works with what it gets.

#### last.fm-tag score processing

Weight parameters are the multipliers applied to the last.fm-tag's score.

- For per-track tagging the plugin puts an emphasis on variation and detail.
  The assumption is, that the last.fm-tags put by users on the track are
  describing the song better, than the tags put on the artist of the track.

  - last.fm-tags of the track itself 80%
  - last.fm-tags of a track's artist are weighed by only 20%

- For per-album tagging the plugin aims for consistency over the artist's
  body of work.

  - last.fm-tags from all artists on the album are 55%
  - last.fm-tags from all tracks on the album are 30%
  - last.fm-tags of the album itself are weighed only 15%

  Main reason for the low album weight is to get consistency, to be able to
  use the per-album tagging comfortably in a directory/naming schema -- to
  keep all albums of an artists grouped together.

  Another anecdotal reasoning for low weight of the album:

    New releases are often tagged very little and more "wrong", than later when
    more people have tagged the album and the opinions are "evened out". By
    reducing the weight of the album tag scores, that "wrongfulness" is reduced
    and covered up by the usually more established, reliable artist tags.

  Note about "all artists on the album":

    When an album features 10 tracks, of which 9 are from the same artist and
    there is a single guest on the record, the guest artist's score does of
    course _not_ count the same as the guy singing on 9 tracks!

    In this example the artist tags are already multiplied by 9 for the one
    guy and ony 1 for the other before going into the weighing process.

    For example:
    Just because "Disorder" on Slayer's "Soundtrack of the Apocalypse" is
    featuring Ice-T, you won't get any "hip-hop" in the albumgenre.

    If you know a better example for an "album with unusual guest star" let
    me know ;)

Configure weights in `[weights]`. Set a source's weight to zero to skip
its lookups and exclude it from that calculation.


### Step 4

Finally, the sorted and weighed last.fm-tags are ranked by resulting score in
their category-buckets and limited to only the top results(s)
(see ``limit`` parameter in ``config.ini``).

The result of each category is then put into a variable Picard can use.
(see ``metatag-album`` and ``metatag-track`` in ``config.ini``)

You can change the variable names in the configuration file, but keep in mind,
that Picard maps certain variable names to metatags it writes to files:

  https://picard.musicbrainz.org/docs/tags/

The ``metatag_album`` parameter is used for the result of the per-album
tagging.

A track that ends up without any tag in a category gets the album's value
for that category instead of the ``default_unknown`` text: a track nobody
tagged with a mood still gets the mood of its album. Set
``album_fallback = False`` for a category (or in ``[category-defaults]``) to
switch that off.


### Differences to Last.fm.Plus

When using translations, the score of both last.fm-tags are summarized, rather
"the greater wins, the lesser is dropped".

Years and decades use a regular expression to find valid values. With decades,
both "00s" and "2000s" are valid. This can be easily customized using the
LFM_DECADE and LFM_YEAR variables.

The minimum Last.fm score defaults to 1. Change `min_score` in `[global]`
to adjust it.

The "year" metatag is disabled for now.

Last.fm.Plus only uses the per-track trigger.


## Development

The unit tests need nothing but Python:

    python -m unittest discover -s test

They replace Picard and Qt with small stand-ins, so they cannot tell whether
the plugin works inside Picard. That is what ``test/integration`` is for: it
loads the plugin with Picard's own plugin loader, web service and album
objects (only the main window is a mock), loads albums, and uses the options
page and the context menu action. It needs a checkout of Picard and its
requirements:

    git clone --depth 1 --branch release-3.0.6 https://github.com/metabrainz/picard
    pip install -r picard/requirements.txt
    python test/integration/run_picard3.py picard

``run_picard2.py`` does the same for a 2.x checkout. Both run in CI.

Last.fm is replaced by recorded answers (``test/integration/fixtures``), so
the runs are repeatable and do not depend on the service. After a change to
what the plugin asks Last.fm, record them again with ``--record``, which
talks to the real API and stores what comes back.


## Disclaimer

Even though this code has been in use by many people for years things can go
wrong. If they do, please open an issue and maybe we can fix it.

Motivational bitcoin welcome: bc1qe0hs8h7wv200la0tdymlj3rgh0yqe040p2v4c6


[0]: https://github.com/prosandconrads/Picard-Last.fm.ng-Plugin/archive/refs/heads/master.zip
