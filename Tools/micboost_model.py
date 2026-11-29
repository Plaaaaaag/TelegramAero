"""Reference model of MicBoost.java (same constants, same per-sample math) + checks on synthetic speech.

Run: python -I tools/micboost_model.py
"""
import math
import random


class MicBoost:
    # constants mirrored in MicBoost.java
    HPF_HZ = 100.0          # rumble / handling noise cut
    PRESENCE_HZ = 2500.0    # above this the shelf adds clarity
    PRESENCE_AMT = 0.6      # +~4 dB high shelf
    GATE_MIN_DB = -60.0     # never treat anything below this input level as voice
    GATE_ABOVE_FLOOR = 4.0  # voice = input envelope > 4x (12 dB) the tracked background floor
    PAUSE_GAIN_DB = -6.0    # absolute gain in pauses: the boost is NOT applied to background noise
    COMP_THR = 0.35         # compressor threshold (~ -9 dBFS) after gain
    COMP_RATIO = 4.0
    CEIL = 0.85             # soft limiter knee
    MAX = 0.97              # limiter asymptote: output never reaches full scale (~ -0.3 dBFS)

    def __init__(self, rate=48000):
        self.rate = rate
        dt = 1.0 / rate
        rc = 1.0 / (2 * math.pi * self.HPF_HZ)
        self.a_hpf = rc / (rc + dt)
        rc2 = 1.0 / (2 * math.pi * self.PRESENCE_HZ)
        self.a_lp = dt / (rc2 + dt)

        def coef(ms):
            return math.exp(-1.0 / (rate * ms / 1000.0))
        self.in_att, self.in_rel = coef(5), coef(120)
        self.g_att, self.g_rel = coef(8), coef(80)
        self.c_att, self.c_rel = coef(2), coef(120)
        self.gate_min = 10 ** (self.GATE_MIN_DB / 20)
        self.nf_down, self.nf_up = coef(50), coef(3000)  # floor follows quiet parts fast, rises slowly
        self.pause_gain = 10 ** (self.PAUSE_GAIN_DB / 20)
        self.reset()

    def reset(self):
        self.x1 = self.y1 = self.lp = 0.0
        self.env_in = 0.0
        self.floor = 10 ** (-50 / 20)
        self.gate = 0.0
        self.env_c = 0.0

    def process(self, samples, gain_db):
        k = 10 ** (gain_db / 20)
        out = []
        for s in samples:
            x = s / 32768.0
            # 1. high-pass
            y = self.a_hpf * (self.y1 + x - self.x1)
            self.x1, self.y1 = x, y
            # 2. gate on input level
            a = abs(y)
            self.env_in = (self.in_att if a > self.env_in else self.in_rel) * (self.env_in - a) + a
            self.floor = (self.nf_down if self.env_in < self.floor else self.nf_up) * (self.floor - self.env_in) + self.env_in
            target = 1.0 if self.env_in > max(self.gate_min, self.floor * self.GATE_ABOVE_FLOOR) else 0.0
            self.gate = (self.g_att if target > self.gate else self.g_rel) * (self.gate - target) + target
            # interpolate in dB: a half-closed gate must not leak a +100 dB boost into the pause
            v = y * self.pause_gain * (k / self.pause_gain) ** self.gate
            # 3. presence shelf
            self.lp += self.a_lp * (v - self.lp)
            v += self.PRESENCE_AMT * (v - self.lp)
            # 4. compressor
            a = abs(v)
            self.env_c = (self.c_att if a > self.env_c else self.c_rel) * (self.env_c - a) + a
            if self.env_c > self.COMP_THR:
                v *= (self.COMP_THR + (self.env_c - self.COMP_THR) / self.COMP_RATIO) / self.env_c
            # 5. soft limiter (never exceeds 1.0)
            a = abs(v)
            if a > self.CEIL:
                a = self.CEIL + (self.MAX - self.CEIL) * math.tanh((a - self.CEIL) / (self.MAX - self.CEIL))
                v = math.copysign(a, v)
            out.append(max(-32768, min(32767, int(round(v * 32767)))))
        return out


def speech_like(rate, seconds, level, rng):
    """voiced bursts (harmonics 150 Hz + formant-ish) with pauses"""
    out = []
    for i in range(int(rate * seconds)):
        t = i / rate
        on = (int(t * 3) % 2) == 0  # 1/6 s talk, 1/6 s pause
        v = 0.0
        if on:
            for h, amp in ((1, 1.0), (2, 0.6), (3, 0.4), (8, 0.25), (16, 0.15)):
                v += amp * math.sin(2 * math.pi * 150 * h * t)
            v *= 0.35
        out.append(v * level)
    return out


def to_pcm(sig, noise_db, rng):
    n = 10 ** (noise_db / 20)
    return [max(-32768, min(32767, int((s + rng.gauss(0, n)) * 32767))) for s in sig]


def rms(xs):
    return math.sqrt(sum(x * x for x in xs) / max(1, len(xs))) / 32767


def db(x):
    return 20 * math.log10(max(x, 1e-9))


def segments(pcm, rate):
    """speech_like toggles every 1/3 s; skip the first 60 ms of each phase while envelopes settle"""
    talk, pause = [], []
    phase = rate // 3
    for i, s in enumerate(pcm):
        is_talk = (i // phase) % 2 == 0
        # talk: skip 60 ms attack; pause: measure the settled pause (gate release + envelope decay ~200 ms)
        if i % phase < rate * (0.06 if is_talk else 0.2):
            continue
        (talk if is_talk else pause).append(s)
    return talk, pause


def main():
    rate = 48000
    rng = random.Random(1)
    for name, level, noise in (("quiet mic", 0.03, -60), ("normal mic", 0.15, -55)):
        pcm = to_pcm(speech_like(rate, 2.0, level, rng), noise, rng)
        t_in, p_in = segments(pcm, rate)
        print(f"{name}: input talk {db(rms(t_in)):6.1f} dBFS, pause {db(rms(p_in)):6.1f} dBFS")
        for gain in (0, 15, 25, 40, 100):
            mb = MicBoost(rate)
            out = mb.process(pcm, gain) if gain > 0 else pcm
            t, p = segments(out, rate)
            peak = max(abs(s) for s in out) / 32767
            hard = sum(1 for s in out if abs(s) >= 32767)
            snr = db(rms(t)) - db(rms(p))
            print(f"  +{gain:3d} dB: talk {db(rms(t)):6.1f} dBFS  pause {db(rms(p)):6.1f}  speech/pause {snr:5.1f} dB  peak {peak:.3f}  hard-clipped {hard}")
            if gain > 0:
                assert hard == 0, "limiter must keep every sample below full scale"
                assert peak <= 0.999
        # louder than input at +25 dB, and gate keeps pauses well below speech
        mb = MicBoost(rate)
        out = mb.process(pcm, 25)
        t, p = segments(out, rate)
        assert db(rms(t)) > db(rms(t_in)) + 10, "must get much louder"
        assert db(rms(t)) - db(rms(p)) > 25, "pauses must stay quiet"
    print("model checks OK")


if __name__ == "__main__":
    main()
