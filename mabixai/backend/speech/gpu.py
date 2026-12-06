"""How much GPU memory is free, asked from nvidia-smi (this does not open a CUDA context).

Models check it before they load onto the GPU. When the GPU's memory runs out, some NVIDIA drivers
(seen with 595.71 on an RTX 5080) hit a fatal error in their memory manager ("uvm encountered global
fatal error ... requiring os reboot"), the desktop crashes and the PC has to be restarted. Loading on
the CPU when there is not enough room avoids that.
"""
import logging
import shutil
import subprocess

log = logging.getLogger("mabcat.gpu")


def free_mb(index=0):
    """Free memory of one GPU in MB, or None when it cannot be read (no NVIDIA GPU, no nvidia-smi)."""
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(["nvidia-smi", f"--id={index}", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5).stdout
        return int(float(out.split()[0]))
    except Exception:
        return None


def room_for(name, need_mb, index=0):
    """True when the GPU has need_mb free (or its free memory cannot be read). Logs the decision."""
    free = free_mb(index)
    if free is None:
        return True
    if free < need_mb:
        log.warning("%s: only %d MB of GPU memory free, needs about %d MB: loading it on the CPU instead "
                    "(the GPU is shared with the other models; see docs/mabcat/DEPLOYMENT.md)", name, free, need_mb)
        return False
    log.info("%s: %d MB of GPU memory free (needs about %d MB)", name, free, need_mb)
    return True
