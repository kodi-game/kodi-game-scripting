# Copyright (C) 2016-2018 Christian Fetzer
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License along
# with this program; if not, write to the Free Software Foundation, Inc.,
# 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA.

""" Process Kodi Game addons and unify project files """

import argparse
import collections
import datetime
import os
import multiprocessing
import re
import shutil
import subprocess
import sys

from . import utils
from .addon_strings import (StringTable, carry_translations, read_strings,
                            retire_translations, write_translations)
from .config import ADDONS, GITHUB_ADDON_PREFIX, GITHUB_ORGANIZATION
from .git_access import GitHubOrg, GitHubRepo, GitRepo
from .libretro_ctypes import LibretroWrapper
from .template_processor import TemplateProcessor
from .libretro_super import LibretroSuper
from .versions import AddonVersion

# The newest version tags checked for one the core's commit contains
MAX_VERSION_TAGS = 20

COMMIT_MSG = "Updated by kodi-game-scripting\n\n" \
             "https://github.com/kodi-game/kodi-game-scripting/"

KODI_VALUE_LABELS = {
    'disabled': 13106,
    'enabled': 305,
    'none': 231,
    'auto': 16316,
    'default': 571,
    'off': 351,
    'on': 16041,
    'no': 106,
    'yes': 107,
    'true': 20122,
    'false': 20424,
    'always': 34122,
    'never': 34123,
}


# Kodi applies its own deadzone to the sticks, so a core's would add to it. A
# trigger threshold is a deadzone too, and deadzones are left to the frontend.
DEADZONE_OPTION = re.compile(r'dead_?zone|trigger_?threshold', re.IGNORECASE)
ZERO_VALUE = re.compile(r'0+(\.0+)?%?')

# Values a core offers for frontends that pace it by its frame rate rather than
# by blocking on its audio, as Kodi does
PACING_DEFAULTS = {
    'reicast_threaded_rendering': 'disabled',  # Flycast
    'reicast_vblank_pacing': 'enabled',  # Flycast
}


def main():
    """ Process Kodi Game addons and unify project files """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--game-addons-dir', dest='working_directory',
                        type=str, required=True,
                        help="Directory where the game addons reside")
    parser.add_argument('--compile', action='store_true',
                        help="Compile libretro cores and read system info")
    parser.add_argument('--buildtype', default='Release',
                        type=str, choices=['Debug', 'Release'],
                        help="Specify build type")
    parser.add_argument('--kodi-source-dir', dest='kodi_directory',
                        type=str,
                        help="Kodi's source directory")
    parser.add_argument('--git', action="store_true",
                        help="Clone / reset libretro cores from GitHub")
    parser.add_argument('--git-noclean', action="store_true",
                        help="Keep existing commits (rebase and squash)")
    parser.add_argument('--filter', type=str, default='',
                        help="Filter games (e.g. nes)")
    parser.add_argument('--push-branch', type=str,
                        help="To which branch to push to GitHub")
    parser.add_argument('--push-limit', type=int,
                        help="Limit repos that are pushed to GitHub")
    parser.add_argument('--push-description', action='store_true',
                        help="Push addon descriptions")
    parser.add_argument('--clean-description', action='store_true',
                        help="Clean existing addon descriptions")

    args = parser.parse_args()
    args.working_directory = os.path.abspath(args.working_directory)

    LibretroSuper(args.working_directory).fetch_and_reset()
    addondescriptions = KodiAddonDescriptions(args.working_directory)
    if args.clean_description:
        addondescriptions.clean()
    gameaddons = KodiGameAddons(args)
    status = gameaddons.process()
    gameaddons.summary()
    if args.push_description:
        addondescriptions.push(args.push_branch)
    if not status:
        sys.exit(1)


class KodiAddonDescriptions:
    """ Represents addon description files for compiling addons """
    DESCRIPTION_PATH = os.path.join('cmake', 'addons', 'addons')

    def __init__(self, kodi_directory):
        self._kodi_directory = kodi_directory

    def clean(self):
        """ Clean addon descriptions """
        desc_dir = os.path.join(self._kodi_directory, self.DESCRIPTION_PATH)
        for path in next(os.walk(desc_dir))[1]:
            if path.startswith(GITHUB_ADDON_PREFIX):
                shutil.rmtree(os.path.join(desc_dir, path))

    def push(self, branch):
        """ Push addon descriptions to kodi repo """
        # Don't specify urls as we use the existing remote origin
        print("Commiting descriptions to GitHub repo")
        path, name = os.path.split(self._kodi_directory)
        repo = GitRepo(GitHubRepo(name, '', ''), path)
        repo.commit(COMMIT_MSG, directory=self.DESCRIPTION_PATH, force=True)
        print("Pushing descriptions to GitHub repo")
        repo.push(branch)


class KodiGameAddons:
    """ Process Kodi Game addons and unify project files """
    def __init__(self, args):
        """ Initialize instance """
        # The following values are read from args:
        # filter, git, working_directory, push_branch, push_limit, git_noclean,
        # compile, kodi_directory

        self._args = args
        self._prepare_environment()

    def _prepare_environment(self):
        """ Prepare and check the environment (directories and config) """
        # Check if given filter matches with config.py
        addons = {k: v for k, v in ADDONS.items()
                  if not self._args.filter or k == self._args.filter}
        if not addons:
            raise ValueError("Filter doesn't match any items in config.py")

        # Check GitHub repos
        repos = {}
        if self._args.git:
            print("Querying GitHub repos matching '{}'".format(self._args.filter))
            self._github = GitHubOrg(GITHUB_ORGANIZATION, auth=True)
            repos = self._github.get_repos(f"{GITHUB_ADDON_PREFIX}{self._args.filter}")

        # Create Addon objects
        self._addons = []
        for game_name in sorted(addons):
            addon_name = '{}{}'.format(GITHUB_ADDON_PREFIX, game_name)
            repo = repos.get(addon_name, None)
            if not repo:
                if self._args.git and self._args.push_branch:
                    print("Creating GitHub repository {}".format(addon_name))
                    repo = self._github.create_repo(addon_name)
                else:
                    repo = GitHubRepo(addon_name, '', '')
            self._addons.append(KodiGameAddon(
                addon_name, game_name, repo, self._args.working_directory,
                self._args.push_branch))

        print("Processing the following addons: {}".format(
            ', '.join([addon.game_name for addon in self._addons])))

        # Clone/Fetch repos
        if self._args.git:
            for addon in self._addons:
                addon.fetch_and_reset(reset=not self._args.git_noclean)

    def process(self):
        """ Process list of addons from config """

        # First iteration: Makefiles
        print("First iteration: Generate Makefiles")
        for addon in self._addons:
            print(" Processing addon: {}".format(addon.name))
            addon.load_git_tag()
            addon.load_addon_xml()
            addon.load_strings()
            addon.load_settings_xml()
            addon.process_addon_files()
            print(" Processing addon description: {}".format(addon.name))
            addon.process_description_files(self._args.kodi_directory)

        # Compile addons to read info from built library
        # Instead of compiling individual addons we compile all at once to save
        # time (tinyxml and others would be compiled multiple times).
        if self._args.compile:
            if not self._compile_addons():
                return False

        # Second iteration: Metadata files
        print("Second iteration: Generate Metadata files")
        for addon in self._addons:
            print(" Processing addon: {}".format(addon.name))
            addon.load_info_file()
            addon.load_assets()
            addon.load_library_file()
            addon.load_git_revision()
            addon.load_game_version()
            addon.load_exclude_platforms()
            addon.process_addon_files()

        # Create commit
        if self._args.git:
            for addon in self._addons:
                addon.commit(squash=self._args.git_noclean)

            # Third iteration: Update package version if there are changes
            print("Third iteration: Update version")
            for addon in self._addons:
                if addon.needs_version_bump():
                    print(" Processing addon: {}".format(addon.name))
                    addon.bump_version()
                    addon.process_addon_files()
                    addon.commit(squash=True)
                    addon.tag()

            # Push in reversed order so that the repository list on GitHub
            # stays sorted alphabetically
            if self._args.push_branch:
                count = 0
                for addon in reversed(self._addons):
                    if (self._args.push_limit and
                            count >= self._args.push_limit):
                        break
                    if addon.info['git']['diff']:
                        addon.push()
                        count += 1
        return True

    def summary(self):
        """ Print summary """
        print("Generating summary")
        template_vars = {'addons': []}
        for addon in self._addons:
            template_vars['addons'].append(addon.info)
        TemplateProcessor.process('summary', self._args.working_directory,
                                  template_vars)

    def _compile_addons(self):
        print("Compiling addons")
        build_dir = os.path.join(self._args.working_directory, 'build')
        install_dir = os.path.join(self._args.working_directory, 'install')
        cmake_dir = os.path.join(self._args.kodi_directory, 'cmake', 'addons')
        utils.ensure_directory_exists(build_dir, clean=True)
        addons = '|'.join(['{}$'.format(addon.name) for addon in self._addons])
        try:
            subprocess.run([os.environ.get('CMAKE', 'cmake'),
                            '-DADDONS_TO_BUILD={}'.format(addons),
                            '-DADDON_SRC_PREFIX={}'
                            .format(self._args.working_directory),
                            '-DCMAKE_BUILD_TYPE={}'
                            .format(self._args.buildtype),
                            '-DPACKAGE_ZIP=1',
                            '-DCMAKE_INSTALL_PREFIX={}'.format(install_dir),
                            cmake_dir], cwd=build_dir, check=True)
            subprocess.run([os.environ.get('CMAKE', 'cmake'), '--build', '.',
                            '--', '-j{}'.format(multiprocessing.cpu_count())],
                           cwd=build_dir, check=True)
        except subprocess.CalledProcessError:
            print("Compilation failed!")
            return False
        return True


class KodiGameAddon():
    """ Process a single Kodi Game addon """
    # pylint 3.3 split the positional half of too-many-arguments out into
    # too-many-positional-arguments, so the existing disable stopped covering it
    def __init__(self, addon_name,  # pylint: disable=too-many-arguments,too-many-positional-arguments
                 game_name, githubrepo, working_directory, push_branch):
        self.name = addon_name
        self.game_name = game_name

        self._repo = GitRepo(githubrepo, working_directory)
        self._working_directory = working_directory
        self._path = os.path.join(working_directory, addon_name)

        addon_config = ADDONS[game_name]
        self.info = {
            'game': {
                'name': self.game_name,
                'addon': self.name,
                'summary': self.game_name,
                'description': '',
                'debian_package': re.sub(r'[\._]', '-', self.name),
                'branch': push_branch or 'master',
                'version': '0.0.0',
                # load_addon_xml() fills these in, but an add-on being created
                # for the first time has no addon.xml to read them from
                'summaries': [],
                'descriptions': [],
                'disclaimers': [],
            },
            'config': addon_config[4],
            'datetime': '{0:%Y-%m-%d %H:%Mi%z}'.format(
                datetime.datetime.now()),
            'system_info': {
                'name': '',
                'version': '0.0.0',
            },
            'categories': [],
            'settings': [],
            'oldstrings': [],
            'settings_xml': '',
            'strings': [],
            'libretro_info': {},
            'libretro_repo': {
                'org': os.path.dirname(addon_config[0]) or 'libretro',
                'name': os.path.basename(addon_config[0]),
                'branch': addon_config[4].get('branch', 'master'),
                'exclude_platforms': addon_config[4].get('exclude_platforms',
                                                         []),
                'git_tag': addon_config[4].get('git_tag', False),
                'hexsha': addon_config[4].get('commit', ''),
            },
            'makefile': {
                'file': addon_config[1],
                'dir': addon_config[2],
                'jni': addon_config[3],
                'cmake': addon_config[4].get('cmake', False),
            },
            'library': {
                'file': os.path.join('install', self.name, '{}.{}'.format(
                    self.name, LibretroWrapper.EXT)),
                'loaded': False,
                'soname': '{}_libretro'.format(addon_config[4].get(
                    'soname', game_name)),
                'jnisoname': addon_config[4].get('jnisoname', 'libretro'),
            },
            'assets': {},
            'git': {},
        }

    def process_description_files(self, kodi_directory):
        """ Generate addon description files """
        kodi_addon_dir = os.path.join(
            kodi_directory, KodiAddonDescriptions.DESCRIPTION_PATH, self.name)
        TemplateProcessor.process('description', kodi_addon_dir, self.info)

    def process_addon_files(self):
        """ Generate addon files """
        TemplateProcessor.process('addon', self._path, self.info)

        # After the templates, which write the English catalogue these are
        # translations of
        written = write_translations(os.path.join(self._path, self.name),
                                     self.info.get('strings') or [],
                                     self.info.get('translations') or {})
        if written:
            print(f"{self.name}: translated {len(written)} language(s) "
                  f"from the core")

        carried = carry_translations(os.path.join(self._path, self.name),
                                     self.info.get('strings') or [],
                                     self.info.get('uncategorized') or {})
        if carried:
            print(f"{self.name}: carried translations over to the "
                  f"categorised labels in {len(carried)} language(s)")

        retired = retire_translations(os.path.join(self._path, self.name),
                                      self.info.get('strings') or [])
        if retired:
            print(f"{self.name}: retired the obsolete strings in "
                  f"{len(retired)} language(s)")

    def load_addon_xml(self):
        """ Load metadata from addon.xml.in """
        addon_xml_path = os.path.join(self._path, self.name, 'addon.xml.in')
        xml_data = utils.get_xml_data(addon_xml_path)

        if xml_data:
            def listify(var):
                return var if isinstance(var, list) else [var]

            summaries = listify(xml_data['addon']['extension'][1].get('summary', []))
            descriptions = listify(xml_data['addon']['extension'][1].get('description', []))
            disclaimers = listify(xml_data['addon']['extension'][1].get('disclaimer', []))

            self.info['game']['summaries'] = summaries
            self.info['game']['descriptions'] = descriptions
            self.info['game']['disclaimers'] = disclaimers

            def get_english(string_tags):
                for string_tag in string_tags:
                    if 'lang' not in string_tag or string_tag['lang'].lower() in ['en', 'en_gb']:
                        return string_tag['content']
                if not string_tags:
                    return ''
                raise ValueError(
                    f"Couldn't find en_GB string in {string_tags}")

            self.info['game']['summary_english'] = get_english(summaries)
            self.info['game']['description_english'] = get_english(descriptions)
            self.info['game']['disclaimer_english'] = get_english(disclaimers)

    def load_strings(self):
        """ Load strings from strings.po """
        self.info['oldstrings'] = read_strings(
            os.path.join(self._path, self.name))

    def load_settings_xml(self):
        """ Load the add-on's existing settings.xml as it is """
        path = os.path.join(self._path, self.name, 'resources',
                            'settings.xml')
        if os.path.isfile(path):
            with open(path, 'r', encoding='utf-8') as settings_file:
                self.info['settings_xml'] = settings_file.read()

    def load_library_file(self):
        """ Load the compiled library file """
        library = None
        library_path = os.path.join(self._working_directory,
                                    self.info['library']['file'])
        try:
            library = LibretroWrapper(
                library_path, self.info['config'].get('probe_content', []))
            self.info['library']['loaded'] = True
            self.info['system_info'] = library.system_info
            self._apply_libretro_info_defaults(library.system_info)
            string_table = StringTable(self.info['oldstrings'])
            self.info['categories'] = self._get_categories(
                library.options, library.categories, string_table)
            self.info['settings'] = [
                setting for category in self.info['categories']
                for setting in category['settings']]
            self.info['strings'] = string_table.strings()
            self.info['uncategorized'] = {
                option.description: option.uncategorized_description
                for option in library.options
                if option.uncategorized_description}
            self.info['translations'] = library.translations
            self.info['library']['opengl'] = library.opengl_linkage
        except OSError as err:
            self.info['library']['error'] = err
            print(f"Failed to read output library: {err}")

        # An empty probe keeps the settings the add-on has, and their strings
        if not self.info['categories'] and self.info['settings_xml']:
            self.info['strings'] = self.info['oldstrings']

        # Update summary for loaded info
        summary_english = self._get_addon_summary()

        self.info['game']['summary'] = summary_english
        self.info['game']['summary_english'] = summary_english

        for string_tag in self.info['game']['summaries']:
            if 'lang' not in string_tag or string_tag['lang'].lower() in ['en', 'en_gb']:
                string_tag['content'] = summary_english

        return library

    def _apply_libretro_info_defaults(self, system_info):
        """Apply libretro-super metadata when runtime probing is incomplete."""
        if getattr(system_info, 'supports_disc_control', False):
            return

        disk_control = self.info['libretro_info'].get('disk_control')
        if disk_control is not None:
            system_info.supports_disc_control = str(disk_control).lower() == 'true'

    def load_info_file(self):
        """ Load info file from libretro-super repository """
        self.info['libretro_info'] = LibretroSuper(self._working_directory) \
            .parse_info_file(self.info['library']['soname'])

        # Update summary for loaded info
        self.info['game']['summary'] = self._get_addon_summary()

    def load_assets(self):
        """ Process assets """
        # Loop over all images files in the repo
        for asset in sorted(utils.list_all_files(self._path)):
            if os.path.splitext(asset)[1] not in ['.png', '.jpg', '.svg']:
                continue

            if asset == os.path.join(self.name, 'resources', 'icon.png'):
                self.info['assets']['icon'] = 'resources/icon.png'
            elif asset == os.path.join(self.name, 'resources', 'fanart.jpg'):
                self.info['assets']['fanart'] = 'resources/fanart.jpg'
            elif asset.startswith(os.path.join(self.name, 'resources',
                                               'screenshot')):
                self.info['assets'].setdefault('screenshots', []).append(
                    os.path.join('resources', os.path.basename(asset)))
            else:
                print("Unrecognized image detected: {}".format(asset))

    def load_git_tag(self):
        """ Get the latest git tag from the libretro repository """
        if self.info['config'].get('commit'):
            return
        if self.info['libretro_repo']['git_tag']:
            repo = GitHubOrg(
                self.info['libretro_repo']['org'], auth=True).get_repo(
                    self.info['libretro_repo']['name'])
            self.info['libretro_repo']['branch'] = repo.get_tags()[0].name

    def load_version_tag(self):
        """ Get the newest version tag that the core's commit contains """
        hexsha = self.info['libretro_repo']['hexsha']
        if not hexsha:
            return ''
        repo = GitHubOrg(self.info['libretro_repo']['org'], auth=True) \
            .get_repo(self.info['libretro_repo']['name'])

        def version(tag):
            return [int(part) for part in AddonVersion.get(tag.name).split('.')]

        tags = [tag for tag in repo.get_tags()
                if AddonVersion.get(tag.name) != AddonVersion.get('')]
        for tag in sorted(tags, key=version, reverse=True)[:MAX_VERSION_TAGS]:
            status = repo.compare(tag.commit.sha, hexsha).status
            if status in ('ahead', 'identical'):
                return tag.name
        return ''

    def load_git_revision(self):
        """ Get the revision of the libretro core from the Git checkout """
        # A configured pin takes precedence over any previous build checkout.
        if self.info['config'].get('commit'):
            return
        path = os.path.join(self._working_directory,
                            'build', 'build', self.game_name, 'src')
        if GitRepo.is_git_repo(os.path.join(path, self.game_name)):
            gitrepo = GitRepo(GitHubRepo(self.game_name, '', ''), path)
            self.info['libretro_repo']['hexsha'] = gitrepo.get_hexsha()

    def load_game_version(self):
        """ Load game version from compiled library and git """
        self.info['game']['version'] = AddonVersion.get(
            self.info['system_info']['version'])
        # A core that takes its version from git has none to report when
        # it's built from an archive, or from a clone without its tags
        if self.info['game']['version'] == AddonVersion.get(''):
            tag = self.load_version_tag()
            if tag:
                self.info['game']['version'] = AddonVersion.get(tag)
        git_tag = self._repo.describe()
        match = re.search(r'^(?:[0-9]+\.){3}([0-9]+)', git_tag)
        pkg_version = match.group(1) if match else '0'
        self.info['game']['version'] = '{}.{}'.format(
            self.info['game']['version'], pkg_version)

    def load_exclude_platforms(self):
        """ Load excluded platforms """
        bad = (r"APP_STL\s*:=\s*"
               r"(gnustl_static|gnustl_shared|stlport_static|stlport_shared)"
               r"|"
               r"NDK_TOOLCHAIN_VERSION\s*:=\s*4\.9")
        if self.info['makefile']['jni']:
            filename = os.path.join(self._working_directory, 'build', 'build',
                                    self.game_name, 'src', self.game_name,
                                    self.info['makefile']['jni'],
                                    'Application.mk')
            try:
                with open(filename, encoding='utf-8') as file:
                    if re.search(bad, file.read()):
                        self.info['libretro_repo']['exclude_platforms'] \
                            .append('android-armv7')
                        self.info['libretro_repo']['exclude_platforms'] \
                            .append('android-aarch64')
            except FileNotFoundError:
                pass

    def bump_version(self):
        """ Bump game version """
        version, pkg_version = self.info['game']['version'].rsplit('.', 1)
        self.info['game']['version'] = '{}.{}'.format(
            version, int(pkg_version) + 1)
        print("  Version bumped to {}".format(self.info['game']['version']))

    def needs_version_bump(self):
        """ Determine whether dependency changes require a version bump """
        diff = self.info['git'].get('diff', '')
        changed_paths = (
            path
            for match in re.finditer(
                r'^diff --git a/(\S+) b/(\S+)$', diff, re.MULTILINE)
            for path in match.groups()
        )
        return any(
            path.startswith('depends/common/') and
            os.path.basename(path) != 'CMakeLists.txt'
            for path in changed_paths
        )

    def fetch_and_reset(self, *, reset):
        """ Fetching & resetting Git repository """
        print("  Fetching & resetting Git repository {}".format(self.name))
        self._repo.fetch_and_reset(reset=reset)

    def commit(self, *, squash):
        """ Commiting changes to Git repository """
        print("  Commiting changes to Git repository {}".format(self.name))
        self._repo.commit(COMMIT_MSG, squash=squash)
        self.info['git']['diff'] = self._repo.diff()

    def tag(self):
        """ Creating tags in Git repository """
        print("  Creating tags in Git repository {}: {}".format(
            self.name, self.info['game']['version']))
        for branch in ['Piers']:
            self._repo.tag('{}-{}'.format(self.info['game']['version'], branch))

    def push(self):
        """ Pushing changes to GitHub repository """
        print("  Pushing changes to GitHub repository {}".format(self.name))
        branch = self.info['game']['branch']
        self._repo.push(branch, tags=(branch == 'master'), sleep=1)

    def _get_addon_summary(self) -> str:
        """ Helper method to generate an add-on summary from its name and version """
        addon_summary = self.info['libretro_info'].get('display_name')
        if not addon_summary:
            addon_summary = self.info['system_info']['name']
        if not addon_summary:
            addon_summary = self.game_name

        return addon_summary

    @classmethod
    def _get_categories(cls, options, categories, string_table):
        """ Group the core's options into the categories it declares

        A core that declares no categories, or leaves an option out of them,
        gets the one category we've always used: Kodi's own string 128,
        "General". """
        described = {category.key: category for category in categories}

        # Keep the core's own category order, and keep an option's position
        # within its category
        grouped = collections.OrderedDict()
        for option in options:
            key = option.category if option.category in described else ''
            grouped.setdefault(key, []).append(option)

        ordered_keys = [category.key for category in categories
                        if category.key in grouped]
        if '' in grouped:
            # Uncategorised options come first, as the only ones there used to
            # be, so existing settings stay where users left them
            ordered_keys.insert(0, '')

        result = []
        for key in ordered_keys:
            result.append({
                'id': key or 'general',
                # 128 is Kodi's own "General"; a core's own name needs
                # translating like any other string it hands us
                'label': (string_table.get(described[key].description)
                          if key else 128),
                'help': (string_table.get(described[key].info)
                         if key else None),
                'settings': [cls._get_setting(option, string_table)
                             for option in grouped[key]],
            })

        return result

    @staticmethod
    def _get_setting(option, string_table):
        """ Describe one option the way settings.xml wants it

        Everything stays a string. The core reads back the value it gave us,
        so a boolean storing "true" where the core wants "enabled" would break
        it; the label is what the user sees instead. """
        label = string_table.get(option.description)
        help_label = string_table.get(option.info)
        values = [
            {'value': value.value,
             'label': (string_table.get(value.label)
                       if value.label else
                       KODI_VALUE_LABELS.get(value.value.lower()))}
            for value in option.values
        ]

        # Kodi hides literal entries in an option list that also has numeric
        # labels, so a setting must label either every value or none of them.
        if any(value['label'] is not None for value in values):
            for value in values:
                if value['label'] is None:
                    value['label'] = string_table.get(value['value'])

        default = option.default
        if DEADZONE_OPTION.search(option.id):
            default = next((value.value for value in option.values
                            if ZERO_VALUE.fullmatch(value.value)), default)
        pacing_default = PACING_DEFAULTS.get(option.id)
        if any(value.value == pacing_default for value in option.values):
            default = pacing_default

        return {
            'id': option.id,
            'label': label,
            'help': help_label,
            'default': default,
            'values': values,
        }
