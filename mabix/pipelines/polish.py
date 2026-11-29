"""Post-processing that makes generated clips look better.

upscale:  "ai"      — Real-ESRGAN compact models via `spandrel` (pip install spandrel), on the GPU.
                      Realistic styles use realesr-general-x4v3, stylised/anime use realesr-animevideov3.
                      Weights (~5 MB each) download once from the Real-ESRGAN GitHub releases.
          "lanczos" — ffmpeg lanczos resize + light unsharp mask (always available).
smooth:   frame interpolation of the final video with ffmpeg motion-compensated `minterpolate`
          (24 → 48 fps). CPU-only; adds a few minutes for a 30 s video.

What runs is chosen by the quality preset (Settings → AI models):
  cinematic → AI upscale + smooth · high → lanczos upscale · balanced/fast → none
and can be overridden with the polish_upscale / polish_smooth settings.
Every step logs what it did; failures fall back (AI → lanczos → untouched), never silently.
"""
import logging
import os
import shutil
import subprocess
import urllib.request

from . import models

log = logging.getLogger(__name__)
WEIGHTS = {
    "general": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-general-x4v3.pth",
    "anime": "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-animevideov3.pth",
}
CACHE = os.path.join(os.path.expanduser("~"), ".cache", "mabix", "esrgan")
UPSCALE_MODES = {"auto": "Auto (by quality)", "off": "Off", "lanczos": "Lanczos + sharpen (fast)",
                 "ai": "AI upscale — Real-ESRGAN (best)"}
SMOOTH_MODES = {"auto": "Auto (by quality)", "off": "Off", "on": "On — interpolate to 48 fps"}


def plan():
    """(upscale_mode, smooth) for the current settings."""
    q = models.quality_level()
    up = models.model_setting("polish_upscale", "auto")
    sm = models.model_setting("polish_smooth", "auto")
    if up not in UPSCALE_MODES:
        up = "auto"
    if up == "auto":
        up = {"cinematic": "ai", "high": "lanczos"}.get(q, "off")
    smooth = {"on": True, "off": False}.get(sm, q == "cinematic")
    return up, smooth


def _ffmpeg():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise RuntimeError("ffmpeg not found") from exc


def _run(args, timeout=1800):
    p = subprocess.run([_ffmpeg(), "-y", "-v", "error", *args], capture_output=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode(errors="ignore")[-400:])


def upscale_lanczos(src, dst, w, h):
    """Cover-fit to w×h with lanczos and a light sharpen (keeps audio if any)."""
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h},"
          "unsharp=5:5:0.6:5:5:0.0")
    _run(["-i", src, "-vf", vf, "-c:v", "libx264", "-crf", "16", "-preset", "medium", "-pix_fmt", "yuv420p",
          "-c:a", "copy", dst])
    return dst


def _weights(kind):
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, os.path.basename(WEIGHTS[kind]))
    if not os.path.exists(path):
        log.info("Downloading Real-ESRGAN weights %s", WEIGHTS[kind])
        tmp = path + ".part"
        urllib.request.urlretrieve(WEIGHTS[kind], tmp)
        os.replace(tmp, path)
    return path


_esrgan = {}


def _esrgan_model(kind):
    if kind not in _esrgan:
        import torch
        from spandrel import ModelLoader
        m = ModelLoader().load_from_file(_weights(kind))
        m = m.to("cuda" if torch.cuda.is_available() else "cpu").eval()
        if torch.cuda.is_available():
            m = m.half()
        _esrgan[kind] = m
    return _esrgan[kind]


def upscale_ai(src, dst, w, h, stylized=False):
    """Real-ESRGAN ×4 per frame, then lanczos down to exactly w×h (cover fit)."""
    import imageio
    import numpy as np
    import torch
    from PIL import Image, ImageOps
    kind = "anime" if stylized else "general"
    model = _esrgan_model(kind)
    reader = imageio.get_reader(src)
    fps = reader.get_meta_data().get("fps") or _probe_fps(src)
    frames_out = []
    dev = next(model.model.parameters()).device
    with models.generation_lock, torch.inference_mode():
        for frame in reader:
            t = torch.from_numpy(frame).permute(2, 0, 1).unsqueeze(0).to(dev)
            t = t.half() / 255.0 if dev.type == "cuda" else t.float() / 255.0
            out = model(t).clamp(0, 1)[0].permute(1, 2, 0).float().cpu().numpy()
            img = Image.fromarray((out * 255).round().astype(np.uint8))
            frames_out.append(np.asarray(ImageOps.fit(img, (w, h), Image.LANCZOS)))
    reader.close()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    imageio.mimsave(dst, frames_out, fps=fps, codec="libx264", quality=9, macro_block_size=8,
                    ffmpeg_params=["-crf", "16", "-pix_fmt", "yuv420p"])
    return dst


def _probe_fps(src):
    try:
        from moviepy import VideoFileClip
        c = VideoFileClip(src, audio=False)
        fps = c.fps
        c.close()
        return fps or 24
    except Exception:
        return 24


def upscale_clip(src, w, h, stylized=False, log_fn=lambda m: None):
    """Upscale a scene clip to the final frame size. Returns the new path (or src when nothing ran)."""
    mode, _ = plan()
    if mode == "off":
        return src
    dst = os.path.splitext(src)[0] + f"_up{w}x{h}.mp4"
    if mode == "ai":
        try:
            upscale_ai(src, dst, w, h, stylized)
            log_fn(f"AI-upscaled clip to {w}×{h} (Real-ESRGAN {'anime' if stylized else 'general'})")
            return dst
        except Exception as exc:
            log_fn(f"⚠ AI upscale unavailable ({exc.__class__.__name__}: {str(exc)[:120]}) — using lanczos")
    try:
        upscale_lanczos(src, dst, w, h)
        log_fn(f"Upscaled clip to {w}×{h} (lanczos + sharpen)")
        return dst
    except Exception as exc:
        log_fn(f"⚠ Upscale failed ({exc}); keeping original clip")
        return src


def smooth_video(src, fps=48, log_fn=lambda m: None):
    """Motion-interpolate the final video in place to `fps`. Returns True when it ran."""
    _, smooth = plan()
    if not smooth:
        return False
    tmp = os.path.splitext(src)[0] + "_smooth.mp4"
    try:
        _run(["-i", src, "-vf", f"minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1",
              "-c:v", "libx264", "-crf", "17", "-preset", "medium", "-pix_fmt", "yuv420p", "-c:a", "copy",
              "-movflags", "+faststart", tmp], timeout=3600)
        os.replace(tmp, src)
        log_fn(f"Smoothed motion to {fps} fps (frame interpolation)")
        return True
    except Exception as exc:
        if os.path.exists(tmp):
            os.remove(tmp)
        log_fn(f"⚠ Motion smoothing failed ({str(exc)[:160]}); video kept at original frame rate")
        return False
