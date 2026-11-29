"""GPU model manager.

Loads one heavy diffusion pipeline at a time so everything fits on a 16 GB
card (RTX 5080). Loading a different pipeline releases the previous one.

The SD and AnimateDiff loaders reproduce the original app.py init_pipe()
and init_animatediff() exactly; model IDs come from Settings/env.
"""
import gc
import logging
import threading

from .. import repo
from ..config import Config

log = logging.getLogger(__name__)

# Serialises every GPU call (same role as the original generation_lock).
generation_lock = threading.RLock()

_loaded = {"name": None, "model_id": None, "pipe": None}


def model_setting(key, default):
    try:
        return repo.get_setting(f"model.{key}", default) or default
    except Exception:
        return default


def _release():
    if _loaded["pipe"] is not None:
        log.info("Releasing GPU pipeline %s", _loaded["name"])
        _loaded.update(name=None, model_id=None, pipe=None)
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass


def _get(name, model_id, loader):
    with generation_lock:
        if _loaded["name"] == name and _loaded["model_id"] == model_id:
            return _loaded["pipe"]
        _release()
        log.info("Loading %s (%s)", name, model_id)
        pipe = loader(model_id)
        _loaded.update(name=name, model_id=model_id, pipe=pipe)
        return pipe


def _memory_savers(pipe, attention=True):
    """VAE slicing (+ attention slicing) across diffusers versions.

    diffusers 0.43 removed the pipeline-level enable_vae_slicing(); the VAE's own enable_slicing() works
    in old and new versions. Anything a version doesn't support is skipped instead of failing the job.
    """
    vae = getattr(pipe, "vae", None)
    for target, name in ((vae, "enable_slicing"), (pipe, "enable_vae_slicing")):
        fn = getattr(target, name, None) if target is not None else None
        if callable(fn):
            try:
                fn()
                break
            except Exception as exc:
                log.debug("%s.%s failed: %s", type(target).__name__, name, exc)
    if attention:
        fn = getattr(pipe, "enable_attention_slicing", None)
        if callable(fn):
            try:
                fn()
            except Exception as exc:
                log.debug("attention slicing unavailable: %s", exc)
    return pipe


def _require_cuda():
    import torch
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA GPU not available to PyTorch. On an RTX 50-series card install a CUDA 12.8+ "
                           "PyTorch build (pip install torch --index-url https://download.pytorch.org/whl/cu128).")
    return torch


# Quality presets: diffusion steps per engine. "cinematic" also turns on keyframe-first video and polish.
QUALITY = {
    "fast": {"sd": 20, "sdxl": 25, "animatediff": 20, "wan": 25, "wan14b": 25},
    "balanced": {"sd": 28, "sdxl": 30, "animatediff": 25, "wan": 35, "wan14b": 30},
    "high": {"sd": 36, "sdxl": 36, "animatediff": 30, "wan": 50, "wan14b": 40},
    "cinematic": {"sd": 40, "sdxl": 40, "animatediff": 30, "wan": 50, "wan14b": 40},
}


def quality_level():
    q = model_setting("quality", "balanced")
    return q if q in QUALITY else "balanced"


def quality(kind):
    return QUALITY[quality_level()][kind]


def get_sd(model_id=None):
    def load(mid):
        torch = _require_cuda()
        from diffusers import StableDiffusionPipeline
        torch.cuda.empty_cache()
        pipe = StableDiffusionPipeline.from_pretrained(mid, torch_dtype=torch.float16).to("cuda")
        _memory_savers(pipe)
        pipe.vae.config.force_upcast = True
        return pipe
    return _get("sd", model_id or model_setting("sd", Config.SD_MODEL), load)


KEYFRAME_DEFAULT = "stabilityai/stable-diffusion-xl-base-1.0"


def keyframe_model():
    """SDXL checkpoint for sharp keyframes; empty setting = use the SD 1.5 checkpoints (old behaviour)."""
    v = repo_setting("model.keyframe", None)
    return KEYFRAME_DEFAULT if v is None else v


def repo_setting(key, default):
    try:
        return repo.get_setting(key, default)
    except Exception:
        return default


def get_sdxl(model_id):
    def load(mid):
        torch = _require_cuda()
        from diffusers import StableDiffusionXLPipeline
        torch.cuda.empty_cache()
        try:
            pipe = StableDiffusionXLPipeline.from_pretrained(mid, torch_dtype=torch.float16, variant="fp16", use_safetensors=True)
        except (OSError, ValueError):  # checkpoint without an fp16 variant
            pipe = StableDiffusionXLPipeline.from_pretrained(mid, torch_dtype=torch.float16)
        pipe = pipe.to("cuda")
        _memory_savers(pipe, attention=False)
        return pipe
    return _get("sdxl", model_id, load)


def keyframe_size(aspect):
    """SDXL-native sizes (~1 megapixel) for each aspect ratio."""
    return {"9:16": (768, 1344), "1:1": (1024, 1024)}.get(aspect, (1344, 768))


def generate_keyframe_image(prompt, out_path, aspect="9:16", negative="", seed=42, base_model=None):
    """Sharp still for a scene: SDXL when configured, else the SD 1.5 checkpoint. Raises on failure."""
    model = keyframe_model()
    if not model:
        w, h = {"9:16": (512, 768), "1:1": (512, 512)}.get(aspect, (768, 512))
        return generate_image(prompt, out_path, width=w, height=h, negative=negative, seed=seed, base_model=base_model)
    pipe = get_sdxl(model)
    import torch
    w, h = keyframe_size(aspect)
    with generation_lock, torch.inference_mode():
        image = pipe(prompt=prompt, negative_prompt=negative, width=w, height=h, num_inference_steps=quality("sdxl"),
                     guidance_scale=6.0, generator=_seed_gen(seed)).images[0]
    image.save(out_path)
    torch.cuda.empty_cache()
    return out_path


def get_animatediff(base_model=None):
    def load(ids):
        base, adapter_id = ids.split("|")
        torch = _require_cuda()
        from diffusers import AnimateDiffPipeline, DDIMScheduler, MotionAdapter
        adapter = MotionAdapter.from_pretrained(adapter_id, torch_dtype=torch.float16)
        pipe = AnimateDiffPipeline.from_pretrained(base, motion_adapter=adapter, torch_dtype=torch.float16)
        # Scheduler recommended for AnimateDiff (smoother, less flicker than the checkpoint default)
        pipe.scheduler = DDIMScheduler.from_config(pipe.scheduler.config, clip_sample=False,
                                                   timestep_spacing="linspace", beta_schedule="linear",
                                                   steps_offset=1)
        pipe = pipe.to("cuda")
        _memory_savers(pipe, attention=False)
        return pipe
    base = base_model or model_setting("sd", Config.SD_MODEL)
    return _get("animatediff", f"{base}|{model_setting('animatediff', Config.ANIMATEDIFF_ADAPTER)}", load)


WAN_DEFAULT = "Wan-AI/Wan2.1-T2V-1.3B-Diffusers"
WAN22_DEFAULT = "Wan-AI/Wan2.2-TI2V-5B-Diffusers"
WAN22_14B_T2V = "Wan-AI/Wan2.2-T2V-A14B-Diffusers"
WAN22_14B_I2V = "Wan-AI/Wan2.2-I2V-A14B-Diffusers"
VIDEO_ENGINES = {
    "animatediff": "AnimateDiff (SD 1.5 motion adapter) — fastest, ~2 s clips, lowest quality",
    "wan": "Wan 2.1 T2V 1.3B — 480p, 16 fps, good motion (~8 GB VRAM)",
    "wan22": "Wan 2.2 TI2V 5B — 720p, 24 fps, text- and image-to-video (fits 16 GB with offload)",
    "wan22-14b": "Wan 2.2 A14B — 720p, 16 fps, highest local quality (slow on 16 GB; best on 24–32 GB)",
}
# engine -> setting keys/defaults for text-to-video and image-to-video, fps, max frames, portrait size, steps kind
WAN_SPECS = {
    "wan": {"t2v": ("wan", WAN_DEFAULT), "i2v": None, "fps": 16, "max": 81, "size": (480, 832), "steps": "wan", "big": False},
    "wan22": {"t2v": ("wan22", WAN22_DEFAULT), "i2v": ("wan22", WAN22_DEFAULT), "fps": 24, "max": 121,
              "size": (704, 1280), "steps": "wan", "big": False},
    "wan22-14b": {"t2v": ("wan22_14b_t2v", WAN22_14B_T2V), "i2v": ("wan22_14b_i2v", WAN22_14B_I2V), "fps": 16,
                  "max": 81, "size": (720, 1280), "steps": "wan14b", "big": True},
}
WAN_MEMORY_MODES = {
    "auto": "Auto (5B: offload · 14B: 4-bit if bitsandbytes is installed, else sequential offload)",
    "gpu": "All on GPU (needs ≥ 24 GB for 5B, ≥ 48 GB for 14B)",
    "offload": "Model CPU offload (moves parts to the GPU when needed)",
    "sequential": "Sequential offload (lowest VRAM, very slow)",
    "8bit": "8-bit weights + offload (bitsandbytes; 14B on 24 GB+)",
    "4bit": "4-bit weights + offload (bitsandbytes; 14B on 16 GB, small quality loss)",
}


def video_engine():
    eng = model_setting("video_engine", "animatediff")
    return eng if eng in VIDEO_ENGINES else "animatediff"


def engine_supports_image(engine=None):
    spec = WAN_SPECS.get(engine or video_engine())
    return bool(spec and spec["i2v"])


def wan_memory_mode(big):
    mode = model_setting("wan_memory", "auto")
    if mode not in WAN_MEMORY_MODES:
        mode = "auto"
    if mode == "auto":
        if not big:
            return "offload"
        import importlib.util
        return "4bit" if importlib.util.find_spec("bitsandbytes") else "sequential"
    return mode


def get_wan(engine="wan", image=False):
    spec = WAN_SPECS[engine]
    key, default = spec["i2v" if image else "t2v"]
    mode = wan_memory_mode(spec["big"])

    def load(mid):
        torch = _require_cuda()
        import diffusers
        from diffusers import AutoencoderKLWan
        cls = getattr(diffusers, "WanImageToVideoPipeline" if image else "WanPipeline", None)
        if cls is None:
            raise RuntimeError(f"diffusers {diffusers.__version__} has no Wan pipeline — pip install -U diffusers")
        kw = {}
        if mode in ("8bit", "4bit"):
            from diffusers import PipelineQuantizationConfig
            comps = ["transformer", "transformer_2"] if spec["big"] else ["transformer"]
            qkw = {"load_in_8bit": True} if mode == "8bit" else {
                "load_in_4bit": True, "bnb_4bit_quant_type": "nf4", "bnb_4bit_compute_dtype": torch.bfloat16}
            kw["quantization_config"] = PipelineQuantizationConfig(
                quant_backend=f"bitsandbytes_{mode}", quant_kwargs=qkw, components_to_quantize=comps)
        vae = AutoencoderKLWan.from_pretrained(mid, subfolder="vae", torch_dtype=torch.float32)
        pipe = cls.from_pretrained(mid, vae=vae, torch_dtype=torch.bfloat16, **kw)
        if mode == "gpu":
            pipe = pipe.to("cuda")
        elif mode == "sequential":
            pipe.enable_sequential_cpu_offload()
        else:
            pipe.enable_model_cpu_offload()
        log.info("Wan %s %s loaded (%s)", engine, "i2v" if image else "t2v", mode)
        return pipe
    return _get(f"{engine}-{'i2v' if image else 't2v'}", f"{model_setting(key, default)}|{mode}", load_split(load))


def load_split(load):
    """Cache key is "<model id>|<memory mode>"; loaders only need the id."""
    return lambda key: load(key.split("|")[0])


def svd_model_id():
    return model_setting("svd", "")  # empty = image-to-video motion disabled


def get_svd():
    model_id = svd_model_id()
    if not model_id:
        raise RuntimeError("Stable Video Diffusion is not configured (Settings → AI models).")

    def load(mid):
        torch = _require_cuda()
        from diffusers import StableVideoDiffusionPipeline
        pipe = StableVideoDiffusionPipeline.from_pretrained(mid, torch_dtype=torch.float16, variant="fp16")
        pipe.enable_model_cpu_offload()  # keeps peak VRAM well under 16 GB
        return pipe
    return _get("svd", model_id, load)


# ------------------------------------------------------------ generators
def _seed_gen(seed):
    import torch
    return torch.Generator(device="cuda").manual_seed(int(seed))


def generate_image(prompt, out_path, width=512, height=768, negative="", seed=42, steps=None, guidance=6.5,
                   base_model=None):
    """Text-to-image with the given (or configured) SD 1.5 checkpoint. Raises on failure."""
    pipe = get_sd(base_model)
    import torch
    with generation_lock, torch.inference_mode():
        image = pipe(prompt=prompt, negative_prompt=negative, width=width, height=height,
                     num_inference_steps=steps or quality("sd"), guidance_scale=guidance,
                     generator=_seed_gen(seed)).images[0]
    image.save(out_path)
    torch.cuda.empty_cache()
    return out_path


def generate_motion_clip(prompt, out_path, negative="", seed=42, width=512, height=512, frames=16, steps=None,
                         base_model=None):
    """Text-to-video clip with AnimateDiff (16 frames is what the adapter was trained on)."""
    pipe = get_animatediff(base_model)
    import imageio
    import numpy as np
    import torch
    with generation_lock, torch.inference_mode():
        result = pipe(prompt=prompt, negative_prompt=negative, num_frames=frames, width=width, height=height,
                      num_inference_steps=steps or quality("animatediff"), guidance_scale=7.5,
                      generator=_seed_gen(seed)).frames[0]
    imageio.mimsave(out_path, [np.array(f) for f in result], fps=8, quality=9)
    torch.cuda.empty_cache()
    return out_path


def wan_frames(duration, fps, max_frames):
    """Frames covering `duration` seconds, shaped 4k+1 as Wan requires."""
    n = int(round((duration or 5) * fps))
    n = (max(n, 33) - 1 + 3) // 4 * 4 + 1  # round UP to 4k+1 so the clip covers the narration
    return min(n, max_frames)


def wan_size(engine, aspect):
    pw, ph = WAN_SPECS[engine]["size"]
    if aspect == "9:16":
        return pw, ph
    if aspect == "1:1":
        return pw, pw
    return ph, pw


def generate_wan_clip(prompt, out_path, negative="", seed=42, aspect="9:16", duration=None, engine="wan", image=None):
    """Text-to-video, or image-to-video when `image` (a keyframe path) is given. Raises on failure."""
    spec = WAN_SPECS[engine]
    if image and not spec["i2v"]:
        raise RuntimeError(f"{engine} cannot animate images — choose Wan 2.2")
    pipe = get_wan(engine, image=bool(image))
    import torch
    from diffusers.utils import export_to_video
    w, h = wan_size(engine, aspect)
    kw = dict(prompt=prompt, negative_prompt=negative, height=h, width=w,
              num_frames=wan_frames(duration, spec["fps"], spec["max"]), num_inference_steps=quality(spec["steps"]),
              generator=_seed_gen(seed))
    if spec["big"]:
        kw.update(guidance_scale=4.0, guidance_scale_2=3.0)  # A14B: high-noise / low-noise experts
    else:
        kw["guidance_scale"] = 5.0
    if image:
        from PIL import Image, ImageOps
        kw["image"] = ImageOps.fit(Image.open(image).convert("RGB"), (w, h), Image.LANCZOS)
    with generation_lock, torch.inference_mode():
        result = pipe(**kw).frames[0]
    export_to_video(result, out_path, fps=spec["fps"])
    torch.cuda.empty_cache()
    return out_path


def generate_video_clip(prompt, out_path, negative="", seed=42, aspect="9:16", duration=None, base_model=None,
                        image=None):
    """Dispatch to the engine chosen in Settings. With `image`, animate that keyframe (Wan 2.2 or SVD)."""
    engine = video_engine()
    if engine in WAN_SPECS and (not image or WAN_SPECS[engine]["i2v"]):
        return generate_wan_clip(prompt, out_path, negative, seed, aspect, duration, engine, image=image)
    if image:
        return animate_image(image, out_path, seed=seed, portrait=aspect == "9:16")
    w, h = {"9:16": (512, 768), "1:1": (512, 512)}.get(aspect, (768, 512))
    return generate_motion_clip(prompt, out_path, negative, seed, width=w, height=h, frames=16,
                                base_model=base_model)


def animate_image(image_path, out_path, seed=42, portrait=True):
    """Image-to-video with Stable Video Diffusion (opt-in). Raises on failure."""
    pipe = get_svd()
    import torch
    from diffusers.utils import export_to_video
    from PIL import Image, ImageOps
    size = (576, 1024) if portrait else (1024, 576)
    img = ImageOps.fit(Image.open(image_path).convert("RGB"), size)
    with generation_lock, torch.inference_mode():
        result = pipe(img, height=size[1], width=size[0], decode_chunk_size=4,
                      motion_bucket_id=127, noise_aug_strength=0.02, generator=_seed_gen(seed)).frames[0]
    export_to_video(result, out_path, fps=7)
    torch.cuda.empty_cache()
    return out_path
