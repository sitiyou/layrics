import asyncio
import threading

import pytest
from kara_templater import Document

from layrics import config as config_module
from layrics import lyricsource
from layrics.assprovider import (
    AssTrigger,
    DefaultProvider,
    GradientOutlineProvider,
    Lyrics,
    _protocol,
    match_provider,
    register_ass_provider,
)
from layrics.karaoke import gradient_outline as gallery_hook
from layrics.LDDC.common.models import (
    FSLyricsLine,
    FSLyricsWord,
    LyricsLine,
    LyricsType,
    LyricsWord,
    SongInfo,
    Source,
)
from layrics.LDDC.common.models import (
    Lyrics as LDDCLyrics,
)


def make_lyrics(line_count=1, word_count=2, translation=False):
    raw = LDDCLyrics(SongInfo(source=Source.QM, title="Test", duration=30000))
    raw["orig"] = [
        LyricsLine(
            start := 1000 + i * 3000,
            start + word_count * 500,
            [
                LyricsWord(start + j * 500, start + (j + 1) * 500, f"word{j}")
                for j in range(word_count)
            ],
        )
        for i in range(line_count)
    ]
    raw.types["orig"] = LyricsType.VERBATIM
    if translation:
        raw["ts"] = [
            LyricsLine(
                line.start, line.end, [LyricsWord(line.start, line.end, "translation")]
            )
            for line in raw["orig"]
        ]
        raw.types["ts"] = LyricsType.LINEBYLINE
    return Lyrics(raw)


def test_builtin_selection():
    lyrics = make_lyrics()
    assert match_provider("mpd", lyrics) is DefaultProvider
    assert match_provider("mpd", lyrics, name="default") is DefaultProvider
    assert (
        match_provider("mpd", lyrics, name="gradient-outline")
        is GradientOutlineProvider
    )
    lyrics.types["orig"] = LyricsType.LINEBYLINE
    assert match_provider("mpd", lyrics) is DefaultProvider
    with pytest.raises(ValueError, match="unknown ASS provider"):
        match_provider("mpd", lyrics, name="unknown")


def test_registration(monkeypatch):
    monkeypatch.setattr(_protocol, "_ass_providers", list(_protocol._ass_providers))

    class PlayerProvider(DefaultProvider):
        PROVIDER = "player-test"
        priority = 10
        trigger = AssTrigger(player_regex="^mpd$", source=Source.QM)

    register_ass_provider(PlayerProvider)
    assert match_provider("mpd", make_lyrics()) is PlayerProvider
    assert match_provider("spotify", make_lyrics()) is DefaultProvider
    with pytest.raises(ValueError, match="already registered"):
        register_ass_provider(PlayerProvider)


def test_trigger_uses_selected_track_and_source():
    lyrics = make_lyrics(translation=True)
    lyrics = Lyrics(lyrics, primary_track="ts")
    assert not AssTrigger(lyrics_types={LyricsType.VERBATIM}).matches("mpd", lyrics)
    assert AssTrigger(source=Source.QM).matches("mpd", lyrics)
    assert AssTrigger(source=[Source.QM, Source.NE]).matches("mpd", lyrics)
    assert not AssTrigger(source=Source.NE).matches("mpd", lyrics)


def test_karaoke_timing():
    line = FSLyricsLine(
        1000,
        2500,
        [FSLyricsWord(1200, 1500, "a"), FSLyricsWord(2000, 2500, "b")],
    )
    assert DefaultProvider()._karaoke_text(line) == r"{\k20}{\kf30}a{\k50}{\kf50}b"


def test_provider_config(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text(
        '[assprovider]\nprovider = "gradient-outline"\n'
        "[assprovider.default]\nsecondary = false\n"
        "[assprovider.default.double]\nmargin_l = 123\n"
        '[assprovider.gradient-outline]\nline_mode = "double"\n'
        "[assprovider.gradient-outline.double]\nadvance_ms = 0\n"
    )
    monkeypatch.setattr(config_module, "CONFIG_PATH", str(path))
    cfg = config_module.Config()
    assert cfg.ass_provider == "gradient-outline"
    assert cfg.get_provider_config()["karaoke"] is True
    assert cfg.get_provider_config()["secondary"] is False
    assert cfg.get_provider_config()["line_mode"] == "double"
    assert cfg.get_provider_config()["double"] == {"margin_l": 123, "advance_ms": 0}
    cfg.set_provider_option("karaoke", False)
    assert cfg.get_provider_config()["karaoke"] is False
    assert cfg.get_provider_config("default")["karaoke"] is True


def test_fetch_dispatches_provider_off_event_loop(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CONFIG_PATH", str(tmp_path / "missing.toml"))
    cfg = config_module.Config()
    cfg.ass_provider = "default"
    lyrics = make_lyrics()
    event_thread = threading.get_ident()

    async def get_lyrics(song_info):
        return lyrics

    def generate(self, lyrics, duration_ms=None):
        assert threading.get_ident() != event_thread
        assert duration_ms == 30000
        assert self.karaoke is True
        return "generated ASS"

    monkeypatch.setattr(lyricsource, "_lddc_get_lyrics", get_lyrics)
    monkeypatch.setattr(lyricsource, "get_config", lambda: cfg)
    monkeypatch.setattr(DefaultProvider, "generate", generate)
    assert (
        asyncio.run(lyricsource.fetch_lyrics(lyrics.info.songinfo)) == "generated ASS"
    )


@pytest.mark.parametrize("mode", ["single", "double"])
@pytest.mark.parametrize(
    "kind", [LyricsType.VERBATIM, LyricsType.LINEBYLINE, LyricsType.PlainText]
)
@pytest.mark.parametrize("karaoke", [True, False])
def test_gallery_playback_and_ass_export(mode, kind, karaoke, monkeypatch, tmp_path):
    monkeypatch.setattr(config_module, "CONFIG_PATH", str(tmp_path / "missing.toml"))
    cfg = config_module.Config()
    lyrics = make_lyrics(line_count=4, translation=True)
    lyrics.types["orig"] = kind
    assert match_provider("", lyrics, name=cfg.ass_provider) is GradientOutlineProvider
    provider = GradientOutlineProvider({"line_mode": mode, "karaoke": karaoke})
    ass = provider.generate(lyrics)
    assert ass == DefaultProvider({"line_mode": mode, "karaoke": karaoke}).generate(
        lyrics
    )
    assert "Dialogue:" in ass
    overlay = provider.generate_overlay(lyrics, 30000)
    if karaoke and kind == LyricsType.VERBATIM:
        assert isinstance(overlay, bytes)
        assert b"//!HOOK MAIN" in overlay
        assert b"//!PARAM PTS" in overlay
        for param in (
            b"//!PARAM OVERLAY_LEFT",
            b"//!PARAM OVERLAY_TOP",
            b"//!PARAM OVERLAY_RIGHT",
            b"//!PARAM OVERLAY_BOTTOM",
            b"//!PARAM OVERLAY_CANVAS_W",
            b"//!PARAM OVERLAY_CANVAS_H",
        ):
            assert param in overlay
    else:
        assert overlay == ass


@pytest.mark.parametrize("mode", ["single", "double"])
def test_gallery_hook_receives_single_layer_source_ass(mode, monkeypatch):
    lyrics = make_lyrics(line_count=4, translation=True)
    cfg = {"line_mode": mode, "karaoke": True}
    timed = lyrics.get_fslyrics(30000)
    expected_source = DefaultProvider(cfg)._generate_timed(lyrics, timed)
    expected_scene = gallery_hook.build_scene(expected_source, timed["orig"])

    captured: list[str] = []
    real_build_scene = gallery_hook.build_scene

    def spy_build_scene(ass, rows):
        captured.append(ass)
        return real_build_scene(ass, rows)

    monkeypatch.setattr(gallery_hook, "build_scene", spy_build_scene)
    provider = GradientOutlineProvider(cfg)
    overlay = provider.generate_overlay(lyrics, 30000)
    assert isinstance(overlay, bytes) and b"//!HOOK MAIN" in overlay
    assert captured == [expected_source]

    # Hook input must stay strictly single-layer with unmodified Primary/Secondary styles
    source_doc = Document.parse(captured[0])
    style_names = {s.name for s in source_doc.styles}
    assert not any(name.endswith("Rim") for name in style_names)
    assert not any("Dim" in name for name in style_names)
    draws = expected_scene.to_portable()["draws"]
    assert isinstance(draws, list)
    assert len(draws) == (2 if mode == "single" else 1)


@pytest.mark.parametrize("mode", ["single", "double"])
def test_gallery_verbatim_export_and_hook_fallback(mode, monkeypatch):
    lyrics = make_lyrics(line_count=4, translation=True)
    provider = GradientOutlineProvider({"line_mode": mode, "karaoke": True})
    exported = provider.generate(lyrics, 30000)
    assert exported == DefaultProvider({"line_mode": mode}).generate(lyrics, 30000)

    def fail_compile(ass, rows):
        raise ValueError("forced failure")

    monkeypatch.setattr(gallery_hook, "build_scene", fail_compile)
    assert provider.generate_overlay(lyrics, 30000) == exported


def test_ruby_and_continuation_words_compile_to_overlay_hook():
    lyrics = make_lyrics()
    lyrics["orig"] = [
        LyricsLine(
            1000,
            2500,
            [
                LyricsWord(1000, 1400, "明日|あ"),
                LyricsWord(1400, 1800, "#|し"),
                LyricsWord(1800, 2200, "#|た"),
                LyricsWord(2200, 2500, "の"),
            ],
        )
    ]
    timed = lyrics.get_fslyrics(3000)
    src = gallery_hook.project_words(
        timed["orig"][0].words,
        line_id="ruby-1",
        start=1.0,
        end=2.5,
        style="Primary",
    )
    assert src is not None
    assert src.text == "明日の"
    assert len(src.units) == 2
    assert [seg.reading for seg in src.units[0].segments] == ["あ", "し", "た"]
    scene = gallery_hook.build_scene(
        DefaultProvider().generate(lyrics), timed["orig"]
    )
    hook = scene.compile_hook()
    assert b"//!HOOK MAIN" in hook and b"//!PARAM OVERLAY_LEFT" in hook
