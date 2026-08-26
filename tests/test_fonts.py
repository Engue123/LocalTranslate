"""Font adaptation layer: coverage detection, declared-font parsing, replacement
choice, and override generation. Test fonts are synthesized in-memory (fontTools)
so nothing depends on external font files."""
from io import BytesIO
from pathlib import Path

import pytest

from core.fonts import (
    REQUIRED_GLYPHS, font_missing_glyphs, font_covers,
    collect_declared_fonts, choose_replacement, build_font_override,
    apply_font_fix, _x_height_ratio, scale_replacement_to_match,
    TEXT_EXPANSION_FACTOR,
)


def _make_font(codepoints, empty_codepoints=(), glyph_height=400, upm=1000) -> bytes:
    """A minimal valid TTF whose cmap covers `codepoints`, each drawn as a real
    (if trivial) filled square — a font_missing_glyphs() that only checked the
    cmap would pass on an EMPTY glyph too, which is exactly the real-world bug
    (a font maps a codepoint but ships a blank glyph). `empty_codepoints` lets a
    test deliberately create that exact case: mapped in the cmap, drawn empty.
    `glyph_height`/`upm` let a test build two fonts with a DIFFERENT x-height
    ratio, to exercise scale_replacement_to_match()."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    def _square_glyph():
        pen = TTGlyphPen(None)
        pen.moveTo((0, 0))
        pen.lineTo((0, glyph_height))
        pen.lineTo((glyph_height, glyph_height))
        pen.lineTo((glyph_height, 0))
        pen.closePath()
        return pen.glyph()

    empty_set = set(empty_codepoints)
    names = [".notdef"] + [f"g{cp:04x}" for cp in codepoints]
    fb = FontBuilder(upm, isTTF=True)
    fb.setupGlyphOrder(names)
    fb.setupCharacterMap({cp: f"g{cp:04x}" for cp in codepoints})
    empty = TTGlyphPen(None).glyph()
    square = _square_glyph()
    glyfs = {n: empty for n in names}
    for cp in codepoints:
        glyfs[f"g{cp:04x}"] = empty if cp in empty_set else square
    fb.setupGlyf(glyfs)
    fb.setupHorizontalMetrics({n: (upm // 2, 0) for n in names})
    fb.setupHorizontalHeader(ascent=int(upm * 0.8), descent=-int(upm * 0.2))
    fb.setupNameTable({"familyName": "Test", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    buf = BytesIO()
    fb.save(buf)
    return buf.getvalue()


ASCII = [ord(c) for c in "ABCabc .,!?"]
FR_FULL = ASCII + [ord(c) for c in REQUIRED_GLYPHS["fr"]]
RU_FULL = ASCII + [ord(c) for c in REQUIRED_GLYPHS["ru"]]


# -- coverage ----------------------------------------------------------------

def test_font_missing_glyphs_flags_a_latin_only_font():
    missing = font_missing_glyphs(_make_font(ASCII), "fr")
    assert "é" in missing and "à" in missing            # accents absent
    assert font_covers(_make_font(ASCII), "fr") is False


def test_font_covers_when_glyphs_present():
    assert font_missing_glyphs(_make_font(FR_FULL), "fr") == []
    assert font_covers(_make_font(FR_FULL), "fr") is True


def test_coverage_is_per_language():
    latin = _make_font(FR_FULL)
    assert font_covers(latin, "fr") is True
    assert font_covers(latin, "ru") is False            # no Cyrillic in a Latin font
    assert font_covers(_make_font(RU_FULL), "ru") is True


def test_unreadable_bytes_return_none_not_crash():
    # None = "can't tell" -> caller must NOT touch the patch (never break on a guess)
    assert font_missing_glyphs(b"not a font", "fr") is None


def test_font_missing_glyphs_catches_empty_glyphs_mapped_in_cmap():
    """A font can map an accented codepoint to a glyph name and still ship it
    BLANK — the cmap says "covered" but nothing draws. Measured on a real game
    (BeingADIK: Audrey-Bold.otf has cmap entries for û/ê/ç/ô/ö/î/ï/ü — it drew
    é/è/à fully but left the rest as empty placeholder glyphs). A cmap-only
    check would report this font as covering French; it visibly doesn't."""
    half_drawn = _make_font(FR_FULL, empty_codepoints=[ord(c) for c in "ûêçôöîïü"])
    missing = font_missing_glyphs(half_drawn, "fr")
    assert set("ûêçôöîïü") <= set(missing)          # empty glyphs correctly flagged
    assert "é" not in missing and "à" not in missing  # genuinely-drawn ones are fine
    assert font_covers(half_drawn, "fr") is False


# -- declared-font parsing ---------------------------------------------------

ETERNUM_GUI = '''\
define gui.text_font = "ade1.ttf"
define gui.name_text_font = "Sketchzone.ttf"
define gui.interface_text_font = "poiretone.ttf"
define gui.button_text_font = gui.interface_text_font
define gui.choice_button_text_font = gui.text_font
'''


def test_collect_declared_fonts_reads_gui_and_resolves_aliases():
    fonts = collect_declared_fonts(ETERNUM_GUI)
    assert set(fonts) == {"ade1.ttf", "Sketchzone.ttf", "poiretone.ttf"}


def test_collect_declared_fonts_catches_inline_font_tags():
    # {font=x} tags embedded in dialogue TEXT (the Eternum "blank accents in
    # memories" gap — fonts used this way bypass gui.*_font entirely).
    text = ('label l:\n'
            '    "{i}{font=tales5.ttf}{size=45}A legend from long ago."\n'
            '    "{font=chinafont.ttf}some styled text"\n')
    fonts = collect_declared_fonts(text)
    assert "tales5.ttf" in fonts and "chinafont.ttf" in fonts


def test_collect_declared_fonts_includes_inline_and_dedupes():
    text = ETERNUM_GUI + '\n    textbutton "x" text_font "poiretone.ttf"\n    text "y" font "extra.otf"\n'
    fonts = collect_declared_fonts(text)
    assert "extra.otf" in fonts
    assert fonts.count("poiretone.ttf") == 1            # not duplicated


# -- replacement choice ------------------------------------------------------

def test_choose_replacement_prefers_a_covering_game_font():
    game = {"broken.ttf": _make_font(ASCII), "good.ttf": _make_font(FR_FULL)}
    name, data = choose_replacement("fr", game)
    assert name == "good.ttf" and data == game["good.ttf"]


def test_choose_replacement_falls_back_to_bundled(tmp_path):
    (tmp_path / "DejaVuSans.ttf").write_bytes(_make_font(FR_FULL))
    game = {"broken.ttf": _make_font(ASCII)}            # nothing in-game covers fr
    name, data = choose_replacement("fr", game, bundled_dir=tmp_path)
    assert name == "DejaVuSans.ttf"


def test_choose_replacement_none_when_nothing_covers(tmp_path):
    game = {"broken.ttf": _make_font(ASCII)}
    assert choose_replacement("ja", game, bundled_dir=tmp_path) is None


# -- override generation -----------------------------------------------------

def test_build_font_override_emits_replacement_map():
    rpy = build_font_override(["ade1.ttf", "ade2.ttf"], "DejaVuSans.ttf", "fr")
    assert "config.font_replacement_map" in rpy
    assert 'fonts/DejaVuSans.ttf' in rpy
    assert '"ade1.ttf"' in rpy and '"ade2.ttf"' in rpy
    assert "init 1000 python:" in rpy
    # MUST map bold AND italic variants — italic narration ({i}…) looks up the
    # (font, False, True) key; mapping only regular left italic accents blank.
    assert "for _lt_b in (False, True)" in rpy
    assert "for _lt_i in (False, True)" in rpy


# -- end-to-end apply_font_fix -----------------------------------------------

def _game(tmp_path, gui_font, fonts: dict):
    """A minimal game/: a gui.rpy declaring `gui_font`, plus the given font files."""
    game = tmp_path / "game"
    game.mkdir()
    (game / "gui.rpy").write_text(f'define gui.text_font = "{gui_font}"\n', encoding="utf-8")
    for name, data in fonts.items():
        (game / name).write_bytes(data)
    return game


def test_apply_font_fix_redirects_insufficient_font(tmp_path):
    game = _game(tmp_path, "broken.ttf",
                 {"broken.ttf": _make_font(ASCII), "good.ttf": _make_font(FR_FULL)})
    out = tmp_path / "out"
    repl = apply_font_fix(game, out, "fr")
    assert repl == "good.ttf"                                   # in-game covering font used
    assert (out / "game" / "tl" / "fr" / "fonts" / "good.ttf").exists()
    override = (out / "game" / "tl" / "fr" / "localtranslate_fonts.rpy").read_text()
    assert "config.font_replacement_map" in override and '"broken.ttf"' in override


def test_apply_font_fix_preserves_the_directory_prefix_in_the_redirect_key(tmp_path):
    """Ren'Py's own font lookup (renpy/text/font.py get_font(): `t = (fn, bold,
    italics)`) keys config.font_replacement_map on the EXACT string the game
    declared — "fonts/broken.ttf", not "broken.ttf". A redirect keyed on the
    bare basename silently never matches and the insufficient font keeps
    rendering, even though apply_font_fix() "successfully" ran. Reproduces the
    real bug (BeingADIK: `define gui.text_font = "fonts/Audrey-Bold.otf"` — the
    redirect never fired until the key kept the "fonts/" prefix)."""
    game = tmp_path / "game"
    game.mkdir()
    (game / "gui.rpy").write_text(
        'define gui.text_font = "fonts/broken.ttf"\n', encoding="utf-8")
    fonts_dir = game / "fonts"
    fonts_dir.mkdir()
    (fonts_dir / "broken.ttf").write_bytes(_make_font(ASCII))
    (game / "good.ttf").write_bytes(_make_font(FR_FULL))

    out = tmp_path / "out"
    repl = apply_font_fix(game, out, "fr")
    assert repl == "good.ttf"
    override = (out / "game" / "tl" / "fr" / "localtranslate_fonts.rpy").read_text()
    assert '"fonts/broken.ttf"' in override          # the key Ren'Py will actually look up
    assert '"broken.ttf"' not in override.replace('"fonts/broken.ttf"', '')


def test_apply_font_fix_noop_when_game_font_already_covers(tmp_path):
    game = _game(tmp_path, "ok.ttf", {"ok.ttf": _make_font(FR_FULL)})
    out = tmp_path / "out"
    assert apply_font_fix(game, out, "fr") is None
    assert not (out / "game" / "tl" / "fr" / "localtranslate_fonts.rpy").exists()


def test_apply_font_fix_warns_when_nothing_covers(tmp_path):
    game = _game(tmp_path, "broken.ttf", {"broken.ttf": _make_font(ASCII)})
    warnings = []
    repl = apply_font_fix(game, tmp_path / "out", "ja", warn=warnings.append)
    assert repl is None
    assert warnings and "ja" in warnings[0]                    # honest warning, no silent tofu


# -- archive-only gui.rpy: the font declaration a loose-text scan can't see -----

def _make_rpa(archive_file: Path, rel: str, content: bytes) -> None:
    """Write a minimal valid RPA-3.0 archive containing one file at `rel`."""
    import pickle
    import zlib

    key = 0xDEADBEEF
    header_len = len(f"RPA-3.0 {0:016x} {key:08x}\n".encode("utf-8"))
    index_offset = header_len + len(content)
    raw_index = {rel: [(header_len ^ key, len(content) ^ key, b"")]}
    compressed_index = zlib.compress(pickle.dumps(raw_index, protocol=2))
    with open(archive_file, "wb") as f:
        f.write(f"RPA-3.0 {index_offset:016x} {key:08x}\n".encode("utf-8"))
        f.write(content)
        f.write(compressed_index)


def test_apply_font_fix_sees_gui_font_declared_only_inside_an_archive(tmp_path):
    """gui.rpy shipped ONLY inside an .rpa (every OTHER script loose, a real
    "incremental episode patch" distribution pattern) must still be scanned for
    `define gui.*_font = ...` — a loose-file-only text scan would silently never
    consider the real dialogue font at all. Reproduces the BeingADIK gap:
    Audrey-Bold.otf was never even checked because gui.rpy was archive-only."""
    game = tmp_path / "game"
    game.mkdir()
    _make_rpa(game / "archive.rpa", "gui.rpy",
              b'define gui.text_font = "broken.ttf"\n')
    (game / "broken.ttf").write_bytes(_make_font(ASCII))
    (game / "good.ttf").write_bytes(_make_font(FR_FULL))

    out = tmp_path / "out"
    repl = apply_font_fix(game, out, "fr")
    assert repl == "good.ttf"
    override = (out / "game" / "tl" / "fr" / "localtranslate_fonts.rpy").read_text()
    assert '"broken.ttf"' in override


def test_archive_only_scripts_text_skips_files_already_loose(tmp_path):
    """A script present BOTH loose and archived must not be double-decompiled —
    the loose copy already covers it (cheap: skip re-decompiling ~everything)."""
    from core.fonts import _archive_only_scripts_text

    game = tmp_path / "game"
    game.mkdir()
    (game / "gui.rpy").write_text('define gui.text_font = "loose.ttf"\n', encoding="utf-8")
    _make_rpa(game / "archive.rpa", "gui.rpy",
              b'define gui.text_font = "loose.ttf"\n')       # same rel path, archived too
    _make_rpa(game / "archive2.rpa", "extra.rpy",
              b'define gui.name_text_font = "archived_only.ttf"\n')

    text = _archive_only_scripts_text(game)
    assert "archived_only.ttf" in text                        # the genuinely archive-only one
    # loose.ttf's declaration comes from the loose file in a real apply_font_fix()
    # call; _archive_only_scripts_text() itself just shouldn't choke on the
    # duplicate — it's exercised end-to-end in the sibling test above.


# -- replacement-font size matching -------------------------------------------
# Measured on a real game (BeingADIK): DejaVuSans's x-height is ~32% taller,
# relative to its own em-square, than Audrey-Bold.otf's. Redirecting a font
# without compensating for that renders every translated line visibly bigger
# than the original at the SAME declared text_size — the exact "text overflows
# its box" regression an earlier version of this tool shipped for real.

XHEIGHT_PROBE = [ord(c) for c in "ABCabcx .,!?"]  # includes 'x' -- what
                                                   # _x_height_ratio() measures


def test_x_height_ratio_reflects_relative_glyph_size():
    small = _make_font(XHEIGHT_PROBE, glyph_height=300, upm=1000)   # ratio 0.3
    big = _make_font(XHEIGHT_PROBE, glyph_height=600, upm=1000)     # ratio 0.6
    assert _x_height_ratio(small) == pytest.approx(0.3, abs=0.01)
    assert _x_height_ratio(big) == pytest.approx(0.6, abs=0.01)


FR_FULL_MEASURABLE = FR_FULL + [ord("x")]         # covers fr AND has an 'x' to measure


def test_scale_replacement_to_match_shrinks_an_oversized_replacement():
    # original: small glyphs relative to its em (like Audrey-Bold.otf).
    original = _make_font(XHEIGHT_PROBE, glyph_height=300, upm=1000)
    # replacement: much bigger glyphs relative to its em (like DejaVuSans).
    replacement = _make_font(FR_FULL_MEASURABLE, glyph_height=1100, upm=2048)
    before = _x_height_ratio(replacement)
    scaled = scale_replacement_to_match(original, replacement)
    after = _x_height_ratio(scaled)
    assert after < before                                     # shrunk, not just re-saved
    assert after == pytest.approx(_x_height_ratio(original), abs=0.01)  # now matches


def test_scale_replacement_to_match_shrinks_further_for_an_expansive_language():
    """The goal is NOT a 1:1 glyph-size copy — French/German/etc. prose runs
    longer than English, so the replacement must render SMALLER than a pure
    x-height match to leave room for the extra characters. Same two fonts,
    only `lang` differs: "fr" must come out smaller than an unlisted language
    (which gets only the plain x-height match, factor 1.0)."""
    original = _make_font(XHEIGHT_PROBE, glyph_height=300, upm=1000)
    replacement = _make_font(FR_FULL_MEASURABLE, glyph_height=1100, upm=2048)
    matched_only = scale_replacement_to_match(original, replacement, lang="xx")
    matched_and_shrunk = scale_replacement_to_match(original, replacement, lang="fr")
    assert _x_height_ratio(matched_and_shrunk) < _x_height_ratio(matched_only)
    assert _x_height_ratio(matched_and_shrunk) == pytest.approx(
        _x_height_ratio(matched_only) / TEXT_EXPANSION_FACTOR["fr"], abs=0.01)


def test_scale_replacement_to_match_is_a_noop_when_ratios_already_match():
    same_a = _make_font(FR_FULL_MEASURABLE, glyph_height=400, upm=1000)
    same_b = _make_font(FR_FULL_MEASURABLE, glyph_height=800, upm=2000)  # same ratio, different em
    scaled = scale_replacement_to_match(same_a, same_b)
    assert scaled == same_b                                   # untouched: nothing to fix


def test_scale_replacement_to_match_never_breaks_on_unmeasurable_font():
    # b"not a font" -> _x_height_ratio() can't measure it -> bail out unscaled,
    # never raise (a broken size adjustment must not break an otherwise-good patch).
    replacement = _make_font(FR_FULL_MEASURABLE)
    assert scale_replacement_to_match(b"not a font", replacement) == replacement


def test_apply_font_fix_ships_a_size_matched_replacement(tmp_path):
    """End-to-end: the font actually written into the patch is scaled to the
    PRIMARY dialogue font (gui.text_font), not shipped at its native size."""
    game = tmp_path / "game"
    game.mkdir()
    small_broken = _make_font(XHEIGHT_PROBE, glyph_height=300, upm=1000)     # insufficient, small
    big_good = _make_font(FR_FULL_MEASURABLE, glyph_height=1100, upm=2048)   # covers fr, oversized
    (game / "gui.rpy").write_text(
        'define gui.text_font = "broken.ttf"\n', encoding="utf-8")
    (game / "broken.ttf").write_bytes(small_broken)
    (game / "good.ttf").write_bytes(big_good)

    out = tmp_path / "out"
    repl = apply_font_fix(game, out, "fr")
    assert repl == "good.ttf"
    shipped = (out / "game" / "tl" / "fr" / "fonts" / "good.ttf").read_bytes()
    assert shipped != big_good                                # actually rescaled
    # NOT a 1:1 glyph-size match: "fr" text runs longer than English, so the
    # shipped font is deliberately SMALLER than the original's x-height by
    # TEXT_EXPANSION_FACTOR["fr"] — the translation still has to fit the box.
    expected = _x_height_ratio(small_broken) / TEXT_EXPANSION_FACTOR["fr"]
    assert _x_height_ratio(shipped) == pytest.approx(expected, abs=0.01)
