"""Train the handwriting digit model used by handwriting.py (a developer tool: needs PyTorch).

    pip install torch numpy
    curl -LO https://storage.googleapis.com/tensorflow/tf-keras-datasets/mnist.npz
    python -m mabixai.backend.board.train_digits mnist.npz

Data: MNIST (60 000 handwritten digits) plus synthetic finger-style digits drawn from glyphs.py with
random slant, size, wobble and stroke width, rendered by the same code the server uses at run time.
Training adds random rotation, shear, shift and thicker/thinner strokes. Writes digits_cnn.npz
(float16 weights, ~160 KB) next to this file.
"""
import argparse
import math
import os
import time

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from . import glyphs, handwriting


class Net(nn.Module):
    def __init__(self):
        super().__init__()
        self.c1 = nn.Conv2d(1, 16, 5)
        self.c2 = nn.Conv2d(16, 32, 5)
        self.f1 = nn.Linear(32 * 4 * 4, 128)
        self.f2 = nn.Linear(128, 10)
        self.drop = nn.Dropout(0.3)

    def forward(self, x):
        x = F.max_pool2d(F.relu(self.c1(x)), 2)
        x = F.max_pool2d(F.relu(self.c2(x)), 2)
        x = self.drop(F.relu(self.f1(x.flatten(1))))
        return self.f2(x)


def synthetic(n, seed=0):
    """Finger-style digits from the single-stroke glyphs, randomly distorted."""
    rng = np.random.default_rng(seed)
    xs, ys = np.zeros((n, 28, 28), np.float32), np.zeros(n, np.int64)
    for i in range(n):
        d = int(rng.integers(10))
        a = math.radians(rng.normal(0, 8))
        sh, sx = rng.normal(0, 0.15), rng.uniform(0.7, 1.25)
        m = np.array([[math.cos(a) * sx, -math.sin(a) + sh], [math.sin(a) * sx, math.cos(a)]])
        strokes = []
        for s in glyphs.GLYPHS[str(d)]:
            p = np.asarray(s, np.float32) @ m.T * 100
            t = np.linspace(0, 1, len(p))[:, None]
            wob = rng.normal(0, 2.5, (1, 2)) * np.sin(t * math.pi * rng.uniform(1, 3) + rng.uniform(0, 6))
            strokes.append(p + wob + rng.normal(0, 0.6, p.shape))
        xs[i] = handwriting.render([s.astype(np.float32) for s in strokes], width=rng.uniform(1.7, 3.2))
        ys[i] = d
    return xs, ys


def augment(x):
    n = x.shape[0]
    a = (torch.rand(n) - 0.5) * math.radians(28)
    s = 1 + (torch.rand(n) - 0.5) * 0.3
    sh = (torch.rand(n) - 0.5) * 0.4
    theta = torch.zeros(n, 2, 3)
    theta[:, 0, 0], theta[:, 0, 1] = torch.cos(a) / s, -torch.sin(a) / s + sh
    theta[:, 1, 0], theta[:, 1, 1] = torch.sin(a) / s, torch.cos(a) / s
    theta[:, :, 2] = (torch.rand(n, 2) - 0.5) * 0.25
    x = F.grid_sample(x, F.affine_grid(theta, x.shape, align_corners=False), align_corners=False)
    r = torch.rand(n)
    thick, thin = r < 0.25, (r >= 0.25) & (r < 0.4)
    if thick.any():
        x[thick] = F.max_pool2d(x[thick], 3, 1, 1)
    if thin.any():
        eroded = -F.max_pool2d(-F.pad(x[thin], (0, 1, 0, 1)), 2, 1)  # 2x2 minimum: thinner strokes
        x[thin] = torch.maximum(eroded, x[thin] * 0.35)
    return x


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mnist", help="mnist.npz (x_train, y_train, x_test, y_test)")
    ap.add_argument("--epochs", type=int, default=6)
    ap.add_argument("--synthetic", type=int, default=20000)
    ap.add_argument("--out", default=handwriting.MODEL_PATH)
    args = ap.parse_args()
    torch.manual_seed(0)
    z = np.load(args.mnist)
    xtr, ytr = z["x_train"].astype(np.float32) / 255, z["y_train"].astype(np.int64)
    xte, yte = z["x_test"].astype(np.float32) / 255, z["y_test"].astype(np.int64)
    t = time.time()
    sx, sy = synthetic(args.synthetic)
    vx, vy = synthetic(2000, seed=99)
    print(f"synthetic digits: {len(sx)} in {time.time() - t:.0f} s")
    x = torch.tensor(np.concatenate([xtr, sx]))[:, None]
    y = torch.tensor(np.concatenate([ytr, sy]))
    norm = lambda v: (v - 0.1307) / 0.3081  # noqa: E731
    net = Net()
    opt = torch.optim.Adam(net.parameters(), 1e-3)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, 3e-3, total_steps=args.epochs * math.ceil(len(x) / 128))
    for ep in range(args.epochs):
        net.train()
        perm = torch.randperm(len(x))
        for i in range(0, len(x), 128):
            idx = perm[i:i + 128]
            loss = F.cross_entropy(net(norm(augment(x[idx]))), y[idx])
            opt.zero_grad()
            loss.backward()
            opt.step()
            sched.step()
        net.eval()
        with torch.no_grad():
            acc = (net(norm(torch.tensor(xte)[:, None])).argmax(1).numpy() == yte).mean()
            sacc = (net(norm(torch.tensor(vx)[:, None])).argmax(1).numpy() == vy).mean()
        print(f"epoch {ep + 1}: MNIST test {acc:.4f}  synthetic finger digits {sacc:.4f}  ({time.time() - t:.0f} s)")
    sd = {k: v.detach().numpy().astype(np.float16) for k, v in net.state_dict().items()}
    np.savez_compressed(args.out, c1w=sd["c1.weight"], c1b=sd["c1.bias"], c2w=sd["c2.weight"], c2b=sd["c2.bias"],
                        f1w=sd["f1.weight"], f1b=sd["f1.bias"], f2w=sd["f2.weight"], f2b=sd["f2.bias"])
    print(f"wrote {args.out} ({os.path.getsize(args.out) // 1024} KB)")


if __name__ == "__main__":
    main()
