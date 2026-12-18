package com.navdeck;

import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.MediaPlayer;
import android.media.MediaRecorder;
import android.os.SystemClock;
import android.util.Base64;
import android.util.Log;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.RandomAccessFile;

/**
 * Push-to-talk voice plumbing (docs/protocol.md "Voice"): records the mic as 16 kHz mono
 * 16-bit PCM with AudioRecord and streams it to the bridge as base64 `audio` frames on the
 * existing NDJSON socket; plays the bridge's `play_audio` answers with MediaPlayer.
 *
 * The deck does no speech processing itself. It only decides when to stop: on silence after
 * speech, after MAX_MS, or when the bridge sends `voice_stop`.
 *
 * Android only opens the capture device while an AudioRecord is recording, and nothing stock
 * on this TomTom holds it (see apps/android/README.md "Microphone"), so there is no contention.
 */
public class Voice {
    public interface Callback {
        /** Recording started (true) or ended (false), on the recorder thread. */
        void onRecording(boolean active);
    }

    static final int RATE = 16000;
    static final int CHUNK_MS = 100;
    static final int CHUNK_BYTES = RATE * 2 * CHUNK_MS / 1000;    /* 3200 */
    /** Hard cap on one utterance (push-to-talk: tap, speak, it stops by itself). */
    static final int MAX_MS = 8000;
    /** Stop this long after the last loud chunk, once speech has been heard. */
    static final int SILENCE_MS = 900;
    /** No speech at all within this long: give up (an accidental tap). */
    static final int NO_SPEECH_MS = 4000;
    /** First chunks used to estimate the room's noise floor. */
    static final int CALIBRATE_MS = 300;
    /** RMS (16-bit units) that always counts as speech / never counts as speech. */
    static final double MIN_SPEECH_RMS = 350, MAX_FLOOR_RMS = 2500;

    /** AudioRecord source. MIC makes this ROM's HAL switch the codec to its "ASR" scenario;
     *  see apps/android/README.md "Microphone" for the gain findings. */
    static volatile int audioSource = MediaRecorder.AudioSource.MIC;

    private final Bridge bridge;
    private final File cacheDir;
    private final Callback callback;
    private volatile boolean recording;
    private volatile boolean stopRequested;
    private int nextSid = 1;
    private MediaPlayer player;
    /** Player volume for answers (0..1): the deck's volume, set by MainActivity (Volume). */
    public volatile float gain = Volume.gain(Volume.DEFAULT);

    public Voice(Bridge bridge, File cacheDir, Callback callback) {
        this.bridge = bridge;
        this.cacheDir = cacheDir;
        this.callback = callback;
    }

    public boolean isRecording() { return recording; }

    /** Start one push-to-talk utterance. Ignored while one is already running. */
    public synchronized void listen() {
        if (recording) return;
        recording = true;
        stopRequested = false;
        stopPlayback(); /* don't record our own answer */
        final String sid = Integer.toString(nextSid++);
        Thread t = new Thread(new Runnable() {
            public void run() { record(sid); }
        }, "voice-rec");
        t.start();
    }

    /** Stop the running utterance early (bridge `voice_stop`). */
    public void stop() { stopRequested = true; }

    private AudioRecord openRecorder() {
        int min = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT);
        if (min <= 0) {
            Log.w("NavDeck", "voice: 16 kHz mono not supported (getMinBufferSize=" + min + ")");
            return null;
        }
        AudioRecord rec = new AudioRecord(audioSource, RATE,
            AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, Math.max(min, CHUNK_BYTES * 4));
        if (rec.getState() != AudioRecord.STATE_INITIALIZED) {
            Log.w("NavDeck", "voice: AudioRecord failed to initialise");
            rec.release();
            return null;
        }
        return rec;
    }

    private void record(String sid) {
        AudioRecord rec = null;
        String reason = "error";
        long t0 = SystemClock.uptimeMillis();
        try {
            if (callback != null) callback.onRecording(true);
            rec = openRecorder();
            if (rec == null) return;
            rec.startRecording();
            bridge.sendLine("{\"type\":\"audio_start\",\"sid\":\"" + sid + "\",\"rate\":" + RATE
                + ",\"channels\":1,\"format\":\"s16le\",\"ts\":" + System.currentTimeMillis() + "}");
            byte[] buf = new byte[CHUNK_BYTES];
            double floor = 0;
            int calibrated = 0;
            boolean heard = false;
            long lastLoud = 0;
            int seq = 0;
            while (true) {
                int n = readFully(rec, buf);
                if (n <= 0) { reason = "error"; break; }
                long now = SystemClock.uptimeMillis() - t0;
                bridge.sendLine("{\"type\":\"audio\",\"sid\":\"" + sid + "\",\"seq\":" + seq++
                    + ",\"data\":\"" + Base64.encodeToString(buf, 0, n, Base64.NO_WRAP) + "\"}");
                double rms = rms(buf, n);
                if (calibrated * CHUNK_MS < CALIBRATE_MS) {
                    floor += rms;
                    calibrated++;
                    if (calibrated * CHUNK_MS >= CALIBRATE_MS) floor = Math.min(floor / calibrated, MAX_FLOOR_RMS);
                } else if (rms > Math.max(MIN_SPEECH_RMS, floor * 2.5)) {
                    heard = true;
                    lastLoud = now;
                }
                if (stopRequested) { reason = "stop"; break; }
                if (!bridge.isConnected()) { reason = "error"; break; }
                if (heard && now - lastLoud >= SILENCE_MS) { reason = "silence"; break; }
                if (!heard && now >= NO_SPEECH_MS) { reason = "no_speech"; break; }
                if (now >= MAX_MS) { reason = "timeout"; break; }
            }
        } catch (Exception e) {
            Log.w("NavDeck", "voice: recording failed: " + e);
        } finally {
            if (rec != null) {
                try { rec.stop(); } catch (Exception ignored) { }
                rec.release();
            }
            bridge.sendLine("{\"type\":\"audio_end\",\"sid\":\"" + sid + "\",\"reason\":\"" + reason
                + "\",\"ts\":" + System.currentTimeMillis() + "}");
            Log.i("NavDeck", "voice: utterance " + sid + " ended (" + reason + ") after "
                + (SystemClock.uptimeMillis() - t0) + " ms");
            recording = false;
            if (callback != null) callback.onRecording(false);
        }
    }

    private static int readFully(AudioRecord rec, byte[] buf) {
        int off = 0;
        while (off < buf.length) {
            int n = rec.read(buf, off, buf.length - off);
            if (n <= 0) return off > 0 ? off : n;
            off += n;
        }
        return off;
    }

    static double rms(byte[] b, int n) {
        long sum = 0;
        int count = n / 2;
        for (int i = 0; i + 1 < n; i += 2) {
            int s = (short) ((b[i] & 0xFF) | (b[i + 1] << 8));
            sum += (long) s * s;
        }
        return count == 0 ? 0 : Math.sqrt((double) sum / count);
    }

    /* ------------------------------------------------------------------ playback */

    /** Play an answer the bridge pushed (`play_audio`): written to cache, then MediaPlayer. */
    public synchronized void play(byte[] data, String format) {
        stopPlayback();
        String ext = format != null && format.matches("[a-z0-9]{1,5}") ? format : "mp3";
        File f = new File(cacheDir, "voice_reply." + ext);
        try {
            FileOutputStream out = new FileOutputStream(f);
            try { out.write(data); } finally { out.close(); }
            MediaPlayer mp = new MediaPlayer();
            mp.setAudioStreamType(AudioManager.STREAM_MUSIC);
            mp.setVolume(gain, gain);
            /* By file descriptor, not path: mediaserver (another uid) can't open a file in this
               app's private cache by name ("Prepare failed.: status=0x1", seen on the device). */
            java.io.FileInputStream in = new java.io.FileInputStream(f);
            try { mp.setDataSource(in.getFD()); } finally { in.close(); }
            mp.setOnCompletionListener(new MediaPlayer.OnCompletionListener() {
                public void onCompletion(MediaPlayer p) {
                    synchronized (Voice.this) { if (player == p) player = null; }
                    p.release();
                }
            });
            mp.prepare();
            mp.start();
            player = mp;
            Log.i("NavDeck", "voice: playing " + data.length + " bytes of " + ext);
        } catch (Exception e) {
            Log.w("NavDeck", "voice: playback failed: " + e);
        }
    }

    private synchronized void stopPlayback() {
        if (player != null) {
            try { player.stop(); } catch (Exception ignored) { }
            player.release();
            player = null;
        }
    }

    /* ------------------------------------------------------------------ debug spike */

    /**
     * Record `ms` milliseconds straight to a 16 kHz mono WAV (debug broadcast
     * com.navdeck.VOICE_RECORD_TEST, see apps/android/README.md "Microphone"). Blocking.
     */
    public String recordWav(File out, int ms) {
        if (recording) return "busy";
        recording = true;
        AudioRecord rec = null;
        try {
            rec = openRecorder();
            if (rec == null) return "AudioRecord unavailable";
            RandomAccessFile f = new RandomAccessFile(out, "rw");
            try {
                f.setLength(0);
                f.write(new byte[44]);
                rec.startRecording();
                byte[] buf = new byte[CHUNK_BYTES];
                int total = 0;
                double peak = 0, sum = 0;
                int chunks = 0;
                while (total < RATE * 2 * ms / 1000) {
                    int n = readFully(rec, buf);
                    if (n <= 0) break;
                    f.write(buf, 0, n);
                    total += n;
                    double r = rms(buf, n);
                    peak = Math.max(peak, r);
                    sum += r;
                    chunks++;
                }
                f.seek(0);
                f.write(wavHeader(total));
                return "ok bytes=" + total + " rate=" + rec.getSampleRate() + " meanRms="
                    + (chunks == 0 ? 0 : (int) (sum / chunks)) + " peakRms=" + (int) peak;
            } finally {
                f.close();
            }
        } catch (IOException e) {
            return "io error: " + e;
        } finally {
            if (rec != null) {
                try { rec.stop(); } catch (Exception ignored) { }
                rec.release();
            }
            recording = false;
        }
    }

    /** Which capture rates AudioRecord accepts here (debug/README). */
    public static String probeRates() {
        StringBuilder sb = new StringBuilder();
        int[] rates = { 8000, 11025, 16000, 22050, 32000, 44100, 48000 };
        for (int r : rates) {
            int min = AudioRecord.getMinBufferSize(r, AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT);
            sb.append(r).append(min > 0 ? ":ok(" + min + ") " : ":no ");
        }
        return sb.toString().trim();
    }

    static byte[] wavHeader(int dataLen) {
        byte[] h = new byte[44];
        putStr(h, 0, "RIFF"); putInt(h, 4, 36 + dataLen); putStr(h, 8, "WAVE");
        putStr(h, 12, "fmt "); putInt(h, 16, 16); putShort(h, 20, 1); putShort(h, 22, 1);
        putInt(h, 24, RATE); putInt(h, 28, RATE * 2); putShort(h, 32, 2); putShort(h, 34, 16);
        putStr(h, 36, "data"); putInt(h, 40, dataLen);
        return h;
    }

    private static void putStr(byte[] b, int o, String s) {
        for (int i = 0; i < 4; i++) b[o + i] = (byte) s.charAt(i);
    }

    private static void putInt(byte[] b, int o, int v) {
        for (int i = 0; i < 4; i++) b[o + i] = (byte) (v >> (8 * i));
    }

    private static void putShort(byte[] b, int o, int v) {
        b[o] = (byte) v; b[o + 1] = (byte) (v >> 8);
    }
}
