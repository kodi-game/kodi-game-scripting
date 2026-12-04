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

"""Test the Template Processor"""

import filecmp
import os
import subprocess
import xml.etree.ElementTree
from unittest import mock

import pytest

from kodi_game_scripting import config
from kodi_game_scripting.git_access import GitHubRepo
from kodi_game_scripting.process_game_addons import KodiGameAddon
from kodi_game_scripting.template_processor import TemplateProcessor, \
    TEMPLATE_DIR

pytestmark = [pytest.mark.integration]


# pylint: disable=redefined-outer-name

REFERENCE_DIR = os.path.join(
    os.path.dirname(os.path.realpath(__file__)),
    'test_data', os.path.splitext(os.path.basename(__file__))[0])


def generate_configured_addon(tmpdir, game_name, libretro_info=None):
    """Generate an add-on from its real config.py entry."""
    addon_name = 'game.libretro.{}'.format(game_name)
    github_repo = GitHubRepo(addon_name, '', '')

    # Source-control behavior is outside this template integration test. Avoid
    # creating a throwaway repository while retaining KodiGameAddon's real
    # config-to-template mapping.
    with mock.patch('kodi_game_scripting.process_game_addons.GitRepo'):
        addon = KodiGameAddon(addon_name, game_name, github_repo,
                              str(tmpdir), None)

    if libretro_info is not None:
        addon.info['libretro_info'] = libretro_info
    addon.process_addon_files()
    return os.path.join(str(tmpdir), addon_name)


def read_file(filename):
    """Read a generated UTF-8 file."""
    with open(filename, 'r', encoding='utf-8') as file_ctx:
        return file_ctx.read()


def cmake_section(cmake, start, end):
    """Extract a generated platform section from CMakeLists.txt."""
    return cmake.split(start, 1)[1].split(end, 1)[0]


def evaluate_build_command(tmpdir, section, variables):
    """Execute generated CMake and return its actual Make argument list."""
    script = tmpdir.join('build-command.cmake')
    script.write(''.join('set({} "{}")\n'.format(key, value)
                         for key, value in variables.items()) + section +
                 '\nfile(WRITE "${CMAKE_CURRENT_BINARY_DIR}/build-command.txt" '
                 '"${BUILD_COMMAND}")\n')
    subprocess.run([os.environ.get('CMAKE', 'cmake'), '-P', str(script)],
                   cwd=str(tmpdir), check=True)
    return tmpdir.join('build-command.txt').read().split(';')


def test_process_template(tmpdir):
    """Test the Template Processor"""
    data = {
        'game': {
            'name': 'mygame',
            'addon': 'game.libretro.mygame',
            'debian_package': 'game-libretro-mygame',
            'branch': 'master',
            'version': '2.10.3',
        },
        'libretro_repo': {
            'branch': 'master',
        },
        'config': {
            'cmake_options_osx':
                'MINVERSION=-mmacosx-version-min=${CMAKE_OSX_DEPLOYMENT_TARGET}',
        },
    }
    # Between them these cover what a settings.xml has to handle: options a
    # core leaves uncategorised and options it doesn't, help text present and
    # absent, and entirely labelled and entirely literal value lists
    extdata = {
        'system_info': {
            'extensions': ['ext1', 'ext2']
        },
        'categories': [
            {'id': 'general', 'label': 128, 'help': None, 'settings': [
                {'id': 'mysetting1', 'label': 30001, 'help': None,
                 'default': 'value1',
                 'values': [{'value': 'value1', 'label': None},
                            {'value': 'value2', 'label': None}]},
            ]},
            {'id': 'video', 'label': 30002, 'help': 30003, 'settings': [
                {'id': 'mysetting2', 'label': 30004, 'help': 30005,
                 'default': 'value2',
                 'values': [{'value': 'value1', 'label': 30006},
                            {'value': 'value2', 'label': 30007}]},
            ]},
        ],
        'strings': [
            {'id': 30001, 'content': 'mysetting1'},
            {'id': 30002, 'content': 'Video'},
            {'id': 30003, 'content': 'What the picture looks like.'},
            {'id': 30004, 'content': 'mysetting2'},
            # The shape of real core help text: several lines, and quotes
            {'id': 30005, 'content': 'What mysetting2 does.\nSet it to '
                                     '"value1" unless you know better.'},
            {'id': 30006, 'content': 'The first value'},
            {'id': 30007, 'content': 'The second value'},
        ],
    }

    print('Template dir: file://{}'.format(TEMPLATE_DIR))
    print('Reference dir: file://{}'.format(REFERENCE_DIR))
    print('Test dir: file://{}'.format(tmpdir))

    template_processor = TemplateProcessor()

    # First generation step skips reading previously generated data.
    # Also don't yet provide all data so that we execute more branches.
    template_processor.process(TEMPLATE_DIR, str(tmpdir), data)

    # Add more data and run generation again.
    data.update(extdata)
    template_processor.process(TEMPLATE_DIR, str(tmpdir), data)

    # Run the generation and include data from the previously generated files.
    template_processor.process(TEMPLATE_DIR, str(tmpdir), data)

    settings_path = os.path.join(
        str(tmpdir), 'addon', 'game.libretro.mygame', 'resources',
        'settings.xml')
    for setting in xml.etree.ElementTree.parse(settings_path).iter('setting'):
        labels = ['label' in option.attrib
                  for option in setting.iter('option')]
        assert all(labels) or not any(labels)

    def assert_identical(dircmp):
        assert not dircmp.right_only and not dircmp.diff_files
        for subdircmp in dircmp.subdirs.values():
            assert_identical(subdircmp)

    assert_identical(filecmp.dircmp(str(tmpdir), REFERENCE_DIR))


def test_settings_kept_when_the_probe_finds_none(tmpdir):
    """ An add-on's settings outlast a core that can't be read """
    addon_name = 'game.libretro.mygame'
    with mock.patch.dict('kodi_game_scripting.config.ADDONS', {
            'mygame': ('mygame', 'Makefile', '.', 'jni', {})}), \
            mock.patch('kodi_game_scripting.process_game_addons.GitRepo'):
        addon = KodiGameAddon(addon_name, 'mygame',
                              GitHubRepo(addon_name, '', ''), str(tmpdir),
                              None)

    resources = tmpdir.join(addon_name, addon_name, 'resources')
    settings = ('<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n'
                '<settings version="1">\n'
                '\t<setting id="mysetting" label="30001" />\n'
                '</settings>\n')
    resources.join('settings.xml').write(settings, ensure=True)
    resources.join('language', 'resource.language.en_gb', 'strings.po').write(
        'msgid ""\nmsgstr ""\n'
        '"POT-Creation-Date: 2026-01-01 00:00+0000\\n"\n\n'
        'msgctxt "#30001"\nmsgid "My setting"\nmsgstr ""\n', ensure=True)

    addon.load_strings()
    addon.load_settings_xml()
    addon.process_addon_files()
    addon.load_library_file()
    addon.process_addon_files()

    assert not addon.info['library']['loaded']
    assert resources.join('settings.xml').read() == settings
    strings = resources.join('language', 'resource.language.en_gb',
                             'strings.po').read()
    assert 'msgctxt "#30001"\nmsgid "My setting"' in strings
    assert '#~' not in strings


@pytest.mark.parametrize('git_tag', [False, True])
def test_stella_pinned_source(tmpdir, git_tag):
    """Use the pinned archive on both passes, despite an old build checkout."""
    addon_name = 'game.libretro.stella'
    # Exercise the configured pin without duplicating its changing value.
    pinned_commit = config.ADDONS['stella'][4]['commit']
    assert pinned_commit
    with mock.patch('kodi_game_scripting.process_game_addons.GitRepo') as repo:
        repo.is_git_repo.return_value = True
        repo.return_value.get_hexsha.return_value = 'old-checkout'
        addon = KodiGameAddon(addon_name, 'stella',
                              GitHubRepo(addon_name, '', ''), str(tmpdir), None)
        addon.info['libretro_repo']['git_tag'] = git_tag
        with mock.patch('kodi_game_scripting.process_game_addons.GitHubOrg') as org:
            addon.load_git_tag()
            org.assert_not_called()
        addon.process_addon_files()
        source_file = os.path.join(str(tmpdir), addon_name, 'depends',
                                   'common', 'stella', 'stella.txt')
        expected = ('stella https://github.com/stella-emu/stella/archive/'
                    '{}.tar.gz'.format(pinned_commit))
        assert read_file(source_file).strip() == expected
        addon.load_git_revision()
        addon.process_addon_files()
        assert read_file(source_file).strip() == expected


def test_submodules_keep_the_clone(tmpdir):
    """Keep cloning a core that needs its submodules, despite a build checkout."""
    addon_name = 'game.libretro.cemu'
    assert config.ADDONS['cemu'][4]['submodules']
    with mock.patch('kodi_game_scripting.process_game_addons.GitRepo') as repo:
        repo.is_git_repo.return_value = True
        repo.return_value.get_hexsha.return_value = 'built-checkout'
        addon = KodiGameAddon(addon_name, 'cemu',
                              GitHubRepo(addon_name, '', ''), str(tmpdir), None)
        addon.process_addon_files()
        source_file = os.path.join(str(tmpdir), addon_name, 'depends',
                                   'common', 'cemu', 'cemu.txt')
        expected = 'cemu https://github.com/WizzardSK/cemu-libretro libretro'
        assert read_file(source_file).strip() == expected
        addon.load_git_revision()
        addon.process_addon_files()
        assert read_file(source_file).strip() == expected


def test_process_template_linux_arm_platforms(tmpdir):
    """Test opting a core into architecture-specific Linux platforms"""
    data = {
        'game': {
            'name': 'uae4arm',
        },
        'config': {
            'platform_linux_aarch64': 'unix-aarch64',
            'platform_linux_arm': 'unix-neon',
        },
        'makefile': {
            'cmake': False,
            'dir': '.',
            'file': 'Makefile.libretro',
        },
        'library': {
            'soname': 'uae4arm_libretro',
            'jnisoname': 'libretro',
        },
    }

    TemplateProcessor.process(
        os.path.join('addon', 'depends', 'common'), str(tmpdir), data)

    cmake_path = os.path.join(str(tmpdir), 'uae4arm', 'CMakeLists.txt')
    with open(cmake_path, 'r', encoding='utf-8') as cmake_file:
        cmake = cmake_file.read()

    linux_build = cmake.split(
        'elseif(CORE_SYSTEM_NAME STREQUAL linux)', 1)[1].split(
            'elseif(CORE_SYSTEM_NAME STREQUAL osx)', 1)[0]
    assert ('if(CMAKE_SYSTEM_PROCESSOR STREQUAL arm64 OR '
            'CMAKE_SYSTEM_PROCESSOR STREQUAL aarch64)') in linux_build
    assert 'elseif(CMAKE_SYSTEM_PROCESSOR MATCHES "^arm")' in linux_build
    assert 'set(PLATFORM unix-aarch64)' in linux_build
    assert 'set(PLATFORM unix-neon)' in linux_build
    assert 'platform=${PLATFORM}' in linux_build
    assert '                    platform=unix\n' not in linux_build


def test_uae4arm_jenkins_platforms(tmpdir):
    """Test UAE4ARM's Jenkins matrix contains only supported ARM targets."""
    addon_dir = generate_configured_addon(tmpdir, 'uae4arm')
    jenkins = read_file(os.path.join(addon_dir, 'Jenkinsfile'))

    assert jenkins == (
        'buildPlugin(version: "Piers", platforms: '
        '["android-aarch64", "android-armv7", "osx-arm64"])\n')


def test_flycast_cmake_options(tmpdir):
    """Test Flycast's upstream CMake build enables its libretro target."""
    addon_dir = generate_configured_addon(tmpdir, 'flycast')
    depends_dir = os.path.join(addon_dir, 'depends', 'common', 'flycast')

    assert read_file(os.path.join(depends_dir, 'flags.txt')) == \
        '-DLIBRETRO=ON\n'
    assert not os.path.exists(os.path.join(depends_dir, 'CMakeLists.txt'))


@pytest.mark.parametrize('game_name,core', [
    ('fceumm', 'fceumm_libretro'),
    ('beetle-psx', 'mednafen_psx_libretro'),
])
def test_libretro_core_name(tmpdir, game_name, core):
    """Test addon.xml names the core as RetroArch reports it."""
    addon_dir = generate_configured_addon(tmpdir, game_name)
    addon_xml = read_file(os.path.join(
        addon_dir, 'game.libretro.{}'.format(game_name), 'addon.xml.in'))

    assert '<libretro_core>{}</libretro_core>'.format(core) in addon_xml


@pytest.mark.parametrize('features', ['basic', 'serialized', 'deterministic'])
def test_savestate_features(tmpdir, features):
    """Test addon.xml rates the core's states as its info file does."""
    addon_dir = generate_configured_addon(
        tmpdir, 'fceumm', {'savestate_features': features})
    addon_xml = read_file(os.path.join(
        addon_dir, 'game.libretro.fceumm', 'addon.xml.in'))

    assert '<savestate_features>{}</savestate_features>'.format(
        features) in addon_xml


def test_no_savestate_features_without_a_rating(tmpdir):
    """Test addon.xml leaves the element out when the info file rates nothing."""
    addon_dir = generate_configured_addon(tmpdir, 'fceumm', {})
    addon_xml = read_file(os.path.join(
        addon_dir, 'game.libretro.fceumm', 'addon.xml.in'))

    assert '<savestate_features>' not in addon_xml


def test_vbam_uses_upstream_libretro_cmake_target(tmpdir):
    """Test upstream VBAM builds only its libretro CMake target."""
    addon_dir = generate_configured_addon(tmpdir, 'vbam')
    depends_dir = os.path.join(addon_dir, 'depends', 'common', 'vbam')
    flags = read_file(os.path.join(depends_dir, 'flags.txt'))
    recipe = read_file(os.path.join(depends_dir, 'vbam.txt'))

    assert recipe == ('vbam https://github.com/visualboyadvance-m/'
                      'visualboyadvance-m master\n')
    assert flags == ('-DENABLE_WX=OFF -DENABLE_SDL=OFF -DENABLE_LINK=OFF '
                     '-DENABLE_LIBRETRO=ON -DBUILD_TESTING=OFF\n')
    assert not os.path.exists(os.path.join(depends_dir, 'CMakeLists.txt'))


def test_lrps2_cmake_options(tmpdir):
    """Test LRPS2 installs its core into Kodi's dependency prefix."""
    addon_dir = generate_configured_addon(tmpdir, 'lrps2')
    depends_dir = os.path.join(addon_dir, 'depends', 'common', 'lrps2')

    assert read_file(os.path.join(depends_dir, 'flags.txt')) == \
        '-DPACKAGE_MODE=ON -DBIN_DIR=lib/libretro\n'
    assert not os.path.exists(os.path.join(depends_dir, 'CMakeLists.txt'))


def test_blastem_mingw_python(tmpdir):
    """Test Blastem installs Python from Kodi's MSYS mirrors."""
    addon_dir = generate_configured_addon(tmpdir, 'blastem')
    mingw = read_file(os.path.join(
        addon_dir, 'depends', 'windows', 'mingw', 'CMakeLists.txt'))

    assert ('Server = http://mirrors.kodi.tv/build-deps/win32/msys2/'
            'repos/${repo}2/$arch') in mingw
    assert ('Server = http://mirrors.kodi.tv/build-deps/win32/msys2/'
            'repos/${repo}\\n') in mingw
    assert 'pacman --noconfirm -S make ${HOST}-gcc nasm python' in mingw


def test_dolphin_cmake_options(tmpdir):
    """Test Dolphin's CMake build selects only its libretro frontend."""
    addon_dir = generate_configured_addon(tmpdir, 'dolphin')
    depends_dir = os.path.join(addon_dir, 'depends', 'common', 'dolphin')

    assert read_file(os.path.join(depends_dir, 'flags.txt')) == \
        ('-DLIBRETRO=ON -DENABLE_X11=OFF -DENABLE_HWDB=OFF '
         '-DENABLE_EVDEV=OFF -DENABLE_EGL=OFF '
         '-DCMAKE_BUILD_TYPE=Release\n')
    assert not os.path.exists(os.path.join(depends_dir, 'CMakeLists.txt'))


@pytest.mark.parametrize('jni', ['jni', ''], ids=['ndk-build', 'make'])
def test_process_template_android_options(tmpdir, jni):
    """Keep generic options and add Android options only to Android builds."""
    data = {
        'game': {'name': 'mygame'},
        'config': {
            'cmake_options': 'GENERIC_OPTION=1',
            'cmake_options_android': 'GLES3=1',
        },
        'makefile': {'dir': '.', 'file': 'Makefile', 'jni': jni},
        'library': {'soname': 'mygame_libretro', 'jnisoname': 'libretro'},
    }
    TemplateProcessor.process(
        os.path.join('addon', 'depends', 'common'), str(tmpdir), data)
    cmake = read_file(os.path.join(str(tmpdir), 'mygame', 'CMakeLists.txt'))
    android_build = cmake_section(
        cmake, 'elseif(CORE_SYSTEM_NAME STREQUAL android)',
        'elseif(CORE_SYSTEM_NAME STREQUAL freebsd)')

    assert ('${NDKROOT}/ndk-build' in android_build) == bool(jni)
    command = evaluate_build_command(tmpdir, android_build, {
        'CPU': 'armeabi-v7a',
        'NDKROOT': '/ndk',
        'CMAKE_C_COMPILER': '/toolchain/clang',
    })
    if jni:
        command = command[:command.index('&&')]
    assert 'GENERIC_OPTION=1' in command
    assert 'GLES3=1' in command
    assert 'GLES3=1' not in cmake.replace(android_build, '')


def test_mupen64plus_nx_android_options(tmpdir):
    """Enable GLES3 only in Mupen64Plus-NX's Android build command."""
    addon_dir = generate_configured_addon(tmpdir, 'mupen64plus-nx')
    cmake = read_file(os.path.join(
        addon_dir, 'depends', 'common', 'mupen64plus-nx', 'CMakeLists.txt'))
    android_build = cmake_section(
        cmake, 'elseif(CORE_SYSTEM_NAME STREQUAL android)',
        'elseif(CORE_SYSTEM_NAME STREQUAL freebsd)')

    assert 'HAVE_THR_AL=1 LLE=1 HAVE_PARALLEL_RSP=1' in android_build
    command = evaluate_build_command(tmpdir, android_build, {
        'CPU': 'arm64-v8a',
        'NDKROOT': '/ndk',
    })
    assert '/ndk/ndk-build' in command
    assert {'HAVE_THR_AL=1', 'LLE=1', 'HAVE_PARALLEL_RSP=1', 'GLES3=1'} \
        <= set(command[:command.index('&&')])
    assert 'GLES3=1' not in cmake.replace(android_build, '')


def test_uae4arm_android_generation(tmpdir):
    """Test UAE4ARM uses direct Make for both supported Android ABIs."""
    addon_dir = generate_configured_addon(tmpdir, 'uae4arm')
    depends_dir = os.path.join(addon_dir, 'depends', 'common', 'uae4arm')
    cmake = read_file(os.path.join(depends_dir, 'CMakeLists.txt'))
    android_build = cmake_section(
        cmake, 'elseif(CORE_SYSTEM_NAME STREQUAL android)',
        'elseif(CORE_SYSTEM_NAME STREQUAL freebsd)')

    assert '${NDKROOT}/ndk-build' not in android_build
    assert '-C jni' not in android_build
    assert ('if(CPU STREQUAL armeabi-v7a)\n'
            '    set(PLATFORM android-armv7)') in android_build
    assert ('elseif(CPU STREQUAL arm64-v8a)\n'
            '    set(PLATFORM android-aarch64)') in android_build
    assert '-f Makefile.libretro' in android_build
    assert 'CC=${CMAKE_C_COMPILER}' in android_build
    assert 'CXX=${CMAKE_CXX_COMPILER}' in android_build
    assert 'CC_AS=${CMAKE_C_COMPILER}' in android_build
    assert 'platform=${PLATFORM}' in android_build
    assert 'DEPS_PREFIX=${ADDON_DEPENDS_PATH}' in android_build

    # UAE4ARM's Android Makefile emits an _android artifact. The dependency
    # build consumes that file, then installs it under Kodi's normal core name.
    assert ('set(LIBRETRO_SONAME '
            'uae4arm_libretro_android${CMAKE_SHARED_LIBRARY_SUFFIX})') \
        in android_build
    assert ('install(FILES ${PROJECT_SOURCE_DIR}/${LIBRETRO_BINARY_DIR}/'
            '${LIBRETRO_SONAME}') in cmake
    assert ('DESTINATION ${CMAKE_INSTALL_PREFIX}/lib/libretro '
            'RENAME uae4arm_libretro${CMAKE_SHARED_LIBRARY_SUFFIX})') in cmake

    # Source changes are maintained as a format-patch in the add-on repository,
    # not duplicated as a generator template.
    assert not any(filename.endswith('.patch')
                   for filename in os.listdir(depends_dir))


def test_same_cdi_android_generation(tmpdir):
    """Test SAME_CDI uses its libretro makefile for every Android ABI."""
    addon_dir = generate_configured_addon(tmpdir, 'same_cdi')
    cmake = read_file(os.path.join(
        addon_dir, 'depends', 'common', 'same_cdi', 'CMakeLists.txt'))
    android_build = cmake_section(
        cmake, 'elseif(CORE_SYSTEM_NAME STREQUAL android)',
        'elseif(CORE_SYSTEM_NAME STREQUAL freebsd)')

    assert '${NDKROOT}/ndk-build' not in android_build
    assert '-C jni' not in android_build
    assert ('if(CPU STREQUAL armeabi-v7a)\n'
            '    set(PLATFORM android-arm)') in android_build
    assert ('elseif(CPU STREQUAL arm64-v8a)\n'
            '    set(PLATFORM android-arm64)') in android_build
    assert ('elseif(CPU STREQUAL i686)\n'
            '    set(PLATFORM android-x86)') in android_build
    assert ('elseif(CPU STREQUAL x86_64)\n'
            '    set(PLATFORM android-x86_64)') in android_build
    assert '-f Makefile.libretro' in android_build
    assert '${build_job_count}' in android_build
    assert '${LIBRETRO_DEBUG}' in android_build
    assert 'CC=${CMAKE_C_COMPILER}' in android_build
    assert 'CXX=${CMAKE_CXX_COMPILER}' in android_build
    assert 'CC_AS=${CMAKE_C_COMPILER}' in android_build
    assert 'platform=${PLATFORM}' in android_build

    # SAME_CDI emits same_cdi_libretro_android.so on Android. Consume that
    # artifact while retaining the normal Kodi library name at install time.
    assert ('set(LIBRETRO_SONAME '
            'same_cdi_libretro_android${CMAKE_SHARED_LIBRARY_SUFFIX})') \
        in android_build
    assert ('DESTINATION ${CMAKE_INSTALL_PREFIX}/lib/libretro '
            'RENAME same_cdi_libretro${CMAKE_SHARED_LIBRARY_SUFFIX})') in cmake


def test_boom3_android_generation(tmpdir):
    """Test Boom3 uses its neo makefile for every Android ABI."""
    addon_dir = generate_configured_addon(tmpdir, 'boom3')
    cmake = read_file(os.path.join(
        addon_dir, 'depends', 'common', 'boom3', 'CMakeLists.txt'))
    android_build = cmake_section(
        cmake, 'elseif(CORE_SYSTEM_NAME STREQUAL android)',
        'elseif(CORE_SYSTEM_NAME STREQUAL freebsd)')

    assert '${NDKROOT}/ndk-build' not in android_build
    assert '-C jni' not in android_build
    assert ('if(CPU STREQUAL armeabi-v7a)\n'
            '    set(PLATFORM android-arm)') in android_build
    assert ('elseif(CPU STREQUAL arm64-v8a)\n'
            '    set(PLATFORM android-arm64)') in android_build
    assert ('elseif(CPU STREQUAL i686)\n'
            '    set(PLATFORM android-x86)') in android_build
    assert ('elseif(CPU STREQUAL x86_64)\n'
            '    set(PLATFORM android-x86_64)') in android_build
    assert '-C neo' in android_build
    assert '-f Makefile' in android_build
    assert '${build_job_count}' in android_build
    assert '${LIBRETRO_DEBUG}' in android_build
    assert 'CC=${CMAKE_C_COMPILER}' in android_build
    assert 'CXX=${CMAKE_CXX_COMPILER}' in android_build
    assert 'platform=${PLATFORM}' in android_build

    # Boom3 emits boom3_libretro_android.so on Android. Consume that artifact
    # while retaining the normal Kodi library name at install time.
    assert ('set(LIBRETRO_SONAME '
            'boom3_libretro_android${CMAKE_SHARED_LIBRARY_SUFFIX})') \
        in android_build
    assert ('DESTINATION ${CMAKE_INSTALL_PREFIX}/lib/libretro '
            'RENAME boom3_libretro${CMAKE_SHARED_LIBRARY_SUFFIX})') in cmake


@pytest.mark.parametrize('game_name', [
    'dosbox-pure', 'mupen64plus-nx', 'uae4arm', 'virtualjaguar',
])
@pytest.mark.parametrize('host,target_cpu,cross_compile', [
    (('Darwin', 'arm64'), 'arm64', []),
    (('Darwin', 'aarch64'), 'arm64', []),
    (('Darwin', 'ARM64'), 'arm64', []),
    (('Darwin', 'AARCH64'), 'arm64', []),
    (('Darwin', 'arm64'), 'x86_64', ['CROSS_COMPILE=1']),
    (('Darwin', 'aarch64'), 'x86_64', ['CROSS_COMPILE=1']),
    (('Darwin', 'x86_64'), 'x86_64', []),
    (('Darwin', 'AMD64'), 'x86_64', []),
    (('Darwin', 'x86_64'), 'arm64', ['CROSS_COMPILE=1']),
    (('Darwin', ''), 'arm64', ['CROSS_COMPILE=1']),
    (('Linux', 'arm64'), 'arm64', ['CROSS_COMPILE=1']),
    (('Linux', 'aarch64'), 'arm64', ['CROSS_COMPILE=1']),
    (('Linux', 'x86_64'), 'x86_64', ['CROSS_COMPILE=1']),
    (('Windows', 'ARM64'), 'arm64', ['CROSS_COMPILE=1']),
])
def test_osx_cross_compile_arguments(tmpdir, game_name, host, target_cpu,
                                     cross_compile):
    """Pass the target architecture and cross-compile only when needed."""
    addon_dir = generate_configured_addon(tmpdir, game_name)
    cmake = read_file(os.path.join(
        addon_dir, 'depends', 'common', game_name, 'CMakeLists.txt'))
    osx_build = cmake_section(
        cmake, 'elseif(CORE_SYSTEM_NAME STREQUAL osx)',
        'elseif(CORE_SYSTEM_NAME STREQUAL ios OR '
        'CORE_SYSTEM_NAME STREQUAL darwin_embedded)')

    # Kodi's toolchain can report cross-compilation for a native build.
    # Neither value may override the actual host/target comparison.
    for cmake_crosscompiling in ('TRUE', 'FALSE'):
        command = evaluate_build_command(tmpdir, osx_build, {
            'CMAKE_HOST_SYSTEM_NAME': host[0],
            'CMAKE_HOST_SYSTEM_PROCESSOR': host[1],
            'CPU': target_cpu,
            'CMAKE_CROSSCOMPILING': cmake_crosscompiling,
            'CMAKE_C_COMPILER': '/toolchain/clang',
            'CMAKE_CXX_COMPILER': '/toolchain/clang++',
            'CMAKE_OSX_SYSROOT': '/sdk/MacOSX.sdk',
            'CMAKE_OSX_DEPLOYMENT_TARGET': '11.0',
        })
        assert [arg for arg in command if arg.startswith('CROSS_COMPILE=')] \
            == cross_compile
        assert {
            'CC=/toolchain/clang',
            'CXX=/toolchain/clang++',
            'ARCH=' + target_cpu,
            'arch=' + ('arm' if target_cpu == 'arm64' else 'intel'),
            'SDKROOT=/sdk/MacOSX.sdk',
            'MACOSX_DEPLOYMENT_TARGET=11.0',
            'LIBRETRO_APPLE_ISYSROOT=/sdk/MacOSX.sdk',
            'LIBRETRO_APPLE_PLATFORM={}-apple-macos11.0'.format(target_cpu),
        } <= set(command)

    # Keep the target architecture override confined to macOS.
    assert cmake.count('ARCH=${CPU}') == osx_build.count('ARCH=${CPU}') == 1


def test_uae4arm_osx_arm64_generation(tmpdir):
    """Test UAE4ARM uses its Apple ARM platform and toolchain inputs."""
    addon_dir = generate_configured_addon(tmpdir, 'uae4arm')
    cmake = read_file(os.path.join(
        addon_dir, 'depends', 'common', 'uae4arm', 'CMakeLists.txt'))
    osx_build = cmake_section(
        cmake, 'elseif(CORE_SYSTEM_NAME STREQUAL osx)',
        'elseif(CORE_SYSTEM_NAME STREQUAL ios OR '
        'CORE_SYSTEM_NAME STREQUAL darwin_embedded)')

    assert ('if(CPU STREQUAL arm64)\n'
            '    set(ARCH arm)\n'
            '    set(PLATFORM osx-arm64)') in osx_build
    assert '-f Makefile.libretro' in osx_build
    assert 'CC=${CMAKE_C_COMPILER}' in osx_build
    assert 'CXX=${CMAKE_CXX_COMPILER}' in osx_build
    assert 'CC_AS=${CMAKE_C_COMPILER}' in osx_build
    assert 'LIBRETRO_APPLE_ISYSROOT=${CMAKE_OSX_SYSROOT}' in osx_build
    assert ('LIBRETRO_APPLE_PLATFORM=${CPU}-apple-macos'
            '${CMAKE_OSX_DEPLOYMENT_TARGET}') in osx_build
    assert 'platform=${PLATFORM}' in osx_build
    assert 'DEPS_PREFIX=${ADDON_DEPENDS_PATH}' in osx_build
    assert ('MINVERSION=-mmacosx-version-min='
            '${CMAKE_OSX_DEPLOYMENT_TARGET}') in osx_build

    # macOS does not override LIBRETRO_SONAME, so its source artifact resolves
    # to uae4arm_libretro.dylib via CMAKE_SHARED_LIBRARY_SUFFIX.
    assert ('set(LIBRETRO_SONAME '
            'uae4arm_libretro${CMAKE_SHARED_LIBRARY_SUFFIX})') in cmake


def test_jni_android_generation_unchanged(tmpdir):
    """Test a representative JNI core retains its ndk-build path."""
    addon_dir = generate_configured_addon(tmpdir, '2048')
    cmake = read_file(os.path.join(
        addon_dir, 'depends', 'common', '2048', 'CMakeLists.txt'))
    android_build = cmake_section(
        cmake, 'elseif(CORE_SYSTEM_NAME STREQUAL android)',
        'elseif(CORE_SYSTEM_NAME STREQUAL freebsd)')

    assert '${NDKROOT}/ndk-build' in android_build
    assert '-C jni' in android_build
    assert 'APP_ABI=${PLATFORM}' in android_build
    assert 'NDK_LIBS_OUT=${PROJECT_SOURCE_DIR}/${LIBRETRO_BINARY_DIR}' \
        in android_build
    assert ('&& cp ${PROJECT_SOURCE_DIR}/${LIBRETRO_BINARY_DIR}/'
            '${PLATFORM}/${LIBRETRO_JNISONAME}') in android_build
    assert 'CC=${CMAKE_C_COMPILER}' not in android_build
    assert 'CXX=${CMAKE_CXX_COMPILER}' not in android_build
    assert 'CC_AS=${CMAKE_C_COMPILER}' not in android_build


def test_direct_make_android_generation_unchanged(tmpdir):
    """Test an unrelated direct-Make core keeps its legacy Android block."""
    addon_dir = generate_configured_addon(tmpdir, 'moonlight')
    cmake = read_file(os.path.join(
        addon_dir, 'depends', 'common', 'moonlight', 'CMakeLists.txt'))
    android_build = cmake_section(
        cmake, 'elseif(CORE_SYSTEM_NAME STREQUAL android)',
        'elseif(CORE_SYSTEM_NAME STREQUAL freebsd)')

    assert android_build.splitlines() == [
        '',
        '  if(NOT NDKROOT)',
        '    message(FATAL_ERROR "${PROJECT_NAME} needs NDKROOT for Android. '
        'Missing Toolchain file?")',
        '  endif()',
        '  if(CPU STREQUAL armeabi-v7a)',
        '    set(PLATFORM android-armv7)',
        '  elseif(CPU STREQUAL i686)',
        '    set(PLATFORM x86)',
        '  else()',
        '    message(FATAL_ERROR "${PROJECT_NAME} needs Android ${CPU} build '
        'command in CMakeLists.txt!")',
        '  endif()',
        '  set(LIBRETRO_SONAME '
        'moonlight_libretro_android${CMAKE_SHARED_LIBRARY_SUFFIX})',
        '  get_filename_component(TOOLCHAIN_DIR ${CMAKE_C_COMPILER} DIRECTORY)',
        '  set(BUILD_COMMAND PATH=${TOOLCHAIN_DIR}:$ENV{PATH} $(MAKE)',
        '                                                     -C .',
        '                                                     -f Makefile',
        '                                                     ${build_job_count}',
        '                                                     ${LIBRETRO_DEBUG}',
        '                                                     GIT_VERSION=',
        '                                                     platform=${PLATFORM}',
        '                                                     )',
    ]
    assert 'arm64-v8a' not in android_build
    assert 'CC=${CMAKE_C_COMPILER}' not in android_build
    assert 'CXX=${CMAKE_CXX_COMPILER}' not in android_build
    assert 'CC_AS=${CMAKE_C_COMPILER}' not in android_build


def test_desktop_generation_unchanged(tmpdir):
    """Test an unrelated core retains its Windows and macOS generation."""
    addon_dir = generate_configured_addon(tmpdir, 'virtualjaguar')
    cmake = read_file(os.path.join(
        addon_dir, 'depends', 'common', 'virtualjaguar', 'CMakeLists.txt'))

    windows_build = cmake_section(
        cmake, 'if(CORE_SYSTEM_NAME STREQUAL windows)',
        'elseif(CORE_SYSTEM_NAME STREQUAL linux)')
    assert 'find_package(MinGW REQUIRED)' in windows_build
    assert 'set(MSYSTEM MINGW64)' in windows_build
    assert 'set(MSYSTEM MINGW32)' in windows_build
    assert 'set(BUILD_COMMAND ${MINGW_MAKE}' in windows_build
    assert '-f Makefile' in windows_build
    assert 'MSYSTEM=${MSYSTEM}' in windows_build
    assert 'platform=win' in windows_build

    osx_build = cmake_section(
        cmake, 'elseif(CORE_SYSTEM_NAME STREQUAL osx)',
        'elseif(CORE_SYSTEM_NAME STREQUAL ios OR '
        'CORE_SYSTEM_NAME STREQUAL darwin_embedded)')
    assert ('if(CPU STREQUAL arm64)\n'
            '    set(ARCH arm)') in osx_build
    assert ('elseif(CPU STREQUAL x86_64)\n'
            '    set(ARCH intel)\n'
            '    set(PLATFORM_CMAKE_OPTIONS BLITTER_SIMD=sse2)') in osx_build
    assert '-f Makefile' in osx_build
    assert 'CC=${CMAKE_C_COMPILER}' in osx_build
    assert 'CXX=${CMAKE_CXX_COMPILER}' in osx_build
    assert 'SDKROOT=${CMAKE_OSX_SYSROOT}' in osx_build
    assert 'MACOSX_DEPLOYMENT_TARGET=${CMAKE_OSX_DEPLOYMENT_TARGET}' \
        in osx_build
    assert 'platform=osx' in osx_build
    assert 'platform=${PLATFORM}' not in osx_build
    assert 'CC_AS=${CMAKE_C_COMPILER}' not in osx_build
