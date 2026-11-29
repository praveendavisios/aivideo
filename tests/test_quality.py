"""Video-quality pipeline: prompt enhancement, Wan negative prompt, keyframe → video, A14B config, polish."""
import os

import pytest

from mabix.pipelines import models, polish, studio


@pytest.fixture()
def settings(monkeypatch):
    vals = {}
    monkeypatch.setattr(models, "model_setting", lambda k, d: vals.get(k, d) or d)
    monkeypatch.setattr(models, "repo_setting", lambda k, d: vals.get(k.replace("model.", ""), d))
    monkeypatch.setattr(studio.llm, "is_available", lambda timeout=2: (False, "offline"))
    return vals


SCENE = {"narration": "Plants make food from sunlight.", "visual": "a sunflower turning towards the sun in a garden"}
PLAN = {"characters": "Mia, a girl with curly black hair and a yellow raincoat"}


def test_template_prompt_when_llm_offline(settings):
    scene = dict(SCENE)
    p = studio.enhanced_prompt("short", scene, 0, {"style": "cinematic"}, PLAN)
    assert "sunflower" in p and "Camera:" in p and "Mia" in p and "golden-hour" in p
    assert scene["prompt_enhanced_by"] == "template"
    assert studio.enhanced_prompt("short", scene, 0, {"style": "cinematic"}, PLAN) == p  # cached


def test_llm_prompt_used_and_cache_invalidated(settings, monkeypatch):
    calls = []
    monkeypatch.setattr(studio.llm, "is_available", lambda timeout=2: (True, "fake"))

    def fake(prompt, **kw):
        calls.append(prompt)
        return '"' + " ".join(["A golden sunflower slowly turns toward the morning sun,"] * 4) + '"'
    monkeypatch.setattr(studio.llm, "chat_text", fake)
    scene = dict(SCENE)
    p = studio.enhanced_prompt("short", scene, 1, {"style": "realistic"}, PLAN)
    assert scene["prompt_enhanced_by"] == "llm" and not p.startswith('"') and "gentle pan" in calls[0]
    scene["visual"] = "a bee landing on the sunflower"
    studio.enhanced_prompt("short", scene, 1, {"style": "realistic"}, PLAN)
    assert len(calls) == 2  # visual changed → re-enhanced


def test_enhancement_off(settings):
    settings["enhance_prompts"] = "off"
    assert studio.enhanced_prompt("short", dict(SCENE), 0, {"style": "cinematic"}, PLAN) == \
        studio.visual_prompt("short", SCENE, {"style": "cinematic"}, PLAN)


def test_wan_negative_prompt_by_style(settings):
    real = studio.video_negative({"style": "realistic"}, "wan22")
    anime = studio.video_negative({"style": "anime"}, "wan22")
    assert "最差质量" in real and "风格" in real
    assert "风格" not in anime and "画作" not in anime and "photorealistic" in anime
    assert studio.video_negative({"style": "realistic"}, "animatediff") == studio.negative_for({"style": "realistic"})


def test_keyframe_first_routing(settings):
    settings["video_engine"] = "wan22"
    assert studio.keyframe_first({"motion": "i2v"}, {})
    assert not studio.keyframe_first({"motion": "t2v"}, {})
    settings["quality"] = "cinematic"
    assert studio.keyframe_first({"motion": "t2v"}, {})
    assert not studio.keyframe_first({"motion": "none"}, {})
    settings["video_engine"] = "animatediff"
    assert not studio.keyframe_first({"motion": "i2v"}, {})


def test_cinematic_scene_generates_keyframe_then_animates_it(settings, monkeypatch, tmp_path):
    settings.update(video_engine="wan22", quality="cinematic")
    seen = {}

    def keyframe(prompt, out, aspect="9:16", negative="", seed=0, base_model=None):
        seen["keyframe"] = (prompt, aspect)
        open(out, "wb").write(b"png")
        return out

    def video(prompt, out, negative="", seed=0, aspect="9:16", duration=None, base_model=None, image=None):
        seen["video"] = {"image": image, "negative": negative, "prompt": prompt}
        open(out, "wb").write(b"mp4")
        return out
    monkeypatch.setattr(models, "generate_keyframe_image", keyframe)
    monkeypatch.setattr(models, "generate_video_clip", video)
    scene = dict(SCENE)
    studio.generate_scene_visual("short", scene, 0, {"style": "cinematic", "aspect": "16:9", "motion": "t2v"}, PLAN,
                                 str(tmp_path), lambda m: None)
    assert seen["keyframe"][1] == "16:9" and seen["video"]["image"] == scene["image"]
    assert "最差质量" in seen["video"]["negative"] and "Camera:" in seen["video"]["prompt"]
    assert scene["visual_kind"] == "ai-video (wan22, keyframe→video)" and os.path.exists(scene["clip"])


def test_image_to_video_failure_keeps_keyframe(settings, monkeypatch, tmp_path):
    settings.update(video_engine="wan22")
    monkeypatch.setattr(models, "generate_keyframe_image", lambda p, out, **k: open(out, "wb").write(b"x") and out)

    def boom(*a, **k):
        raise RuntimeError("CUDA out of memory")
    monkeypatch.setattr(models, "generate_video_clip", boom)
    logs = []
    scene = dict(SCENE)
    studio.generate_scene_visual("short", scene, 0, {"motion": "i2v", "aspect": "9:16"}, PLAN, str(tmp_path), logs.append)
    assert scene["visual_kind"] == "ai-image (camera motion)" and scene["image"] and "out of memory" in logs[-1]


def test_wan_14b_specs_and_memory_modes(settings, monkeypatch):
    assert models.engine_supports_image("wan22") and models.engine_supports_image("wan22-14b")
    assert not models.engine_supports_image("wan")
    assert models.wan_size("wan22-14b", "16:9") == (1280, 720) and models.wan_size("wan22", "9:16") == (704, 1280)
    assert models.wan_frames(5, 16, 81) == 81
    assert models.wan_memory_mode(False) == "offload"
    import importlib.util
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda n, *a: None if n == "bitsandbytes" else real(n, *a))
    assert models.wan_memory_mode(True) == "sequential"
    settings["wan_memory"] = "4bit"
    assert models.wan_memory_mode(True) == "4bit"


def test_polish_plan_by_quality(settings):
    for q, expected in (("fast", ("off", False)), ("balanced", ("off", False)), ("high", ("lanczos", False)),
                        ("cinematic", ("ai", True))):
        settings["quality"] = q
        assert polish.plan() == expected
    settings.update(quality="fast", polish_upscale="lanczos", polish_smooth="on")
    assert polish.plan() == ("lanczos", True)


def _clip(path, size=(320, 180), seconds=1.0, fps=12):
    from moviepy import ColorClip
    bg = ColorClip(size, (40, 90, 200), duration=seconds)
    bg.write_videofile(str(path), fps=fps, logger=None)
    return str(path)


def test_upscale_falls_back_to_lanczos_and_smooth_runs(settings, tmp_path):
    from mabix.media import probe
    settings["quality"] = "cinematic"  # wants AI upscale; spandrel is not installed here → lanczos fallback
    src = _clip(tmp_path / "c.mp4")
    logs = []
    out = polish.upscale_clip(src, 640, 360, False, logs.append)
    info = probe(out)
    assert (info["width"], info["height"]) == (640, 360)
    assert any("AI upscale unavailable" in m for m in logs) and any("lanczos" in m for m in logs)
    assert polish.smooth_video(out, 24, logs.append) is True
    from moviepy import VideoFileClip
    c = VideoFileClip(out)
    assert round(c.fps) == 24
    c.close()


def test_polish_off_is_noop(settings, tmp_path):
    settings["quality"] = "balanced"
    src = _clip(tmp_path / "d.mp4")
    assert polish.upscale_clip(src, 640, 360) == src and polish.smooth_video(src) is False


def test_memory_savers_work_with_new_and_old_diffusers():
    """diffusers 0.43 dropped pipeline.enable_vae_slicing(); loading must not fail on either API."""
    calls = []

    class VAE:
        def enable_slicing(self):
            calls.append("vae.enable_slicing")

    class NewPipe:  # diffusers >= 0.43: no pipeline-level VAE slicing
        vae = VAE()

        def __getattr__(self, name):
            raise AttributeError(name)

    class OldPipe:  # older diffusers: only the pipeline methods
        vae = None

        def enable_vae_slicing(self):
            calls.append("pipe.enable_vae_slicing")

        def enable_attention_slicing(self):
            calls.append("pipe.enable_attention_slicing")
    models._memory_savers(NewPipe())
    models._memory_savers(OldPipe())
    assert calls == ["vae.enable_slicing", "pipe.enable_vae_slicing", "pipe.enable_attention_slicing"]
