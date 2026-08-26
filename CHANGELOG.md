# Changelog

All notable changes to LocalTranslate are documented here.

## [1.1.0]

Three fixes, all found and reproduced on real installed games (not synthetic
test fixtures), each addressing a way a *correct-looking* patch could still
fail silently in practice.

### Fixed

- **Language selector no longer depends on Ren'Py engine version, and was
  redesigned.** The selector used to rely on `config.always_shown_screens`,
  an attribute that doesn't exist before Ren'Py ~7.4.19/7.5, so on an older
  engine the button simply never appeared, with no error. It now drives
  itself through `config.start_interact_callbacks` +
  `renpy.show_screen`/`hide_screen`, which behaves identically on every
  Ren'Py version. Separately, `_lt_on_menu()` used to only recognize
  screens literally named `main_menu`/`preferences`/`game_menu`; it now
  checks the engine's own `renpy.context()._menu` flag first, which the
  engine sets for both the main menu and the game menu regardless of what
  a game calls its own screens, and falls back to the old name list only
  if that flag is unavailable. While rebuilding this, the UI itself was
  redesigned from a bottom-center "Language / Langue" button + modal popup
  (which real games' own UI can collide with) to a discreet vertical stack
  of two-letter language-code chips ("FR", "X" for the original) along the
  right edge, one click switches directly, no popup.
- **Translations now bind correctly on games distributed with scripts both
  loose on disk and inside an `.rpa` archive.** Some game distributions
  (e.g. incremental "episode patch" releases) ship every script file both
  ways, with full overlap. Ren'Py compiles both copies and, due to its own
  identifier-collision handling, ends up executing the loose copy under
  identifiers suffixed with `_1`, while an otherwise-correct patch only
  ever wrote the bare identifier. The symptom was maximally misleading:
  the selector worked and the language preference set correctly, but zero
  dialogue translated anywhere in the game. The engine now detects this
  loose+archive overlap per file and the generator emits both the bare
  and the `_1` identifier for any line at risk.
- **Accented characters (é/è/ê/ë/û/ç, and by the same mechanism Cyrillic,
  German umlauts, etc.) are reliably rendered again, and replacement fonts
  no longer overflow the dialogue box.** Three compounding bugs in the
  font-substitution logic: font declarations that exist only inside an
  archived `gui.rpy` (no loose copy) were invisible to the scanner; a
  codepoint present in a font's character map but pointing at an empty
  glyph was wrongly treated as "covered"; and the substitution's redirect
  key used a stripped basename while Ren'Py itself looks up fonts by their
  full declared path, so the redirect silently never matched. On top of
  those fixes, the size-matching logic was corrected: matching the
  replacement font's glyph size 1:1 to the original is the wrong target,
  because translated prose (especially French) reliably runs longer than
  the English source, so the replacement now renders deliberately smaller,
  by a per-language expansion factor, to hold a comparable character
  density in the same box instead of overflowing it.

## [1.0.0]

First public release.

### Features
- Fully offline translation of Ren'Py games with local GGUF models (`llama-cpp-python`).
- AST-exact extraction of dialogue, menu choices and UI strings.
- Two model tiers: a fast universal machine-translation model, and a larger
  instruction-following model with gender and register control.
- Guaranteed Ren'Py markup safety (mask → translate → validate → retry → fallback).
- Automatic font adaptation when the game's font lacks the target language's glyphs.
- Grammatical gender control (declared main character, inferred cast, addressed listener).
- Deterministic French elision post-editing.
- Delta mode to complete an existing partial patch.
- In-game language switcher and an automatic post-run quality report.
- Graphical (CustomTkinter) and command-line interfaces.

### Notes
- Deeply tested from English into French on real games; other target languages are
  supported by the pipeline and welcome community feedback.
- Reference platform: macOS. Windows and Linux are compatible by design and awaiting
  community validation.
