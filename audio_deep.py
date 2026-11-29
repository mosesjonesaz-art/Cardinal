#!/usr/bin/env python3
"""Deeper study of a song, after audio.py: stereo/binaural map, noise map, rhythm and bass.

Writes to the same folder as audio.py (analysis/<song name>/ by default):

  stereo_map.png   pan and left/right correlation for every frequency band over time, left/right
                   time delays (the binaural cue), and the tonal / drums / noise share over time
  noise_map.png    how noise-like each octave is over time, and the whole-song stereo profile
  region_*.png     one per --region: band envelopes, modulation spectrum (how fast each band
                   pulses, in note values), bass pitch, and a drum grid of kick/snare/hats per 16th
  deep.json        every number behind the images

Usage:
  python audio_deep.py song.mp3                         # BPM read from audio.py's report, or detected
  python audio_deep.py song.mp3 --region 0:49-1:14 --region 2:36-3:01
  python audio_deep.py song.mp3 --bpm 135 --out DIR --skip-maps
"""
import argparse, json, os, re, subprocess, sys
import numpy as np
from scipy import signal
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter
from matplotlib.colors import LinearSegmentedColormap

BG = "#0d0d12"
plt.rcParams.update({"figure.facecolor": BG, "axes.facecolor": BG, "savefig.facecolor": BG,
                     "text.color": "#e8e8e8", "axes.labelcolor": "#e8e8e8", "xtick.color": "#c8c8c8",
                     "ytick.color": "#c8c8c8", "axes.edgecolor": "#555", "font.size": 11})
SPEK = LinearSegmentedColormap.from_list("spek", ["#000000", "#08083a", "#1a1aa8", "#6a1fb0", "#c8203a",
                                                  "#ff6a00", "#ffc800", "#fff4a0", "#ffffff"])
EPS = 1e-12


def mmss(t, _=None):
    t = max(0, float(t)); return f"{int(t // 60)}:{int(t % 60):02d}"


def pt(s):
    if ":" in s:
        m, x = s.split(":"); return int(m) * 60 + float(x)
    return float(s)


def decode(path, sr):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "f32le", "-ac", "2", "-ar", str(sr), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, 2).T.copy()


def third_oct_edges(lo=25, hi=20000):
    c = [lo]
    while c[-1] * 2 ** (1 / 3) < hi:
        c.append(c[-1] * 2 ** (1 / 3))
    return np.array(c)


def stereo_noise_maps(x, sr, out, name, rep):
    nfft, hop = 4096, int(0.05 * sr)
    f, t, L = signal.stft(x[0], fs=sr, nperseg=nfft, noverlap=nfft - hop, boundary=None, padded=False)
    _, _, R = signal.stft(x[1], fs=sr, nperseg=nfft, noverlap=nfft - hop, boundary=None, padded=False)
    L = L.astype(np.complex64); R = R.astype(np.complex64)
    edges = third_oct_edges()
    nb = len(edges) - 1
    EL = np.zeros((nb, len(t)), np.float32); ER = np.zeros_like(EL); C = np.zeros_like(EL)
    for i in range(nb):
        sel = (f >= edges[i]) & (f < edges[i + 1])
        if not sel.any():
            continue
        l, r = L[sel], R[sel]
        EL[i] = (np.abs(l) ** 2).sum(0); ER[i] = (np.abs(r) ** 2).sum(0); C[i] = np.real(l * np.conj(r)).sum(0)
    # smooth over ~0.5 s (sum of energies, not ratios)
    k = np.ones(10) / 10
    sm = lambda a: signal.convolve2d(a, k[None, :], mode="same")
    ELs, ERs, Cs = sm(EL), sm(ER), sm(C)
    tot = ELs + ERs
    pan = (ERs - ELs) / (tot + EPS)
    corr = Cs / np.sqrt(ELs * ERs + EPS)
    edb = 10 * np.log10(tot + EPS); edb -= edb.max()
    mask = edb < -55
    centers = np.sqrt(edges[:-1] * edges[1:])

    # whole-song per band numbers
    band_corr = C.sum(1) / np.sqrt(EL.sum(1) * ER.sum(1) + EPS)
    band_pan = (ER.sum(1) - EL.sum(1)) / (ER.sum(1) + EL.sum(1) + EPS)
    # mid/side spectra
    M = (L + R) / 2; S = (L - R) / 2
    Mp = (np.abs(M) ** 2).mean(1); Sp = (np.abs(S) ** 2).mean(1)
    rep["per_band"] = [{"hz": round(float(c)), "corr": round(float(a), 3), "pan": round(float(b), 3),
                        "side_minus_mid_db": round(float(10 * np.log10(Sp[(f >= edges[i]) & (f < edges[i + 1])].sum() /
                                                                         (Mp[(f >= edges[i]) & (f < edges[i + 1])].sum() + EPS) + EPS)), 1)}
                       for i, (c, a, b) in enumerate(zip(centers, band_corr, band_pan))]
    # negative-correlation (out of phase) time share per band
    rep["out_of_phase_share_pct"] = {str(round(float(c))): round(float(100 * np.mean((corr[i] < 0) & ~mask[i])), 1)
                                     for i, c in enumerate(centers)}

    # ITD (inter-channel delay) per broad band over 0.5 s windows
    itd = {}
    win = int(0.5 * sr); maxlag = int(0.0015 * sr)
    for lo, hi in [(150, 600), (600, 2500), (2500, 9000)]:
        sos = signal.butter(4, [lo, hi], btype="band", fs=sr, output="sos")
        yl, yr = signal.sosfiltfilt(sos, x[0]), signal.sosfiltfilt(sos, x[1])
        lags, vals, tt = [], [], []
        for s in range(0, len(yl) - win, win // 2):
            a, b = yl[s:s + win], yr[s:s + win]
            if np.sqrt(np.mean(a * a) + np.mean(b * b)) < 1e-4:
                continue
            cc = signal.correlate(a, b, mode="full", method="fft")
            mid = len(cc) // 2
            seg = cc[mid - maxlag: mid + maxlag + 1] / (np.sqrt(np.sum(a * a) * np.sum(b * b)) + EPS)
            j = int(np.argmax(np.abs(seg)))
            lags.append((j - maxlag) / sr * 1000); vals.append(seg[j]); tt.append((s + win / 2) / sr)
        itd[f"{lo}-{hi}"] = (np.array(tt), np.array(lags), np.array(vals))
        lg = np.array(lags)
        rep.setdefault("itd", {})[f"{lo}-{hi}Hz"] = {
            "share_windows_delay_over_0.1ms_pct": round(float(100 * np.mean(np.abs(lg) > 0.1)), 1),
            "median_abs_delay_ms": round(float(np.median(np.abs(lg))), 3),
            "share_peak_corr_negative_pct": round(float(100 * np.mean(np.array(vals) < 0)), 1)}

    # noise: spectral flatness in octave bands (mid channel)
    oct_edges = [125, 250, 500, 1000, 2000, 4000, 8000, 16000]
    P = np.abs(M) ** 2
    flat = np.zeros((len(oct_edges) - 1, len(t)), np.float32)
    for i in range(len(oct_edges) - 1):
        sel = (f >= oct_edges[i]) & (f < oct_edges[i + 1])
        p = P[sel] + 1e-14
        flat[i] = np.exp(np.mean(np.log(p), 0)) / np.mean(p, 0)
    flat_s = signal.convolve2d(flat, k[None, :], mode="same")
    rep["flatness_median_by_octave"] = {f"{oct_edges[i]}-{oct_edges[i+1]}": round(float(np.median(flat[i])), 3)
                                        for i in range(len(oct_edges) - 1)}

    # HPSS shares over time (on 22.05k mono)
    import librosa
    y22 = librosa.resample(x.mean(0), orig_sr=sr, target_sr=22050)
    D = librosa.stft(y22, n_fft=2048, hop_length=512)
    Hm, Pm = librosa.decompose.hpss(np.abs(D), margin=2.0)
    Rm = np.maximum(np.abs(D) - Hm - Pm, 0)
    th = librosa.frames_to_time(np.arange(D.shape[1]), sr=22050, hop_length=512)
    def env(m):
        e = (m ** 2).sum(0); return np.convolve(e, np.ones(43) / 43, mode="same")
    eh, ep, er = env(Hm), env(Pm), env(Rm)
    tot_e = eh + ep + er + EPS
    rep["hpss_share_pct"] = {"harmonic": round(float(100 * eh.sum() / tot_e.sum()), 1),
                             "percussive": round(float(100 * ep.sum() / tot_e.sum()), 1),
                             "residual_noise": round(float(100 * er.sum() / tot_e.sum()), 1)}

    # ---- figure: stereo map
    fig, axs = plt.subplots(4, 1, figsize=(20, 17), gridspec_kw={"height_ratios": [3, 3, 1.6, 1.6]})
    fig.suptitle(f"{name}: stereo / binaural map", fontsize=15)
    ext = [t[0], t[-1], 0, nb]
    pim = np.ma.array(pan, mask=mask)
    cm = plt.get_cmap("coolwarm").copy(); cm.set_bad("black")
    a0 = axs[0].imshow(pim, aspect="auto", origin="lower", extent=ext, cmap=cm, vmin=-0.6, vmax=0.6,
                       interpolation="nearest")
    axs[0].set_title("pan by frequency band (blue = left, red = right, white = centre, black = silent)",
                     loc="left", fontsize=11)
    plt.colorbar(a0, ax=axs[0], pad=0.01)
    cim = np.ma.array(corr, mask=mask)
    cm2 = LinearSegmentedColormap.from_list("w", ["#ff00ff", "#ff3030", "#ffb000", "#30c060", "#1a2a6a"]).copy()
    cm2.set_bad("black")
    a1 = axs[1].imshow(cim, aspect="auto", origin="lower", extent=ext, cmap=cm2, vmin=-1, vmax=1,
                       interpolation="nearest")
    axs[1].set_title("L/R correlation by band (navy = mono/centred, green = wide, orange/red = very wide or "
                     "decorrelated, magenta = out of phase)", loc="left", fontsize=11)
    plt.colorbar(a1, ax=axs[1], pad=0.01)
    for ax in axs[:2]:
        ticks = [i for i, c in enumerate(centers) if any(abs(c - v) / v < 0.12 for v in
                                                         [31.5, 63, 125, 250, 500, 1000, 2000, 4000, 8000, 16000])]
        ax.set_yticks([i + 0.5 for i in ticks])
        ax.set_yticklabels([f"{centers[i]/1000:.0f}k" if centers[i] >= 1000 else f"{centers[i]:.0f}" for i in ticks])
        ax.set_ylabel("Hz")
        ax.xaxis.set_major_formatter(FuncFormatter(mmss))
    cols = {"150-600": "#ff2d2d", "600-2500": "#ffd21f", "2500-9000": "#2f8bff"}
    for kk, (tt, lg, vv) in itd.items():
        axs[2].plot(tt, lg, ".", ms=3, color=cols[kk], label=f"{kk} Hz")
    axs[2].set_ylim(-1.6, 1.6); axs[2].set_ylabel("delay ms (+ = R late)")
    axs[2].set_title("inter-channel time delay per band (0 = no Haas/binaural delay)", loc="left", fontsize=11)
    axs[2].legend(loc="upper right", fontsize=8, framealpha=0.3, ncol=3)
    axs[2].xaxis.set_major_formatter(FuncFormatter(mmss)); axs[2].set_xlim(t[0], t[-1])
    axs[3].stackplot(th, 100 * eh / tot_e, 100 * ep / tot_e, 100 * er / tot_e,
                     colors=["#ffd21f", "#ff2d2d", "#2f8bff"], labels=["harmonic (tonal)", "percussive (hits)",
                                                                      "residual (noise/texture)"])
    axs[3].set_ylim(0, 100); axs[3].set_xlim(th[0], th[-1]); axs[3].set_ylabel("% of energy")
    axs[3].legend(loc="upper right", fontsize=8, framealpha=0.3, ncol=3)
    axs[3].set_title("tonal vs percussive vs noise share over time", loc="left", fontsize=11)
    axs[3].xaxis.set_major_formatter(FuncFormatter(mmss))
    fig.tight_layout(); fig.savefig(os.path.join(out, "stereo_map.png"), dpi=100); plt.close(fig)

    # ---- figure: noise map + per-band stereo profile
    fig, axs = plt.subplots(2, 1, figsize=(20, 11), gridspec_kw={"height_ratios": [1.3, 1.6]})
    im = axs[0].imshow(flat_s, aspect="auto", origin="lower", extent=[t[0], t[-1], 0, len(oct_edges) - 1],
                       cmap=SPEK, vmin=0, vmax=0.6, interpolation="nearest")
    axs[0].set_yticks(np.arange(len(oct_edges) - 1) + 0.5)
    axs[0].set_yticklabels([f"{oct_edges[i]}-{oct_edges[i+1]}" for i in range(len(oct_edges) - 1)])
    axs[0].set_title("noisiness by octave (spectral flatness: dark = pure tones, bright = noise-like / "
                     "distorted / dense)", loc="left", fontsize=11)
    axs[0].xaxis.set_major_formatter(FuncFormatter(mmss)); plt.colorbar(im, ax=axs[0], pad=0.01)
    ax = axs[1]
    ax.semilogx(centers, band_corr, "o-", color="#30c060", label="L/R correlation (1 = mono)")
    ax.semilogx(centers, band_pan, "s-", color="#ff6a6a", label="pan (+ = right)")
    ax.set_ylim(-1.05, 1.05); ax.grid(True, which="both", color="#333", lw=0.4)
    ax2 = ax.twinx()
    smd = [b["side_minus_mid_db"] for b in rep["per_band"]]
    ax2.semilogx(centers, smd, "^-", color="#b080ff", label="side vs mid dB (right axis)")
    ax2.set_ylim(-40, 5); ax2.tick_params(colors="#b080ff")
    ax.set_xlabel("Hz"); ax.set_title("whole-song stereo profile by frequency", loc="left", fontsize=11)
    h1, l1 = ax.get_legend_handles_labels(); h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, loc="lower left", fontsize=9, framealpha=0.3)
    fig.suptitle(f"{name}: noise architecture and stereo profile", fontsize=15)
    fig.tight_layout(); fig.savefig(os.path.join(out, "noise_map.png"), dpi=100); plt.close(fig)


def region_study(x, sr, out, name, bpm, a, b, rep):
    import librosa
    seg = x[:, int(a * sr): int(b * sr)].astype(np.float64)
    m = seg.mean(0)
    key = f"{mmss(a)}-{mmss(b)}"
    r = rep.setdefault("regions", {})[key] = {}
    # modulation spectrum of band envelopes
    fs_env = 400
    bands = [(30, 90, "sub 30-90", "#ff2d2d"), (90, 400, "bass 90-400", "#ff8a1f"),
             (400, 2500, "growl 400-2.5k", "#ffd21f"), (2500, 10000, "top 2.5-10k", "#2f8bff")]
    fig, axs = plt.subplots(4, 1, figsize=(20, 19), gridspec_kw={"height_ratios": [1.4, 1.4, 1.2, 1.4]})
    divs = {"1 bar": bpm / 240, "1/2": bpm / 120, "1/4": bpm / 60, "1/4T": bpm / 40, "1/8": bpm / 30,
            "1/8T": bpm / 20, "1/16": bpm / 15, "1/16T": bpm / 10, "1/32": bpm / 7.5}
    r["mod_peaks"] = {}
    tt_env = None
    for lo, hi, lab, col in bands:
        sos = signal.butter(4, [lo, hi], btype="band", fs=sr, output="sos")
        y = signal.sosfiltfilt(sos, m)
        e = np.sqrt(signal.resample_poly(y * y, 1, sr // fs_env).clip(0))
        tt_env = a + np.arange(len(e)) / fs_env
        axs[0].plot(tt_env, 20 * np.log10(e + 1e-6), color=col, lw=0.8, label=lab)
        ee = e - e.mean()
        F = np.abs(np.fft.rfft(ee * np.hanning(len(ee)), n=len(ee) * 4)) ** 2
        fr = np.fft.rfftfreq(len(ee) * 4, 1 / fs_env)
        sel = (fr > 0.3) & (fr < 45)
        Fn = F[sel] / F[sel].max()
        axs[1].semilogx(fr[sel], 10 * np.log10(Fn + 1e-9), color=col, lw=1.2, label=lab)
        pk, pr = signal.find_peaks(Fn, prominence=0.08)
        top = pk[np.argsort(pr["prominences"])[::-1][:5]]
        def nearest(hz):
            nm, v = min(divs.items(), key=lambda kv: abs(np.log2(hz / kv[1])))
            return nm if abs(np.log2(hz / v)) < 0.06 else "off-grid"
        r["mod_peaks"][lab] = [{"hz": round(float(fr[sel][i]), 2), "div": nearest(fr[sel][i]),
                                "rel": round(float(Fn[i]), 2)} for i in sorted(top, key=lambda i: fr[sel][i])]
    axs[0].set_title(f"band envelopes (dB) {key}", loc="left", fontsize=11)
    axs[0].legend(loc="lower right", fontsize=8, ncol=4, framealpha=0.3)
    axs[0].set_xlim(a, b); axs[0].set_ylim(-70, 0)
    beat = 60 / bpm
    for nm, hz in divs.items():
        axs[1].axvline(hz, color="#666", lw=0.6, ls=":")
        axs[1].text(hz, 1, nm, rotation=90, fontsize=8, color="#aaa", va="bottom", ha="center")
    axs[1].set_ylim(-40, 3); axs[1].set_xlim(0.3, 45)
    axs[1].set_title(f"modulation spectrum: how fast each band pulses (grid = note values at {bpm} BPM)",
                     loc="left", fontsize=11)
    axs[1].legend(loc="lower left", fontsize=8, framealpha=0.3)
    # bass pitch track + centroid of growl band
    y22 = librosa.resample(m.astype(np.float32), orig_sr=sr, target_sr=22050)
    f0, vflag, vprob = librosa.pyin(y22, fmin=28, fmax=300, sr=22050, frame_length=4096, hop_length=256)
    tp = a + librosa.frames_to_time(np.arange(len(f0)), sr=22050, hop_length=256)
    S = np.abs(librosa.stft(y22, n_fft=2048, hop_length=256))
    fq = librosa.fft_frequencies(sr=22050, n_fft=2048)
    sel = (fq >= 150) & (fq <= 6000)
    cen = (S[sel] * fq[sel, None]).sum(0) / (S[sel].sum(0) + EPS)
    tc = a + librosa.frames_to_time(np.arange(len(cen)), sr=22050, hop_length=256)
    axs[2].plot(tp, f0, ".", ms=2, color="#ff2d2d", label="bass pitch (pyin)")
    axs[2].set_yscale("log"); axs[2].set_ylim(28, 300); axs[2].set_ylabel("Hz")
    notes = librosa.hz_to_note(f0[vflag & ~np.isnan(f0)]) if np.any(vflag) else []
    if len(notes):
        u, c = np.unique(notes, return_counts=True)
        r["bass_notes_top"] = [f"{u[i]} ({c[i]})" for i in np.argsort(c)[::-1][:8]]
        r["bass_voiced_pct"] = round(float(100 * np.mean(vflag)), 1)
    ax2 = axs[2].twinx()
    ax2.plot(tc, cen, color="#ffd21f", lw=0.6, alpha=0.8, label="growl-band centroid")
    ax2.set_yscale("log"); ax2.set_ylim(150, 6000); ax2.tick_params(colors="#ffd21f")
    axs[2].set_title("red dots: bass note pitch; yellow: brightness of 150 Hz-6 kHz (filter / formant movement)",
                     loc="left", fontsize=11)
    axs[2].set_xlim(a, b)
    r["growl_centroid_hz"] = {"median": round(float(np.median(cen))), "p10": round(float(np.percentile(cen, 10))),
                              "p90": round(float(np.percentile(cen, 90)))}
    # beat grid lines on panels 0 and 2
    _, beats = librosa.beat.beat_track(y=y22, sr=22050, hop_length=256, bpm=bpm, tightness=400)
    bt = a + librosa.frames_to_time(beats, sr=22050, hop_length=256)
    if len(bt):
        ph = bt[0]
        for g in np.arange(ph - beat * 64, b, beat):
            if g >= a:
                for ax in (axs[0], axs[2]):
                    ax.axvline(g, color="#444", lw=0.5)
    # drum grid: 16th steps x bars, three bands
    hop = 128
    on = {}
    for lo, hi, nm in [(35, 110, "kick"), (150, 450, "snare body"), (1500, 6000, "snare/clap crack"),
                       (8000, 16000, "hats/air")]:
        sos = signal.butter(4, [lo, min(hi, 0.45 * sr)], btype="band", fs=sr, output="sos")
        y = signal.sosfiltfilt(sos, m)
        e = np.sqrt(np.convolve(y * y, np.ones(256) / 256, mode="same"))[::hop]
        d = np.maximum(np.diff(np.log(e + 1e-5), prepend=0), 0)
        on[nm] = d
    fps = sr / hop
    step = beat / 4
    # choose bar phase: first tracked beat, then choose which of 4 beats is bar start by max kick on step 0
    start = bt[0] if len(bt) else a
    best, bscore = start, -1
    for kq in range(4):
        cand = start + kq * beat
        idx = [int((cand - a + j * 4 * beat) * fps) for j in range(int((b - cand) / (4 * beat)))]
        idx = [i for i in idx if 0 <= i < len(on["kick"])]
        sc = np.mean([on["kick"][max(0, i - 3): i + 4].max() for i in idx]) if idx else 0
        if sc > bscore:
            best, bscore = cand, sc
    # move back to earliest bar inside region
    while best - 4 * beat >= a:
        best -= 4 * beat
    nbars = int((b - best) / (4 * beat))
    grids = {}
    for nm, d in on.items():
        G = np.zeros((nbars, 16))
        for bi in range(nbars):
            for s in range(16):
                c = int((best - a + (bi * 16 + s) * step) * fps)
                w = int(step * fps * 0.35)
                if c + w < len(d):
                    G[bi, s] = d[max(0, c - w): c + w + 1].max()
        grids[nm] = G / (G.max() + EPS)
    ax = axs[3]
    combo = np.vstack([np.vstack([grids[nm], np.full((1, 16), np.nan)]) for nm in grids])
    cm = SPEK.copy(); cm.set_bad("#222")
    ax.imshow(combo, aspect="auto", cmap=cm, vmin=0, vmax=1, interpolation="nearest")
    ax.set_xticks(range(16)); ax.set_xticklabels([("1", "e", "+", "a")[i % 4] if i % 4 else str(i // 4 + 1)
                                                  for i in range(16)])
    ypos, lab = [], []
    for i, nm in enumerate(grids):
        ypos.append(i * (nbars + 1) + nbars / 2); lab.append(nm)
    ax.set_yticks(ypos); ax.set_yticklabels(lab)
    for xx in [3.5, 7.5, 11.5]:
        ax.axvline(xx, color="#888", lw=0.8)
    ax.set_title(f"drum grid: rows = bars from {mmss(best)} ({nbars} bars), columns = 16th notes; bright = hit",
                 loc="left", fontsize=11)
    r["grid_start"] = round(best, 2)
    r["drum_grid_mean"] = {nm: [round(float(v), 2) for v in G.mean(0)] for nm, G in grids.items()}
    for ax in axs[:1]:
        ax.xaxis.set_major_formatter(FuncFormatter(mmss))
    fig.suptitle(f"{name}: bass, modulation and rhythm study {key}", fontsize=15)
    fig.tight_layout()
    fig.savefig(os.path.join(out, f"region_{key.replace(':', '')}.png"), dpi=100); plt.close(fig)


def detect_bpm(x, sr, out):
    report = os.path.join(out, "report.json")
    if os.path.exists(report):
        try:
            return float(json.load(open(report))["tempo"]["bpm"])
        except (KeyError, ValueError, TypeError):
            pass
    import librosa
    y = librosa.resample(x.mean(0), orig_sr=sr, target_sr=22050)
    return float(np.atleast_1d(librosa.feature.tempo(y=y, sr=22050))[0])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file")
    p.add_argument("--out", help="output folder (default: analysis/<file name>, shared with audio.py)")
    p.add_argument("--bpm", type=float, help="tempo for the note-value grid (default: audio.py's or detected)")
    p.add_argument("--region", action="append", default=[], metavar="START-END",
                   help="rhythm and bass close-up, e.g. 0:49-1:14 (repeatable)")
    p.add_argument("--skip-maps", action="store_true", help="only render the --region studies")
    a = p.parse_args()
    if not os.path.isfile(a.file):
        sys.exit(f"No such file: {a.file}")
    for rg in a.region:
        if not re.fullmatch(r"[\d:.]+-[\d:.]+", rg):
            sys.exit(f"--region wants START-END like 0:49-1:14, got {rg!r}")
    name = os.path.splitext(os.path.basename(a.file))[0]
    out = a.out or os.path.join("analysis", re.sub(r"[^\w.-]+", "_", name))
    os.makedirs(out, exist_ok=True)
    sr = 48000
    x = decode(a.file, sr)
    bpm = a.bpm or detect_bpm(x, sr, out)
    rp = os.path.join(out, "deep.json")
    rep = json.load(open(rp)) if os.path.exists(rp) else {}
    rep["bpm_used"] = round(bpm, 1)
    if not a.skip_maps:
        stereo_noise_maps(x, sr, out, name, rep)
    for rg in a.region:
        s, e = (pt(v) for v in rg.split("-", 1))
        region_study(x, sr, out, name, bpm, s, e, rep)
    json.dump(rep, open(rp, "w"), indent=1)
    print(json.dumps({k: v for k, v in rep.items() if k not in ("per_band", "out_of_phase_share_pct")}, indent=1))
    print(f"\nImages and numbers in: {os.path.abspath(out)}")
    for f in sorted(os.listdir(out)):
        if f in ("stereo_map.png", "noise_map.png", "deep.json") or f.startswith("region_"):
            print(f"  {os.path.join(os.path.abspath(out), f)}")


if __name__ == "__main__":
    main()
