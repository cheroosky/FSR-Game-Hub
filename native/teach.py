"""Teaches the upscaler: a small network that turns a game's small, jagged frames into full-size ones by remembering earlier frames.

    nice -n 19 python3 teach.py FILMS.bin CHECK.bin OUT.pt MINUTES [START.pt]

Needs PyTorch, and runs on the processor on purpose: training on the graphics card can hang it, and everything on screen with it.

Films come from "fgh-lab train". Each frame is made from three things: the small new picture, the last finished picture moved to where
things are now, and where in the pixel the game sampled this time. The network only decides how to mix them; it never paints freely,
so it can't invent things. CHECK films are worlds it never saw, and are also given to the usual methods for comparison."""

import sys
import time

import numpy as np
import torch
from torch import nn

W, H, FRAMES, CH = 192, 128, 8, 32


def films(path, w=W, h=H, frames=FRAMES):
    return np.memmap(path, np.uint32, "r").reshape(-1, frames, w * h * 7)


def unpack(d, w=W, h=H):
    """one frame of several films -> small picture, motion (in small pixels), depth, perfect picture"""
    n = len(d)
    d = np.ascontiguousarray(d)
    rgb = lambda x, w, h: (x.view(np.uint8).reshape(n, h, w, 4)[..., :3].transpose(0, 3, 1, 2) / np.float32(255))
    a = w * h
    return (rgb(np.ascontiguousarray(d[:, :a]), w, h), np.ascontiguousarray(d[:, a:2 * a]).view(np.float16).reshape(n, h, w, 2).astype(np.float32),
            np.ascontiguousarray(d[:, 2 * a:3 * a]).view(np.float32).reshape(n, h, w), rgb(np.ascontiguousarray(d[:, 3 * a:]), 2 * w, 2 * h))


def halton(i, base):
    f, r = 1.0, 0.0
    while i:
        f /= base
        r += f * (i % base)
        i //= base
    return r - 0.5


def jitter(i):
    return halton(i % 16 + 1, 2), halton(i % 16 + 1, 3)


def follow(mv, depth):
    """Motion for the full-size picture. At edges the nearer thing's motion counts, or its outline would be left behind."""
    n, h, w, _ = mv.shape
    best, out = depth.copy(), mv.copy()
    pad_d, pad_m = np.pad(depth, ((0, 0), (1, 1), (1, 1)), "edge"), np.pad(mv, ((0, 0), (1, 1), (1, 1), (0, 0)), "edge")
    for y in range(3):
        for x in range(3):
            d = pad_d[:, y:y + h, x:x + w]
            closer = d < best
            best = np.where(closer, d, best)
            out = np.where(closer[..., None], pad_m[:, y:y + h, x:x + w], out)
    return out.repeat(2, 1).repeat(2, 2) * 2


def cubic(t):
    return np.stack([t * (-.5 + t * (1 - .5 * t)), 1 + t * t * (-2.5 + 1.5 * t), t * (.5 + t * (2 - 1.5 * t)), t * t * (-.5 + .5 * t)], 0)


def move(old, mv):
    """The old full-size picture, moved to where things are now (sharp cubic filter). Also says where there was no old picture."""
    n, c, h, w = old.shape
    y, x = np.mgrid[:h, :w].astype(np.float32)
    sx, sy = x + mv[..., 0], y + mv[..., 1]
    x0, y0 = np.floor(sx), np.floor(sy)
    fx, fy = cubic(sx - x0), cubic(sy - y0)
    x0, y0 = x0.astype(np.int32), y0.astype(np.int32)
    flat = old.transpose(0, 2, 3, 1).reshape(-1, c)
    first = (np.arange(n) * h * w)[:, None, None]
    out = np.zeros((n, h, w, c), np.float32)
    for j in range(4):
        row = np.clip(y0 + j - 1, 0, h - 1) * w + first
        for i in range(4):
            out += (fx[i] * fy[j])[..., None] * flat[row + np.clip(x0 + i - 1, 0, w - 1)]
    seen = (sx >= 0) & (sx <= w - 1) & (sy >= 0) & (sy <= h - 1)
    return out.clip(0, 1).transpose(0, 3, 1, 2), seen[:, None].astype(np.float32)


class Upscaler(nn.Module):
    """All thinking happens at the small size, which is what makes it fast enough for a game."""

    def __init__(self):
        super().__init__()
        self.a = nn.Conv2d(3 + 12 + 4 + 1 + 2 + 1, CH, 3, padding=1)
        self.body = nn.ModuleList(nn.Conv2d(CH, CH, 3, padding=1) for _ in range(4))
        self.out = nn.Conv2d(CH, 4 * 9 + 4 + 4, 3, padding=1)
        with torch.no_grad():
            self.out.weight *= 0.1
            self.out.bias *= 0.1

    def forward(self, small, old, seen, depth, jit):
        n, _, h, w = small.shape
        fold = lambda x: x.reshape(n, -1, h, 2, w, 2).permute(0, 1, 3, 5, 2, 4).reshape(n, -1, h, w)
        light = (small[:, 0:1] * .3 + small[:, 1:2] * .59 + small[:, 2:3] * .11)
        past = fold(old)
        past_light = past[:, 0:4].mean(1, True) * .3 + past[:, 4:8].mean(1, True) * .59 + past[:, 8:12].mean(1, True) * .11
        x = torch.cat([small, past, fold(seen), depth, jit.reshape(n, 2, 1, 1).expand(n, 2, h, w), (light - past_light).abs()], 1)
        x = self.a(x).relu()
        for i in range(0, 4, 2):
            x = x + self.body[i + 1](self.body[i](x).relu())
            x = x.relu()
        x = self.out(x)
        # for each of the 4 full-size pixels in a small one: how to mix the 9 small pixels around it ...
        k = x[:, :36].reshape(n, 4, 9, h, w)
        near = self.start(jit).reshape(n, 4, 9, 1, 1)
        k = near + k
        k = k + (1 - k.sum(2, True)) / 9
        p = nn.functional.pad(small, (1, 1, 1, 1), mode="replicate")
        around = torch.stack([p[:, :, j:j + h, i:i + w] for j in range(3) for i in range(3)], 1)      # n 9 3 h w
        fresh = (k.unsqueeze(3) * around.unsqueeze(1)).sum(2)                                                # n 4 3 h w
        # ... how far to trust the past, and how far the past may stray from what is there now
        trust = (x[:, 36:40] + 2.0).sigmoid().unsqueeze(2) * fold(seen).unsqueeze(2)
        past = past.reshape(n, 3, 4, h, w).permute(0, 2, 1, 3, 4)
        slack = x[:, 40:44].sigmoid().unsqueeze(2) * 0.5
        low, high = around.amin(1, True), around.amax(1, True)
        past = past.maximum(low - slack).minimum(high + slack)
        y = fresh * (1 - trust) + past * trust
        return y.permute(0, 2, 1, 3, 4).reshape(n, 3, 2, 2, h, w).permute(0, 1, 4, 2, 5, 3).reshape(n, 3, 2 * h, 2 * w)

    @staticmethod
    def start(jit):
        """A plain distance-weighted mix, which the network only corrects. The small pixels sit where the jitter put them."""
        gx = torch.tensor([i for _ in range(3) for i in (-1., 0., 1.)]).reshape(1, 1, 9)
        gy = torch.tensor([j for j in (-1., 0., 1.) for _ in range(3)]).reshape(1, 1, 9)
        tx, ty = torch.tensor([-.25, .25, -.25, .25]).reshape(1, 4, 1), torch.tensor([-.25, -.25, .25, .25]).reshape(1, 4, 1)
        dx, dy = gx + jit[:, 0].reshape(-1, 1, 1) - tx, gy + jit[:, 1].reshape(-1, 1, 1) - ty
        w = ((dx * dx + dy * dy) * -2.5).exp()
        return w / w.sum(2, True)


# ---- the usual methods, for comparison

def single(small, jit):
    """Only the new picture, enlarged with a sharp cubic filter."""
    n, _, h, w = small.shape
    y, x = np.mgrid[:2 * h, :2 * w].astype(np.float32)
    mv = np.stack([(x + .5) / 2 - .5 - jit[0] - x, (y + .5) / 2 - .5 - jit[1] - y], -1)
    big = np.zeros((n, 3, 2 * h, 2 * w), np.float32)
    big[:, :, :h, :w] = small
    big[:, :, h:, :w] = small[:, :, -1:]
    big[:, :, :, w:] = big[:, :, :, w - 1:w]
    return move(big, np.broadcast_to(mv, (n, *mv.shape)))[0]


def by_hand(small, old, seen, jit):
    """Remembers earlier frames with fixed rules, the way FSR 2 and other non-AI upscalers do: new samples count more the closer
    they are to a pixel, and the past is kept within the colors that are around now."""
    n, _, h, w = small.shape
    y, x = np.mgrid[:2 * h, :2 * w].astype(np.float32)
    dx, dy = (x + .5) / 2 - np.floor(x / 2) - .5 - jit[0], (y + .5) / 2 - np.floor(y / 2) - .5 - jit[1]
    near = np.exp(-(dx * dx + dy * dy) * 4.0)
    p = np.pad(small, ((0, 0), (0, 0), (1, 1), (1, 1)), "edge")
    around = np.stack([p[:, :, j:j + h, i:i + w] for j in range(3) for i in range(3)])
    mean, dev = around.mean(0), around.std(0)
    big = lambda v: v.repeat(2, 2).repeat(2, 3)
    past = old.clip(big(mean - 1.5 * dev), big(mean + 1.5 * dev))
    a = np.where(seen > 0, 0.16 * near, 1.0)
    return past * (1 - a) + single(small, jit) * a


def db(a, b):
    return float(np.mean(-10 * np.log10(((a - b) ** 2).mean((1, 2, 3)) + 1e-9)))


def flicker(now, before, truth, truth_before):
    """Change from frame to frame that isn't in the perfect film: shimmer."""
    return float(np.abs((now - before) - (truth - truth_before)).mean()) * 255


def check(step, path, w=W, h=H, frames=FRAMES, limit=48):
    d = films(path, w, h, frames)[:limit]
    totals = {k: [0.0, 0.0, 0] for k in ("one frame", "by hand", "ours")}
    past, last = {}, {}
    for i in range(frames):
        small, mv, depth, truth = unpack(d[:, i], w, h)
        jit, full = jitter(i), follow(mv, depth)
        for name in totals:
            old, seen = move(past[name], full) if past else (np.zeros_like(truth), np.zeros_like(truth[:, :1]))
            if name == "one frame":
                out = single(small, jit)
            elif name == "by hand":
                out = by_hand(small, old, seen, jit)
            else:
                out = step(small, old, seen, depth, jit)
            t = totals[name]
            if i >= frames // 2:
                t[0] += db(out, truth)
                t[1] += flicker(out, last[name], truth, last["truth"])
                t[2] += 1
            last[name] = out
        past = {k: last[k].clip(0, 1) for k in totals}
        last["truth"] = truth
    return {k: (round(v[0] / v[2], 2), round(v[1] / v[2], 2)) for k, v in totals.items()}


def main():
    path, test, out, minutes = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])
    torch.manual_seed(1)
    net = Upscaler()
    if len(sys.argv) > 5:
        net.load_state_dict(torch.load(sys.argv[5], weights_only=True))
    print(sum(v.numel() for v in net.parameters()), "numbers to learn")
    opt = torch.optim.Adam(net.parameters(), 2e-3)
    tensor = lambda a: torch.from_numpy(np.ascontiguousarray(a))

    def learn(small, old, seen, depth, jit, truth):
        opt.zero_grad()
        y = net(small, old, seen, depth, jit)
        e = y - truth
        gx, gy = e[:, :, :, 1:] - e[:, :, :, :-1], e[:, :, 1:] - e[:, :, :-1]
        loss = (e.square() + 1e-6).sqrt().mean() + 0.5 * ((gx.square() + 1e-6).sqrt().mean() + (gy.square() + 1e-6).sqrt().mean())
        loss.backward()
        opt.step()
        return loss.item(), y.detach()

    @torch.no_grad()
    def step(small, old, seen, depth, jit):
        return net(*map(tensor, (small, old, seen, depth[:, None])), torch.tensor([jit]).expand(len(small), 2)).numpy()

    d = films(path)
    rng, start, n, told, seen_loss = np.random.default_rng(1), time.time(), 0, time.time(), []
    while (spent := time.time() - start) < minutes * 60:
        opt.param_groups[0]["lr"] = 2e-3 * min(1, (n + 1) / 100) * (0.5 + 0.5 * np.cos(np.pi * spent / minutes / 60)) + 1e-5
        pick = d[np.sort(rng.integers(0, len(d), 8))]
        old, seen, offset = np.zeros((8, 3, 2 * H, 2 * W), np.float32), np.zeros((8, 1, 2 * H, 2 * W), np.float32), 0
        for i in range(FRAMES):
            small, mv, depth, truth = unpack(pick[:, i])
            if i:
                old, seen = move(last, follow(mv, depth))
            loss, y = learn(*map(tensor, (small, old, seen, depth[:, None])), torch.tensor([jitter(i)]).expand(8, 2), tensor(truth))
            last = y.numpy().clip(0, 1)
            seen_loss.append(loss)
            n += 1
        if time.time() - told > 30:
            told = time.time()
            print(f"{spent / 60:.1f} min, {n} steps, error {np.mean(seen_loss[-400:]):.4f}", flush=True)
    torch.save(net.state_dict(), out)
    print("(quality in dB, higher is better; shimmer, lower is better)")
    for name, v in check(step, test).items():
        print(f"{name:10} {v[0]:6} dB   shimmer {v[1]}")


if __name__ == "__main__":
    main()
