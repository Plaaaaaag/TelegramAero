package org.webrtc.voiceengine;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;

// Aero mic boost: loud AND intelligible voice instead of a plain multiply + hard clip.
// Chain per sample (PCM16 mono, native order): high-pass 100 Hz -> adaptive noise gate (the boost is applied only while
// someone speaks; pauses get -6 dB, interpolated in dB so a half-closed gate cannot leak +100 dB into the pause) -> gain ->
// presence shelf (+~4 dB above 2.5 kHz for clarity) -> compressor 4:1 above ~-9 dBFS -> soft limiter that never reaches
// full scale. Constants and math mirror tools/micboost_model.py, whose checks (no clipped samples at +15..+100 dB,
// pauses stay at the noise floor, speech +10..+26 dB louder) passed on synthetic speech.
public final class MicBoost {
    private static final double HPF_HZ = 100.0;
    private static final double PRESENCE_HZ = 2500.0;
    private static final double PRESENCE_AMT = 0.6;
    private static final double GATE_MIN = Math.pow(10, -60.0 / 20);
    private static final double GATE_ABOVE_FLOOR = 2.0;
    // live 2026-11-29: -6 dB pauses + 12 dB threshold + no hold swallowed word onsets/tails -> gentle expander:
    // pauses only -3 dB, threshold 6 dB above the floor, 250 ms hold, 2 ms attack
    private static final double PAUSE_GAIN = Math.pow(10, -3.0 / 20);
    private static final double HOLD_SEC = 0.25;
    private static final double COMP_THR = 0.35;
    private static final double COMP_RATIO = 4.0;
    private static final double CEIL = 0.85;
    private static final double MAX = 0.97;

    private int rate;
    private double aHpf, aLp, inAtt, inRel, gAtt, gRel, cAtt, cRel, nfDown, nfUp;
    private double x1, y1, lp, envIn, floor, gate, envC;
    private int holdLeft, holdSamples;
    private boolean active;

    private static double coef(int rate, double ms) {
        return Math.exp(-1.0 / (rate * ms / 1000.0));
    }

    private void setup(int sampleRate) {
        rate = sampleRate;
        double dt = 1.0 / rate;
        double rc = 1.0 / (2 * Math.PI * HPF_HZ);
        aHpf = rc / (rc + dt);
        double rc2 = 1.0 / (2 * Math.PI * PRESENCE_HZ);
        aLp = dt / (rc2 + dt);
        inAtt = coef(rate, 5);
        inRel = coef(rate, 120);
        gAtt = coef(rate, 2);
        holdSamples = (int) (rate * HOLD_SEC);
        gRel = coef(rate, 80);
        cAtt = coef(rate, 2);
        cRel = coef(rate, 120);
        nfDown = coef(rate, 50);
        nfUp = coef(rate, 3000);
        reset();
    }

    private void reset() {
        x1 = y1 = lp = 0;
        envIn = 0;
        floor = Math.pow(10, -50.0 / 20);
        gate = 0;
        envC = 0;
        holdLeft = 0;
    }

    public synchronized void process(ByteBuffer buffer, int bytes, int sampleRate, float gainDb, int mode) {
        if (gainDb <= 0f || mode == WebRtcAudioRecord.MIC_MODE_OFF) {
            active = false;
            return;
        }
        // AudioRecord writes PCM in native order whatever the buffer's order is (MediaCodec input buffers are big-endian views)
        if (buffer.order() != ByteOrder.nativeOrder()) {
            buffer = buffer.duplicate().order(ByteOrder.nativeOrder());
        }
        if (sampleRate <= 0) {
            sampleRate = 48000;
        }
        if (sampleRate != rate) {
            setup(sampleRate);
        } else if (!active) {
            reset(); // boost was off: start from clean envelopes
        }
        active = true;
        double k = Math.pow(10.0, gainDb / 20.0);
        if (mode == WebRtcAudioRecord.MIC_MODE_SIMPLE) {
            // plain gain + the same soft limiter: louder, nothing is cut, no hard clipping
            for (int i = 0; i + 1 < bytes; i += 2) {
                double v = buffer.getShort(i) / 32768.0 * k;
                double a = Math.abs(v);
                if (a > CEIL) {
                    a = CEIL + (MAX - CEIL) * Math.tanh((a - CEIL) / (MAX - CEIL));
                    v = v < 0 ? -a : a;
                }
                int s = (int) Math.round(v * 32767.0);
                buffer.putShort(i, (short) Math.max(-32768, Math.min(32767, s)));
            }
            return;
        }
        double lnRatio = Math.log(k / PAUSE_GAIN);
        for (int i = 0; i + 1 < bytes; i += 2) {
            double x = buffer.getShort(i) / 32768.0;
            // 1. high-pass
            double y = aHpf * (y1 + x - x1);
            x1 = x;
            y1 = y;
            // 2. adaptive gate on the input level
            double a = Math.abs(y);
            envIn = (a > envIn ? inAtt : inRel) * (envIn - a) + a;
            floor = (envIn < floor ? nfDown : nfUp) * (floor - envIn) + envIn;
            if (envIn > Math.max(GATE_MIN, floor * GATE_ABOVE_FLOOR)) {
                holdLeft = holdSamples;
            } else if (holdLeft > 0) {
                holdLeft--;
            }
            double target = holdLeft > 0 ? 1.0 : 0.0;
            gate = (target > gate ? gAtt : gRel) * (gate - target) + target;
            double v = y * PAUSE_GAIN * Math.exp(lnRatio * gate);
            // 3. presence shelf
            lp += aLp * (v - lp);
            v += PRESENCE_AMT * (v - lp);
            // 4. compressor
            a = Math.abs(v);
            envC = (a > envC ? cAtt : cRel) * (envC - a) + a;
            if (envC > COMP_THR) {
                v *= (COMP_THR + (envC - COMP_THR) / COMP_RATIO) / envC;
            }
            // 5. soft limiter (asymptote MAX < 1)
            a = Math.abs(v);
            if (a > CEIL) {
                a = CEIL + (MAX - CEIL) * Math.tanh((a - CEIL) / (MAX - CEIL));
                v = v < 0 ? -a : a;
            }
            int s = (int) Math.round(v * 32767.0);
            buffer.putShort(i, (short) Math.max(-32768, Math.min(32767, s)));
        }
    }
}
