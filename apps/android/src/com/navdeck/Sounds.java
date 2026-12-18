package com.navdeck;

import android.content.Context;
import android.content.SharedPreferences;
import android.media.AudioManager;
import android.media.MediaPlayer;
import android.util.Log;

import java.io.File;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * The deck's two feedback sounds (notification chime, key-tap click), chosen by the bridge
 * (docs/protocol.md: "hello" lists them, "settings" picks them, "play_sound" previews one).
 *
 * A sound id is a path relative to /system/media/audio, e.g. "notifications/F1_New_SMS.ogg".
 * Only ids that are actually in {@link #list()} are ever played, so the bridge can't make the
 * deck open arbitrary files. The choice is kept in SharedPreferences, so it survives app and
 * bridge restarts; "" (or a file that has gone missing) means the built-in default.
 *
 * The key click is ONE long-lived MediaPlayer, prepared once and restarted (seekTo(0) + start())
 * on every tap. Measured on the GO 5000 (2026-11-30, apps/android/README.md "Sound output"):
 * TomTom's audio policy gives every AudioTrack its own direct output, whatever the stream type
 * or sample rate, and the audio HAL has a single PCM device that an output holds until it goes
 * to standby (~0.4 s after the sound ends). A new AudioTrack within that time fails to open it
 * ("audio_hw_primary: pcm out is already opened") and plays nothing. A MediaPlayer per tap and
 * ICS's SoundPool (a new AudioTrack per play, whatever maxStreams) both create one per click:
 * a burst of 4 clicks 300 ms apart opened the codec once and failed 8 times. Reusing one player
 * reuses its AudioTrack, so a quick tap writes to the output that is already open. Clicks can't
 * truly overlap on this HAL (one output plays at a time); a tap during a click restarts it,
 * which with a ~30 ms click is never heard as a cut.
 *
 * Every sound plays at the deck's own volume ({@link Volume}, 0..100 %, default 60 %, kept
 * in SharedPreferences): the player volume of the click player and of each MediaPlayer. Voice answers
 * (Voice.java) use the same {@link #gain()}.
 */
public class Sounds {
    static final String ROOT = "/system/media/audio";
    static final String[] DIRS = { "notifications", "ui", "ringtones", "alarms" };

    static final String DEFAULT_NOTIFY = "notifications/F1_New_SMS.ogg";
    static final String FALLBACK_NOTIFY = "notifications/Altair.ogg";
    static final String DEFAULT_CLICK = "ui/Effect_Tick_nav4.ogg";
    /* Defaults in order of preference: the GO 5000's first, then stock Android's (the HTC
       Desire Z has neither F1_New_SMS nor Effect_Tick_nav4). See defaultId(). */
    static final String[] NOTIFY_DEFAULTS = { DEFAULT_NOTIFY, FALLBACK_NOTIFY };
    static final String[] CLICK_DEFAULTS = { DEFAULT_CLICK, "ui/Effect_Tick.ogg" };

    static final String KEY_NOTIFY = "notify_sound";
    static final String KEY_CLICK = "click_sound";

    private final SharedPreferences prefs;
    private volatile String notifyPath;
    private volatile String clickPath;
    private volatile int volume;

    /* The click player (see above). clickReady is set once it has prepared; a tap before that,
       or after an error, falls back to a one-shot MediaPlayer and asks for a fresh player.
       Guarded by `this`. */
    private MediaPlayer clickPlayer;
    private boolean clickReady = false;
    private boolean clickPreparing = false;

    /* MediaPlayers that are playing: held until they finish, so the garbage collector can't
       finalize (and silence) one mid-sound. */
    private static final Set<MediaPlayer> playing =
        Collections.synchronizedSet(new HashSet<MediaPlayer>());

    public Sounds(Context ctx) {
        prefs = ctx.getSharedPreferences("navdeck", Context.MODE_PRIVATE);
        notifyPath = resolve(prefs.getString(KEY_NOTIFY, ""), NOTIFY_DEFAULTS);
        clickPath = resolve(prefs.getString(KEY_CLICK, ""), CLICK_DEFAULTS);
        volume = Volume.clamp(prefs.getInt(Volume.PREF_KEY, Volume.DEFAULT));
        loadClick(clickPath);
    }

    /* (Re)create the click player for path; prepares in the background. */
    private synchronized void loadClick(String path) {
        if (clickPlayer != null) clickPlayer.release();
        clickReady = false;
        clickPreparing = true;
        final MediaPlayer mp = new MediaPlayer();
        clickPlayer = mp;
        try {
            mp.setAudioStreamType(AudioManager.STREAM_MUSIC);
            mp.setDataSource(path);
            mp.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                public void onPrepared(MediaPlayer p) {
                    synchronized (Sounds.this) {
                        if (clickPlayer == p) {
                            clickReady = true;
                            clickPreparing = false;
                        }
                    }
                }
            });
            mp.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                public boolean onError(MediaPlayer p, int what, int extra) {
                    Log.w("NavDeck", "click player error " + what + "/" + extra + ", reloading");
                    synchronized (Sounds.this) {
                        if (clickPlayer == p) {  /* playClick reloads */
                            clickReady = false;
                            clickPreparing = false;
                        }
                    }
                    return true;
                }
            });
            mp.prepareAsync();
        } catch (Exception e) {
            Log.w("NavDeck", "click sound " + path + " can't be loaded: " + e);
            mp.release();
            clickPlayer = null;
            clickPreparing = false;
        }
    }

    /** Every playable sound on the device, as sorted ids ("ui/Effect_Tick.ogg"). */
    public static List<String> list() {
        List<String> out = new ArrayList<String>();
        for (String dir : DIRS) {
            String[] names = new File(ROOT, dir).list();
            if (names == null) continue;
            Arrays.sort(names);
            for (String n : names) {
                String l = n.toLowerCase();
                if (l.endsWith(".ogg") || l.endsWith(".mp3") || l.endsWith(".wav")) {
                    out.add(dir + "/" + n);
                }
            }
        }
        return out;
    }

    /** True if {@code id} names a sound in {@link #list()} (and nothing outside it). */
    static boolean valid(String id) {
        if (id == null || id.length() == 0 || id.indexOf("..") >= 0 || id.startsWith("/")) {
            return false;
        }
        int slash = id.indexOf('/');
        if (slash < 0 || id.indexOf('/', slash + 1) >= 0) return false;
        if (!Arrays.asList(DIRS).contains(id.substring(0, slash))) return false;
        return new File(ROOT, id).isFile();
    }

    static String resolve(String id, String[] defaults) {
        return ROOT + "/" + (valid(id) ? id : defaultId(defaults));
    }

    /* This device's default: the first of `defaults` it has, else the first sound in the first
       default's folder (a phone has its own notification sounds), else defaults[0]. */
    static String defaultId(String[] defaults) {
        for (String d : defaults) {
            if (valid(d)) return d;
        }
        String dir = defaults[0].substring(0, defaults[0].indexOf('/') + 1);
        for (String id : list()) {
            if (id.startsWith(dir)) return id;
        }
        return defaults[0];
    }

    public String notifyId() { return prefs.getString(KEY_NOTIFY, ""); }
    /** The deck's volume, 0..100 % (see Volume). */
    public int volume() { return volume; }
    /** Player volume for the current level (0..1). */
    public float gain() { return Volume.gain(volume); }

    /** Set the volume now (the slider while dragging: no save). */
    public void setVolume(int pct) { volume = Volume.clamp(pct); }

    /** Set and keep the volume (survives app restarts and reboots). Returns the stored level. */
    public int saveVolume(int pct) {
        volume = Volume.clamp(pct);
        prefs.edit().putInt(Volume.PREF_KEY, volume).commit();
        Log.i("NavDeck", "volume " + volume + " % (gain " + gain() + ", "
            + Math.round(Volume.db(volume) * 10) / 10.0 + " dB)");
        return volume;
    }
    public String clickId() { return prefs.getString(KEY_CLICK, ""); }

    /** Apply a "settings" message; null = field absent (unchanged), "" = back to the default. */
    public void apply(String notify, String click) {
        SharedPreferences.Editor e = prefs.edit();
        if (notify != null) {
            if (notify.length() > 0 && !valid(notify)) {
                Log.w("NavDeck", "unknown notify sound '" + notify + "', using the default");
            }
            e.putString(KEY_NOTIFY, notify);
            notifyPath = resolve(notify, NOTIFY_DEFAULTS);
        }
        if (click != null) {
            if (click.length() > 0 && !valid(click)) {
                Log.w("NavDeck", "unknown click sound '" + click + "', using the default");
            }
            e.putString(KEY_CLICK, click);
            String path = resolve(click, CLICK_DEFAULTS);
            if (!path.equals(clickPath)) loadClick(path);
            clickPath = path;
        }
        e.commit();
        Log.i("NavDeck", "sounds: notify=" + notifyPath + " click=" + clickPath);
    }

    /** Debug (CLICK_BURST --es sound): use another listed sound as the click until the app
        restarts or the bridge picks one; not stored. Returns false for an unknown id. */
    public boolean tryClick(String id) {
        if (!valid(id)) return false;
        String path = ROOT + "/" + id;
        if (!path.equals(clickPath)) loadClick(path);
        clickPath = path;
        return true;
    }

    public boolean playNotify() { return play(notifyPath, gain()); }
    /** The key click: restart the prepared click player (see the class comment), else (still
        preparing, or after an error) a one-shot MediaPlayer. Never blocks once prepared. */
    public boolean playClick() {
        float g = gain();
        if (g <= 0f) return true;  /* muted: nothing to start */
        synchronized (this) {
            if (clickPlayer != null && clickReady) {
                try {
                    clickPlayer.setVolume(g, g);
                    if (clickPlayer.isPlaying()) clickPlayer.pause();
                    clickPlayer.seekTo(0);
                    clickPlayer.start();
                    return true;
                } catch (IllegalStateException e) {
                    Log.w("NavDeck", "click player: " + e + ", reloading");
                    clickReady = false;
                }
            }
            if (!clickReady && !clickPreparing) loadClick(clickPath);  /* none, or broken */
        }
        return play(clickPath, g);
    }

    /** Preview a sound by id ("play_sound"); unknown ids are ignored. */
    public boolean playId(String id) {
        if (!valid(id)) {
            Log.w("NavDeck", "play_sound: unknown sound '" + id + "'");
            return false;
        }
        boolean ok = play(ROOT + "/" + id, gain());
        Log.i("NavDeck", "play_sound " + id + (ok ? " playing" : " failed"));
        return ok;
    }

    /** One-shot MediaPlayer per sound: the chime, previews, and the click's fallback. */
    static boolean play(String path, float gain) {
        if (gain <= 0f) return true;  /* muted */
        MediaPlayer mp = new MediaPlayer();
        try {
            mp.setAudioStreamType(AudioManager.STREAM_MUSIC);
            mp.setVolume(gain, gain);
            mp.setDataSource(path);
            mp.setOnCompletionListener(new MediaPlayer.OnCompletionListener() {
                public void onCompletion(MediaPlayer p) { done(p); }
            });
            mp.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                public boolean onError(MediaPlayer p, int what, int extra) {
                    Log.w("NavDeck", "sound playback error " + what + "/" + extra);
                    done(p);
                    return true;
                }
            });
            mp.prepare();
            playing.add(mp);
            mp.start();
            return true;
        } catch (Exception e) {
            Log.w("NavDeck", "sound " + path + " failed: " + e);
            done(mp);
            return false;
        }
    }

    private static void done(MediaPlayer p) {
        playing.remove(p);
        p.release();
    }

    /** The deck's "hello" line (docs/protocol.md), without the trailing newline. */
    public String helloJson() {
        StringBuilder b = new StringBuilder();
        b.append("{\"type\":\"hello\",\"app\":\"android\",\"caps\":{\"sounds\":[");
        List<String> all = list();
        for (int i = 0; i < all.size(); i++) {
            if (i > 0) b.append(',');
            b.append('"').append(escape(all.get(i))).append('"');
        }
        b.append("],\"sound_defaults\":{\"notify_sound\":\"").append(defaultId(NOTIFY_DEFAULTS))
            .append("\",\"click_sound\":\"").append(defaultId(CLICK_DEFAULTS)).append("\"}}")
            .append(",\"settings\":{\"notify_sound\":\"").append(escape(notifyId()))
            .append("\",\"click_sound\":\"").append(escape(clickId()))
            .append("\",\"volume\":").append(volume).append("}}");
        return b.toString();
    }

    static String escape(String s) {
        return s.replace("\\", "\\\\").replace("\"", "\\\"");
    }
}
