#!/usr/bin/env python3
"""Apply this fork's own changes onto an upstream idrive7-apps tree, then give
every app the version its own source justifies.

Run from the repository root, on a tree that is exactly upstream's head:

    python3 zh-apps-kit/patch.py

It changes nine things and nothing else:

1. kit/localization/credit.zh-CN.json: the fork's credit file (Translation by:
   LEON HAU, corner + settings + comment), copied over upstream's.
2. apps/live_adjustments/bm3_profiles.js: the ROMs in ROMS added to the
   multimap profile list, each after the last entry of its own series
   (F4C9L8G7B after F4C9L8G*, R4C9H6K5B after R4C9H6K*).
3. apps/live_adjustments/bm3_protocol.js: identify() reads the marker three
   ways: the dynamic DID, then 0x23 straight from the marker address (upstream's
   own fallback), then config.bm3RomFallback. A DME whose flash is read-locked
   refuses 0x23 as well (NRC 33, or 31), so without the third tier it fails
   the BM3 tab.
4. apps/live_adjustments/app.json: config.bm3RomFallback = ROMS[-1] (the unit
   the fallback names by default).
5. mgu-repo.json: the unit's build gets --language zh-CN, so every app the car
   builds from this branch is Chinese.
6. kit/tools/test_zh.py: the credit it asserts is the fork's.
7. kit/tools/test_bm3_protocol.js: the bundled-profile count it asserts is the
   number of ROMs this branch lists, not upstream's.
8. every apps/<id>/app.json: the version follows the app's own source, not the
   calendar. An app whose tree on the published zh-apps branch is what this run
   would write again keeps its published number; an app whose source changed
   goes one patch above whichever is newer, upstream's number or the published
   one. leon_skin and mic_calib_pro are this fork's own apps, absent upstream:
   their number is the one zh-apps-kit declares (see FORK_APPS), never bumped
   behind someone's back. Version stays strictly three integers.
9. kit/tools/localize.py: package_version() keeps the plain x.y.z, without
   upstream's -<language>.<revision> suffix (see build_version()).

Every step is idempotent and deterministic. A step whose upstream anchors have
moved stops the run with exit 1 and says which file — that is the review point
for an upstream change, not something to paper over. After the steps, the tree
is re-read and the run fails if a ROM, the fallback or one of the three tiers is
missing, so a half-applied tree is never pushed to the branch the car updates
from.
"""

import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile

KIT = pathlib.Path(__file__).resolve().parent
ROOT = KIT.parent

# Every ROM whose marker read a flash-locked DME refuses (NRC 33). All of them
# go into the profile list; the last one is the fallback the app ships naming.
ROMS = ("F4C9L8G7B", "R4C9H6K5B")
ROM = ROMS[-1]
ROM_ANCHOR = "F4C9L8G06"
FALLBACK_KEY = "bm3RomFallback"
CREDIT = "Translation by: LEON HAU"

# The line build_version() writes into localize.py's package_version(), and that
# verify() looks for: it marks the tree whose builds keep a plain x.y.z.
VERSION_MARKER = "# zh-apps-kit: builds keep the plain x.y.z the Store compares."

APP_ID = "live_adjustments"

# Apps that exist only in this fork: upstream's tree has no apps/<id>, so there
# is no upstream number to follow and bump_versions keeps whatever the kit's own
# app.json declares. A payload change without a number change would never reach
# the car, so that combination stops the run instead of shipping quietly.
FORK_APPS = ("leon_skin", "mic_calib_pro")

# Where to read the version this fork already publishes. The workflow points it
# at the zh-apps commit it just fetched; a local run falls back to the remote
# tracking refs that usually exist.
PUBLISHED_REF_ENV = "ZH_PUBLISHED_REF"
PUBLISHED_REFS = ("origin/zh-apps", "mine/zh-apps")


def fail(message):
    print("zh-apps-kit: " + message, file=sys.stderr)
    sys.exit(1)


def read(path):
    return path.read_text(encoding="utf-8")


def write(path, text):
    path.write_text(text, encoding="utf-8")


def credit():
    """kit/localization/credit.zh-CN.json: the fork's file, byte for byte."""
    src = KIT / "credit.zh-CN.json"
    dst = ROOT / "kit" / "localization" / "credit.zh-CN.json"
    want = read(src)
    doc = json.loads(want)
    if doc.get("corner") != CREDIT:
        fail("zh-apps-kit/credit.zh-CN.json's corner is not %r" % CREDIT)
    if not dst.is_file():
        fail("kit/localization/credit.zh-CN.json is not in the upstream tree")
    if read(dst) != want:
        write(dst, want)
        return "credit.zh-CN.json replaced"
    return "credit.zh-CN.json already the fork's"


def insert_rom(text, rom):
    """Put one ROM after the last entry of its own series (ROM minus last two).

    Returns (text, inserted). A series that is not in the list yet falls back to
    the known F4C9L8G anchor, which keeps an upstream reshuffle visible as a
    failure rather than a silent wrong layout."""
    if '"%s"' % rom in text:
        return text, False
    stem = rom[:-2]
    siblings = list(re.finditer(
        r'(?m)^([ \t]*)"%s[0-9A-Za-z]{2}",[ \t]*$' % re.escape(stem), text))
    if siblings:
        last = siblings[-1]
        insert = "\n%s\"%s\"," % (last.group(1), rom)
        return text[:last.end()] + insert + text[last.end():], True
    anchor = re.search(r'(?m)^([ \t]*)"%s",[ \t]*$' % ROM_ANCHOR, text)
    if not anchor:
        fail("bm3_profiles.js: no \"" + ROM_ANCHOR + "\" line to insert " + rom + " after")
    insert = "%s\n%s\"%s\"," % (anchor.group(0), anchor.group(1), rom)
    return text[:anchor.start()] + insert + text[anchor.end():], True


def rom_list():
    """bm3_profiles.js: every ROM in ROMS in the layouts list."""
    path = ROOT / "apps" / APP_ID / "bm3_profiles.js"
    text = read(path)
    added, present = [], []
    for rom in ROMS:
        text, ok = insert_rom(text, rom)
        (added if ok else present).append(rom)
    if not added:
        return "bm3_profiles.js already lists " + ", ".join(ROMS)
    write(path, text)
    return "bm3_profiles.js: " + ", ".join(added) + " added"


def protocol_fallback():
    """bm3_protocol.js: identify() gets a third way to find the ROM.

    Upstream reads the marker through the dynamic DID and, when the DME refuses
    that, straight from the marker address with 0x23; a refusal there is still a
    failure. A unit whose flash is read-locked refuses 0x23 as well (NRC 33, or
    31 for an address outside the readable range), yet its RAM map variable reads
    and writes without security. So the fork adds the last tier: the ROM named in
    config.<FALLBACK_KEY>, used only when 0x23 is refused too."""
    path = ROOT / "apps" / APP_ID / "bm3_protocol.js"
    text = read(path)
    if FALLBACK_KEY in text:
        return "bm3_protocol.js already falls back to config." + FALLBACK_KEY
    lines = text.splitlines(keepends=True)
    guard = None
    for i, line in enumerate(lines):
        if line.strip() == "if (!/^DME rejected (2C|22)/.test(e.message)) throw e;":
            guard = i
            break
    if guard is None:
        fail("bm3_protocol.js: identify()'s 0x23 fallback moved (no DME rejected (2C|22) guard)")
    outer = " " * (len(lines[guard]) - len(lines[guard].lstrip()))
    # The rest of the catch block: every line up to the one that closes it at the
    # guard's own indent. Upstream has written the marker read as one assignment
    # (2026-12: through _readMarkerDirect, which retries the 0x23 read in pieces)
    # and earlier as two lines; wrapping whatever is there covers both.
    end = None
    for i in range(guard + 1, len(lines)):
        if lines[i].rstrip("\r\n") == outer + "}":
            end = i
            break
    if end is None or end == guard + 1:
        fail("bm3_protocol.js: identify()'s refusal guard does not open a catch block to wrap")
    body = lines[guard + 1:end]
    if "markerDataRom" not in "".join(body) or not any(
            "0x23" in line or "_readMarkerDirect" in line for line in body):
        fail("bm3_protocol.js: the catch block after the refusal guard is not the 0x23 marker read")
    indented = ["    " + line if line.strip() else line for line in body]
    inner = outer + "    "
    replacement = (
        [lines[guard], outer + "try {\n"] + indented +
        [outer + "} catch (refused) {\n",
         inner + "// 0x23 refused too (NRC 33, or 31 for an address outside the readable\n",
         inner + "// range): the flash is read-locked, so no marker of any layout can be read.\n",
         inner + "// The RAM map variable still reads and writes without security, so name\n",
         inner + "// the ROM this unit is known to run instead of failing the BM3 tab.\n",
         inner + "if (!/^DME rejected (23|the marker reads)/.test(refused.message)) throw refused;\n",
         inner + "const fallback = this.config.%s;\n" % FALLBACK_KEY,
         inner + "if (!fallback || !this.profiles[fallback]) throw refused;\n",
         inner + "rom = fallback;\n",
         outer + "}\n"]
    )
    lines[guard:end + 1] = replacement
    write(path, "".join(lines))
    return "bm3_protocol.js: identify() falls back to config.%s after 0x23" % FALLBACK_KEY


def app_config():
    """app.json: config.bm3RomFallback, the ROM the fallback names."""
    path = ROOT / "apps" / APP_ID / "app.json"
    doc = json.loads(read(path))
    config = doc.setdefault("config", {})
    if config.get(FALLBACK_KEY) == ROM:
        return "app.json already names " + ROM
    config[FALLBACK_KEY] = ROM
    write(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    return "app.json: config.%s = %s" % (FALLBACK_KEY, ROM)


def repo_language():
    """mgu-repo.json: the unit's build asks build.py for Chinese.

    Upstream builds every app with `python3 kit/tools/build.py <id>` and gets
    English. The head unit runs what mgu-repo.json names, so the language has to
    be in the args there, not in a command someone remembers to type."""
    path = ROOT / "mgu-repo.json"
    doc = json.loads(read(path))
    apps = doc.get("apps") or {}
    build = apps.get("build") or {}
    want = ["{id}", "--language", "zh-CN"]
    if build.get("args") == want:
        return "mgu-repo.json already builds zh-CN"
    build["args"] = want
    apps["build"] = build
    doc["apps"] = apps
    write(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    return "mgu-repo.json: build args " + " ".join(want)


def build_version():
    """kit/tools/localize.py: a localised build keeps the plain x.y.z version.

    Upstream's kit appends the language and a revision to the version of every
    translated build ("0.9.3-zh.cn.5", the revision from locale-revisions.json).
    The MGU Store compares the version an installed app carries in
    source/package.json with its catalog entry by splitting it on dots and
    turning every part into a number (js/catalog.js, compareVersions): the
    suffix makes a part NaN, the comparison then says the installed build is
    newer than every catalog entry, and the Store never offers the update —
    the car stays on the first Chinese build it ever installed. Its build step
    also insists the finished package is named <id>@<catalog version>.tgz
    (build.js), which a suffixed version breaks, so even a forced install
    could not run.

    The fork bumps the version on every run (bump_versions()), so the suffix
    has nothing left to tell apart: the build keeps the number the catalog
    names."""
    path = ROOT / "kit" / "tools" / "localize.py"
    marker = VERSION_MARKER
    block = "\n".join(
        ["def package_version(version, language):",
         "    " + marker,
         "    # Upstream appended -<language>.<revision> here. The Store's version",
         "    # comparison reads x.y.z only (NaN made the installed build look newer),",
         "    # and its build names the package <id>@<version>.tgz, so the suffix",
         "    # blocked both the update offer and the install.",
         "    return version",
         ""]
    )
    text = read(path)
    if marker in text:
        return "localize.py already builds the plain x.y.z"
    pattern = re.compile(r"def package_version\(version, language\):\n(?:    [^\n]*\n)+")
    replaced, count = pattern.subn(block, text, count=1)
    if count == 0:
        fail("localize.py: package_version() not found; upstream changed it, review needed")
    write(path, replaced)
    return "localize.py: package_version() keeps x.y.z (no -zh.cn.N suffix)"


def plain_version_assert():
    """kit/tools/test_zh.py: it asserts a build keeps x.y.z, the fork's rule.

    Upstream asserts spec['version'] == original['version'] + '-<lang>.<rev>'
    because the kit appends the suffix; after build_version() that assertion
    fails the workflow's sanity step for a deliberate change."""
    path = ROOT / "kit" / "tools" / "test_zh.py"
    if not path.is_file():
        return "test_zh.py not in this tree"
    text = read(path)
    want = ("        # zh-apps-kit: the built version keeps the plain x.y.z the Store compares.\n"
            "        assert spec['version'] == original['version'], (manifest, language, spec['version'])\n")
    if want in text:
        return "test_zh.py already asserts the plain x.y.z"
    pattern = re.compile(
        r"        suffix = '' if language == 'en'[^\n]*\n"
        r"        assert spec\['version'\] == original\['version'\] \+ suffix[^\n]*\n")
    replaced, count = pattern.subn(want, text, count=1)
    if count == 0:
        return "test_zh.py: no version-suffix assertion found; left alone for review"
    write(path, replaced)
    return "test_zh.py: version assertion expects the plain x.y.z"


def test_expectations():
    """kit/tools/test_zh.py: the credit it asserts is the fork's, not upstream's.

    Upstream's copy pins the translator's own corner/settings/comment strings (a
    GitHub link among them), so leaving it alone turns the sanity step red for a
    change that is deliberate. The assertion block is rewritten from the fork's
    credit file, so it cannot drift from what the build injects."""
    path = ROOT / "kit" / "tools" / "test_zh.py"
    if not path.is_file():
        return "test_zh.py not in this tree"
    doc = json.loads(read(KIT / "credit.zh-CN.json"))
    block = "\n".join(
        ["credit = zh_credit()",
         "assert credit['corner'] == %r" % doc["corner"],
         "assert credit['settingsTitle'] == %r" % doc["settingsTitle"],
         "assert credit['settingsLink'] == %r" % doc["settingsLink"],
         "assert credit['comment'] == ["]
        + ["    %r," % line for line in doc["comment"]]
        + ["]"]
    ) + "\n"
    text = read(path)
    if block in text:
        return "test_zh.py already asserts the fork's credit"
    pattern = re.compile(
        r"credit = zh_credit\(\)\n"
        r"(?:assert credit\[[^\]]*\] == [^\n]*\n)+"
        r"assert credit\['comment'\] == \[\n"
        r"(?:[^\n]*\n)*?"
        r"\]\n"
    )
    replaced, count = pattern.subn(block, text, count=1)
    if count == 0:
        return "test_zh.py: no credit block found; left alone for review"
    write(path, replaced)
    return "test_zh.py: credit assertions rewritten from the fork's credit file"


def profile_count():
    """kit/tools/test_bm3_protocol.js: the bundled-profile count matches the list.

    Upstream asserts the profile list has a fixed number of entries; this fork
    lists more ROMs, so the number is recomputed from the file the assertion is
    about instead of being left red."""
    profiles = read(ROOT / "apps" / APP_ID / "bm3_profiles.js")
    count = 0
    for block in re.findall(r'"roms"\s*:\s*\[([^\]]*)\]', profiles):
        # Every quoted entry becomes a profile key: most are nine characters, a few
        # are six ("011000"), and bm3_profiles.js builds one profile per entry.
        count += len(re.findall(r'"[0-9A-Z]+"', block))
    if not count:
        fail("bm3_profiles.js: no \"roms\" arrays to count")
    path = ROOT / "kit" / "tools" / "test_bm3_protocol.js"
    if not path.is_file():
        return "test_bm3_protocol.js not in this tree"
    text = read(path)
    want = "assert.strictEqual(Object.keys(bundled).length, %d);" % count
    if want in text:
        return "test_bm3_protocol.js already expects %d layouts" % count
    replaced, found = re.subn(
        r"assert\.strictEqual\(Object\.keys\(bundled\)\.length, \d+\);", want, text, count=1)
    if found == 0:
        return "test_bm3_protocol.js: no bundled-count assertion found; left alone for review"
    write(path, replaced)
    return "test_bm3_protocol.js: bundled count %d layouts" % count


def leon_app():
    """apps/leon_skin: this fork's dashboard skin, injected from zh-apps-kit.

    Upstream's tree is reset every run, so the skin cannot live in apps/ - it
    would be removed with the reset. Its payload sits in zh-apps-kit/leon_skin/
    (already built: the flat .js the runtime loads, icon, manifest, the packed
    hud data as hud.pack, and the label translations build.py needs) and is
    copied into apps/leon_skin/ here. build.py copies the .js flat, takes the
    committed hud.pack as it is, so the car builds it like any other app."""
    src = KIT / "leon_skin"
    if not (src / "app.json").is_file():
        fail("zh-apps-kit/leon_skin/app.json is missing: the skin payload is not in this tree")
    dst = ROOT / "apps" / "leon_skin"
    copied = 0
    dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.iterdir()):
        if item.name == "locale-extra.json":
            continue
        if item.is_file():
            target = dst / item.name
            if not target.is_file() or target.read_bytes() != item.read_bytes():
                shutil.copyfile(item, target)
                copied += 1
    if not (dst / "hud.pack").is_file():
        fail("apps/leon_skin/hud.pack is missing after copying the payload")
    return "apps/leon_skin: %d file(s) written from zh-apps-kit/leon_skin" % copied


def mic_app():
    """apps/mic_calib_pro: the fork's microphone calibration app, injected from zh-apps-kit.

    Like leon_skin, the app cannot live in apps/ of a tree that is reset every
    run: its payload sits in zh-apps-kit/mic_calib_pro/ (the loose own JS, the
    app.json spec and the icon) and is copied into apps/mic_calib_pro/ here.
    The shared kit runtime the JS requires is copied by build.py from kit/
    runtime, so this payload carries no kit/ copy of its own."""
    src = KIT / "mic_calib_pro"
    if not (src / "app.json").is_file():
        fail("zh-apps-kit/mic_calib_pro/app.json is missing: the mic payload is not in this tree")
    dst = ROOT / "apps" / "mic_calib_pro"
    copied = 0
    dst.mkdir(parents=True, exist_ok=True)
    for item in sorted(src.iterdir()):
        if item.name == "locale-extra.json":
            continue
        if item.is_file():
            target = dst / item.name
            if not target.is_file() or target.read_bytes() != item.read_bytes():
                shutil.copyfile(item, target)
                copied += 1
    for name in ("app.js", "app.json", "icon.png"):
        if not (dst / name).is_file():
            fail("apps/mic_calib_pro/%s is missing after copying" % name)
    return "apps/mic_calib_pro: %d file(s) written from zh-apps-kit/mic_calib_pro" % copied


def leon_locale():
    """kit/runtime/locales/zh-CN.json: the skin's settings labels, translated.

    build.py localizes every label and option through this dictionary, so a
    label it does not know stays English (that is how the skin first shipped
    half translated). The entries are added only when absent: upstream's own
    translations are never overwritten."""
    path = ROOT / "kit" / "runtime" / "locales" / "zh-CN.json"
    if not path.is_file():
        fail("kit/runtime/locales/zh-CN.json is not in the upstream tree")
    doc = json.loads(read(path))
    extra = json.loads(read(KIT / "leon_skin" / "locale-extra.json"))
    added = [key for key, value in extra.items() if key not in doc]
    if not added:
        return "kit/runtime/locales/zh-CN.json already carries the skin's labels"
    for key in added:
        doc[key] = extra[key]
    write(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    return "kit/runtime/locales/zh-CN.json: %d skin label(s) added" % len(added)


def zh_atlas():
    """kit/runtime/fonts/cjk.json: the UI atlas with this fork's own glyphs.

    Upstream bakes one atlas from its own dictionary. The skin's settings labels
    and its EVA HUD kanji (非常事態, 冷却過熱, 保时捷 ...) are not in it, and
    canvas.js draws a glyph the atlas lacks as '?'. The kit ships the same font
    at the same size 40 with the same ascent/descent, baked as a superset of
    upstream's (zh-apps-kit/fonts/cjk-zh-CN.json): no text moves, the missing
    characters simply draw. test_zh.py then checks the catalog against it."""
    src = KIT / "fonts" / "cjk-zh-CN.json"
    dst = ROOT / "kit" / "runtime" / "fonts" / "cjk.json"
    if not src.is_file():
        fail("zh-apps-kit/fonts/cjk-zh-CN.json is missing: the fork atlas is not in this tree")
    if not dst.is_file():
        fail("kit/runtime/fonts/cjk.json is not in the upstream tree")
    want = read(src)
    doc = json.loads(want)
    if doc.get("family") != "cjk":
        fail("zh-apps-kit/fonts/cjk-zh-CN.json is not a cjk atlas")
    if read(dst) == want:
        return "kit/runtime/fonts/cjk.json already carries the fork atlas"
    write(dst, want)
    return "kit/runtime/fonts/cjk.json: %d-glyph fork atlas installed" % len(doc["sizes"][0]["glyphs"])


def repo_credits():
    """kit/tools/build.py: an app that names its own credit keeps it.

    Upstream writes the project credit into every app's settings (hardcoded).
    The skin's credit rows are its name and its Chinese description, which is
    what its manifest carries under credits; every other app has none and keeps
    upstream's two strings."""
    path = ROOT / "kit" / "tools" / "build.py"
    text = read(path)
    if "zh-apps-kit: an app that names its own credit keeps it" in text:
        return "build.py already keeps an app's own credit"
    original = ("        strings[repo_title] = 'iDrive 7 custom apps'\n"
                "        strings[repo_link] = 'GitHub cauliflowermossgrape · github.com/cauliflowermossgrape/idrive7-apps'\n")
    if original not in text:
        fail("build.py: the REPO_CREDITS lines moved; upstream changed them, review needed")
    replacement = ("        # zh-apps-kit: an app that names its own credit keeps it (the skin);\n"
                   "        # every other app has no credits and keeps the project's two strings.\n"
                   "        own = spec.get('credits') or {}\n"
                   "        strings[repo_title] = own.get('title') or 'iDrive 7 custom apps'\n"
                   "        strings[repo_link] = own.get('text') or 'GitHub cauliflowermossgrape · github.com/cauliflowermossgrape/idrive7-apps'\n")
    write(path, text.replace(original, replacement, 1))
    return "build.py: REPO_CREDITS now prefers the app's own credit"


# The name each app carries in the Store, in Chinese. The base title stays
# upstream's English: the Store's i18n.text() shows texts[<language>] when the
# car's HMI language has one, so a zh-CN entry here is what makes the row
# Chinese, and an English user still reads the upstream title.
#
# The name itself is read from kit/runtime/locales/zh-CN.json, the dictionary the
# build localizes every app's own title with: the Store row then reads exactly
# what the app calls itself once installed ("Transmission Config" -> 变速箱配置).
# The second string is the description, which the dictionary does not carry.
ZH_DESCRIPTIONS = {
    "ambient_config": "车内氛围灯颜色与模式",
    "brake_test": "制动距离与减速 G 值",
    "car_vitals": "水温、油温、油压与蓄电池电压",
    "doom": "经典 FPS，车机上玩",
    "draggy": "0-100、弹射起步与圈速计时",
    "dtc_scanner": "读取与清除 DTC",
    "dyno": "按加速数据推算轮上功率",
    "edrive": "电机与电池实时数据",
    "gforce": "纵向与横向加速度",
    "live_adjustments": "BM3 配置与刷写状态",
    "live_data": "发动机参数实时曲线",
    "redline": "接近红线时提醒",
    "service": "保养项目与里程提醒",
    "warmup": "冷车暖机与限转提醒",
    "zf8hp": "ZF 8HP 换挡与油温",
    "leon_skin": "GT3 / Porsche / TEST 三套仪表盘",
    "mic_calib_pro": "RAM01 麦克风校准：DTC 预检后逐秒读取增益偏移",
}

# The head-unit tools' names live in mgu-repo.json, not in an app.json, and the
# apps' dictionary does not translate them; their rows keep these two.
TOOL_TITLES = {
    "idrive7-renderd": ("GPU 渲染器", "应用自己的 GPU 渲染器，60 fps 绘制，随应用一起安装"),
    "mgu-inputgate": ("按键网关", "把 iDrive 旋钮交给应用使用，下次启动加载"),
}


def zh_names():
    """The app title -> its Chinese name, from the dictionary the build localizes
    every title with. Empty when the dictionary is not in the tree."""
    path = ROOT / "kit" / "runtime" / "locales" / "zh-CN.json"
    if not path.is_file():
        return {}
    return json.loads(read(path))


def zh_titles():
    """apps/<id>/app.json: the app's Chinese name for the Store.

    The name is the one the build puts into the app itself (the same zh-CN
    dictionary), so the Store row and the installed app never disagree. Added
    only when the app carries no zh-CN title yet: an upstream translation is
    never overwritten. The Store reads the entry straight from app.json
    (mgu-updater's sources.js, pick('texts')), so it lands on the car's next poll
    with no rebuild."""
    names = zh_names()
    added = []
    for manifest in sorted((ROOT / "apps").glob("*/app.json")):
        doc = json.loads(read(manifest))
        app_id = doc.get("id") or manifest.parent.name
        title = doc.get("title") or ""
        chinese = names.get(title)
        if not chinese:
            continue
        texts = doc.get("texts")
        if not isinstance(texts, dict):
            texts = {}
        zh = texts.get("zh-CN")
        if isinstance(zh, dict) and zh.get("title"):
            continue
        texts["zh-CN"] = {"title": chinese, "description": ZH_DESCRIPTIONS.get(app_id, "")}
        doc["texts"] = texts
        write(manifest, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        added.append("%s=%s" % (app_id, chinese))
    if not added:
        return "every app already names itself in Chinese"
    return "%d app(s) named in Chinese: %s" % (len(added), ", ".join(added))


def zh_tools():
    """mgu-repo.json: the head-unit tools' Chinese names for the Store.

    A tool's title lives in mgu-repo.json itself (sources.js picks title and
    texts from the repo entry), so this is the only place its row can be named
    in Chinese."""
    path = ROOT / "mgu-repo.json"
    if not path.is_file():
        fail("mgu-repo.json is not in the upstream tree")
    doc = json.loads(read(path))
    added = []
    for entry in doc.get("tools") or []:
        names = TOOL_TITLES.get(entry.get("id"))
        if not names:
            continue
        texts = entry.get("texts")
        if not isinstance(texts, dict):
            texts = {}
        zh = texts.get("zh-CN")
        if isinstance(zh, dict) and zh.get("title"):
            continue
        texts["zh-CN"] = {"title": names[0], "description": names[1]}
        entry["texts"] = texts
        added.append(entry["id"])
    if not added:
        return "every tool already names itself in Chinese"
    write(path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    return "%d tool(s) named in Chinese: %s" % (len(added), ", ".join(added))


def verify():
    """Re-read what was written: every tier, every ROM and the fallback must be there.

    The car updates from this branch, so a half-applied tree would ship a BM3 tab
    that cannot identify its ROM. This runs on the finished tree and fails the run
    before anything is pushed."""
    protocol = read(ROOT / "apps" / APP_ID / "bm3_protocol.js")
    markers = ["DME rejected (2C|22)", "DME rejected 23", FALLBACK_KEY, "markerDataRom"]
    missing = [marker for marker in markers if marker not in protocol]
    if missing:
        fail("bm3_protocol.js: identify() lacks " + ", ".join(missing) + " after patching")
    profiles = read(ROOT / "apps" / APP_ID / "bm3_profiles.js")
    for rom in ROMS:
        if '"%s"' % rom not in profiles:
            fail("bm3_profiles.js: %s is not listed after patching" % rom)
    config = json.loads(read(ROOT / "apps" / APP_ID / "app.json")).get("config") or {}
    if config.get(FALLBACK_KEY) != ROM:
        fail("app.json: config.%s is not %s after patching" % (FALLBACK_KEY, ROM))
    localize = read(ROOT / "kit" / "tools" / "localize.py")
    if VERSION_MARKER not in localize:
        fail("localize.py: package_version() still appends a language suffix; the Store cannot compare that version")
    skin = ROOT / "apps" / "leon_skin"
    for name in ("app.json", "hud.pack", "icon.png", "app.js"):
        if not (skin / name).is_file():
            fail("apps/leon_skin: %s is missing after patching" % name)
    mic = ROOT / "apps" / "mic_calib_pro"
    for name in ("app.json", "app.js", "ram.js", "view.js", "icon.png"):
        if not (mic / name).is_file():
            fail("apps/mic_calib_pro: %s is missing after patching" % name)
    labels = json.loads(read(ROOT / "kit" / "runtime" / "locales" / "zh-CN.json"))
    for key in ("Full-screen alerts", "OVERBOOST: boost at", "LEON Skin"):
        if key not in labels:
            fail("kit/runtime/locales/zh-CN.json: %r is not translated after patching" % key)
    if "zh-apps-kit: an app that names its own credit keeps it" not in read(ROOT / "kit" / "tools" / "build.py"):
        fail("build.py: the app's own credit is not honoured after patching")
    names = zh_names()
    for manifest in sorted((ROOT / "apps").glob("*/app.json")):
        doc = json.loads(read(manifest))
        if (doc.get("title") or "") not in names:
            continue
        shown = (doc.get("texts") or {}).get("zh-CN") or {}
        if not shown.get("title"):
            fail("%s: no zh-CN title after patching" % manifest.relative_to(ROOT))
    tools = json.loads(read(ROOT / "mgu-repo.json")).get("tools") or []
    for entry in tools:
        if entry.get("id") in TOOL_TITLES and not ((entry.get("texts") or {}).get("zh-CN") or {}).get("title"):
            fail("mgu-repo.json: %s has no zh-CN title after patching" % entry.get("id"))
    return "three tiers, %d ROMs, %s, plain build versions, the skin and every Chinese name verified" % (len(ROMS), ROM)


def version_tuple(text):
    """x.y.z -> (x, y, z); anything else -> None. Three integers is the only form
    the store compares, and the build appends its own -zh.cn.N suffix later."""
    parts = str(text).split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def git_binary():
    """git from PATH, or the usual Windows install when PATH does not carry it."""
    found = shutil.which("git")
    if found:
        return found
    fallback = r"C:\Program Files\Git\cmd\git.exe"
    return fallback if os.name == "nt" and os.path.exists(fallback) else ""


def published_version(app_id):
    """The version this fork already publishes for app_id, or '' when unknown.

    A fork-only fix does not move upstream's version, so bumping from upstream
    alone would ship new code under the old number and the car's store would
    never offer it."""
    git = git_binary()
    if not git:
        return ""
    refs = [os.environ.get(PUBLISHED_REF_ENV)] + list(PUBLISHED_REFS)
    for ref in refs:
        if not ref:
            continue
        try:
            show = subprocess.run(
                [git, "-C", str(ROOT), "show", "%s:apps/%s/app.json" % (ref, app_id)],
                capture_output=True, text=True)
        except OSError:
            return ""
        if show.returncode != 0:
            continue
        try:
            return str(json.loads(show.stdout).get("version") or "")
        except ValueError:
            continue
    return ""


def commit_message(ref):
    """Full message of the published zh-apps commit, or '' when unknown."""
    git = git_binary()
    if not git or not ref:
        return ""
    run = subprocess.run(
        [git, "-C", str(ROOT), "show", "-s", "--format=%B", ref],
        capture_output=True, text=True)
    return run.stdout if run.returncode == 0 else ""


def upstream_base_sha(message):
    """Short upstream SHA recorded in a published commit message, if any."""
    match = re.search(r"upstream\s+([0-9a-f]{7,40})", message)
    return match.group(1) if match else ""


def published_refs():
    """Refs that may hold the tree this fork already published, newest first."""
    git = git_binary()
    if not git:
        return []
    found = []
    for ref in [os.environ.get(PUBLISHED_REF_ENV)] + list(PUBLISHED_REFS):
        if not ref or ref in found:
            continue
        check = subprocess.run(
            [git, "-C", str(ROOT), "rev-parse", "--verify", "--quiet", ref + "^{commit}"],
            capture_output=True, text=True)
        if check.returncode == 0:
            found.append(ref)
    return found


def published_tree(app_id):
    """apps/<id>/ exactly as the fork last published it, {name: bytes}, or None.

    Read through git archive so the comparison costs nothing but the app's own
    files and works on the shallow single-commit fetch the workflow makes."""
    git = git_binary()
    if not git:
        return None
    for ref in published_refs():
        arch = subprocess.run(
            [git, "-C", str(ROOT), "archive", "--format=tar", ref, "--", "apps/" + app_id],
            capture_output=True)
        if arch.returncode != 0 or not arch.stdout:
            continue
        files = {}
        try:
            with tarfile.open(fileobj=io.BytesIO(arch.stdout)) as archive:
                for member in archive.getmembers():
                    if not member.isfile():
                        continue
                    parts = member.name.split("/", 2)
                    if len(parts) != 3:
                        continue
                    handle = archive.extractfile(member)
                    if handle is not None:
                        files[parts[2]] = handle.read()
        except tarfile.TarError:
            continue
        if files:
            return files
    return None


def local_tree(app_id):
    """apps/<id>/ as this run just wrote it, {name: bytes}."""
    folder = ROOT / "apps" / app_id
    files = {}
    if not folder.is_dir():
        return files
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            files[path.relative_to(folder).as_posix()] = path.read_bytes()
    return files


def blank_version(name, payload):
    """app.json with its version field emptied, so a number change is not content.

    Line endings are levelled first: a file committed through .gitattributes
    stores LF in the blob while a copy made on Windows still carries CRLF, and
    that difference alone is not a change the car would ever see."""
    payload = payload.replace(b"\r\n", b"\n")
    if name != "app.json":
        return payload
    try:
        doc = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return payload
    if not isinstance(doc, dict) or "version" not in doc:
        return payload
    doc["version"] = ""
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")


def content_fingerprint(files):
    """One hash over every file name and byte, with the version left out."""
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(name.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(blank_version(name, files[name])).digest())
    return digest.hexdigest()


def bump_versions(upstream_moved):
    """Give each app the version its own source justifies.

    The published zh-apps branch is the reference: an app whose apps/<id>/ tree
    is byte for byte what the branch already carries keeps its published number,
    whatever upstream changed elsewhere in the repo. An app that did change goes
    one patch above whichever is newer, upstream's number or the published one -
    so a real upstream update still publishes, and an idle rerun does not invent
    an update the car would show for nothing.

    This fork's own apps are the exception (FORK_APPS): no upstream number to
    follow, so the number the kit declares is the number that ships, and only an
    edit to zh-apps-kit/<id>/app.json moves it."""
    lines = []
    blind = []
    for manifest in sorted((ROOT / "apps").glob("*/app.json")):
        doc = json.loads(read(manifest))
        app_id = doc.get("id") or manifest.parent.name
        version = str(doc.get("version") or "")
        base = version_tuple(version)
        if base is None:
            fail("%s version %r is not x.y.z" % (manifest.relative_to(ROOT), version))
        published_text = published_version(app_id)
        published = version_tuple(published_text)
        previous = published_tree(app_id)
        if previous is None:
            # No published tree to compare against: fall back to the old rule,
            # which at least never bumps twice for the same upstream commit.
            same = not upstream_moved
            blind.append(app_id)
        else:
            same = content_fingerprint(previous) == content_fingerprint(local_tree(app_id))
        if app_id in FORK_APPS:
            new = "%d.%d.%d" % base
            if previous is not None and not same and published == base:
                fail("%s changed but still declares %s; bump its version in "
                     "zh-apps-kit/%s/app.json" % (app_id, version, app_id))
            note = "kit version" if same else "kit version, payload changed"
        elif same and published:
            new = "%d.%d.%d" % published
            note = "unchanged"
        elif same:
            new = "%d.%d.%d" % base
            note = "unchanged, nothing published"
        else:
            highest = base if not published or base > published else published
            new = "%d.%d.%d" % (highest[0], highest[1], highest[2] + 1)
            note = "source changed"
        doc["version"] = new
        write(manifest, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        lines.append("%s %s -> %s (%s)" % (app_id, version, new, note))
    if not lines:
        fail("no apps/<id>/app.json found: run this at the repository root")
    if blind:
        print("zh-apps-kit: no published tree to compare, kept the upstream rule for: "
              + ", ".join(blind))
    return lines


def main():
    if not (ROOT / "kit" / "tools" / "build.py").is_file():
        fail("run this at the repository root (kit/tools/build.py not found)")
    steps = [credit(), rom_list(), protocol_fallback(), app_config(), repo_language(),
             build_version(), plain_version_assert(), test_expectations(), profile_count(),
             leon_app(), mic_app(), leon_locale(), zh_atlas(), zh_titles(), zh_tools(), repo_credits()]
    for step in steps:
        print("zh-apps-kit: " + step)
    published_ref = os.environ.get(PUBLISHED_REF_ENV)
    recorded_sha = upstream_base_sha(commit_message(published_ref))
    git = git_binary()
    current_sha = ""
    if git:
        head = subprocess.run(
            [git, "-C", str(ROOT), "rev-parse", "--short=7", "HEAD"],
            capture_output=True, text=True)
        if head.returncode == 0:
            current_sha = head.stdout.strip()
    upstream_moved = (not recorded_sha) or (not current_sha) or (recorded_sha != current_sha)
    if upstream_moved:
        print("zh-apps-kit: upstream moved since last publish; each version follows its own source")
    else:
        print("zh-apps-kit: upstream unchanged; only a changed source gets a new version")
    bumped = bump_versions(upstream_moved)
    print("zh-apps-kit: %d apps checked" % len(bumped))
    for line in bumped:
        print("  " + line)
    print("zh-apps-kit: " + verify())


if __name__ == "__main__":
    main()
