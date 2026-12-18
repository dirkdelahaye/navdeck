package com.navdeck;

import android.app.Activity;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PorterDuff;
import android.graphics.PorterDuffColorFilter;
import android.graphics.RadialGradient;
import android.graphics.RectF;
import android.graphics.Shader;
import android.graphics.Typeface;
import android.media.AudioManager;
import android.os.BatteryManager;
import android.media.MediaPlayer;
import android.os.Bundle;
import android.os.SystemClock;
import android.speech.tts.TextToSpeech;
import android.util.Log;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowManager;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.Reader;
import java.io.Writer;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

public class MainActivity extends Activity {
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().setFlags(
            WindowManager.LayoutParams.FLAG_FULLSCREEN,
            WindowManager.LayoutParams.FLAG_FULLSCREEN);
        DeviceInfo device = Compat.deviceInfo(this);
        Log.i("NavDeck", "device " + device);
        Compat.phoneWindowFlags(getWindow(), device);
        View root = new DeckView(this);
        Compat.hideSystemUi(root);
        setContentView(root);
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            Compat.hideSystemUi(getWindow().getDecorView());
        }
    }

    @Override
    public void onBackPressed() {
        /* This is a single-purpose kiosk screen with nothing to navigate back out of --
           deliberately a no-op (not calling super) so a stray back-key event (e.g. from
           bridge/bridge.py's ForegroundGuard, which presses back on TomTom's own
           "Aangesloten op je computer" overlay on our behalf) can never exit this activity
           even if it's ever delivered here instead of to that overlay. */
    }

    /**
     * Draws whatever layout the bridge last deployed (docs/layouts.md): a grid of tiles,
     * buttons and pickers, kept in files/layout.json across reboots. Until the first deploy it
     * shows {@link DeckLayout#builtin()}, the office screen (3 rows x 5 cols).
     * See apps/android/README.md for how this is built and for the visual design notes.
     *
     * Geometry is designed in 72 px keys with 18 px gaps and an 8 px margin (the office grid
     * fills the GO 5000's 480x272 exactly at scale 1) and scaled as a whole to fit the screen.
     *
     * A picker (the office's "Modus") is local-only: tapping it temporarily replaces its row with
     * its options (highlighted by live bridge state) instead of sending anything itself --
     * picking an option there is what actually talks to the bridge.
     *
     * The strip right of the grid holds the status light, one lamp:
     * red = no bridge connected, amber = bridge connected but Home Assistant not reachable
     * (or the link has gone quiet), green = bridge connected and HA ok. Tap it for details.
     */
    static class DeckView extends View implements Bridge.Listener {
        /* Design units, see above; scaled by `scale` to the real screen. */
        static final int KEY = 72;
        static final int GAP = 18;
        static final int MARGIN = 8;
        static final int LIGHT_STRIP = 40;   /* units right of the grid: light, speaker, sun */
        static final int MIN_KEY_PX = 56;    /* smallest key we call tappable (caps) */
        static final String APP_VERSION = "2";
        static final String LAYOUT_FILE = "layout.json";

        /* ---- palette (the office layout's colours where it has a value, see README) ---- */
        static final int KEY_COLOR = 0xFF1E1F22;
        static final int EMPTY_KEY_COLOR = 0xFF111214;
        static final int LABEL_COLOR = 0xFFA9ADB4;       /* stat tile labels */
        static final int BUTTON_LABEL_COLOR = 0xFFD6D9DE;
        static final int STALE_COLOR = 0xFF5C6370;       /* values while the light isn't green */
        static final int ICON_COLOR = 0xFFC8CCD2;
        static final int ACTIVE_COLOR = 0xFF1F5FAE;      /* fallback active fill */

        /* Traffic light */
        static final int LIGHT_RED = 0, LIGHT_AMBER = 1, LIGHT_GREEN = 2;
        static final int[] LAMP_COLORS = { 0xFFFF4D4D, 0xFFFFB020, 0xFF3DDC84 };
        /* The bridge sends a heartbeat (status line) every heartbeat_interval (5 s), so silence
           for 2x that means the link is up on paper but nothing is flowing. Bridge.java drops
           the link outright after Bridge.LINK_TIMEOUT_MS (15 s) -> red. */
        static final long LINK_QUIET_MS = 10000;

        /* Weather tiles: the condition icon's size and centre (design px; a plain tile's
           icon is 22 at y + 17). deckrender.py has the same numbers. */
        static final int WX_ICON = 26, WX_ICON_Y = 19;

        static final int KIND_STAT = 0, KIND_BUTTON = 1, KIND_STEP_UP = 2, KIND_STEP_DOWN = 3,
            KIND_PICKER = 4;

        static class Tile {
            String id;
            int row, col;
            String label;
            int kind;
            String icon;         /* assets/icons/<icon>.png, white-on-transparent, tinted at draw */
            int color;           /* key fill */
            int iconColor;
            int activeColor;     /* key fill while active */
            int activeIconColor; /* icon tint while active */
            boolean isLocal;     /* handled entirely in-app, never sent to the bridge (pickers) */
            final List<Tile> options = new ArrayList<Tile>();  /* pickers: their option keys */
            boolean active;      /* set by the bridge's "state" messages */
            boolean isDimmer;    /* a light dimmer: a tap opens its fly-out fader (Dimmer.java) */
            boolean flyoutOnHold; /* dimmers: the hold opens the fader, the tap toggles */
            boolean hold;        /* has a hold action (Gesture.java) */
            boolean confirm, holdConfirm; /* ask before the tap / the hold */
            int fillColor;       /* dimmers: the bar's fill */
            boolean fillSet;     /* dimmers: the layout chose it (else: the light's colour) */
            int[] colors;        /* dimmers: the colour presets (a colour light's swatches) */
            int closeAfterS = Dimmer.CLOSE_AFTER_S;
            Dimmer.Model dim;    /* dimmers: HA's level (bridge "level" lines) + the finger's */
            boolean isThermostat; /* a climate entity: a tap opens the thermostat fly-out */
            Thermostat.Model clim; /* thermostats: HA's state (bridge "climate" lines) */
            String valueText;    /* set by the bridge's "tile" messages (stat tiles only) */
            boolean isWeather;   /* a weather tile (layout "weather": true) */
            String wxIcon = "";  /* "weather" lines: the condition's icon ("" = t.icon) */
            String wxSub = "";   /* ... and today's high/low ("" = the label) */
            long valueAt;        /* uptimeMillis of the last tile update */

            boolean isButton() { return kind != KIND_STAT; }
        }

        /* The layout on screen and the tiles built from it. Ids are bare ("light_boven", not
           "button.light_boven") -- what the bridge's layouts use. Do not add a prefix:
           apps/android/README.md records that as a real bug once hit. */
        DeckLayout layout;
        volatile String layoutId = "", layoutRev = "";   /* read by the bridge thread (hello) */
        int rows = 3, cols = 5;
        final List<Tile> gridTiles = new ArrayList<Tile>();
        Tile openPicker = null;            /* the picker whose options replace its row, or null */
        Tile openDimmer = null;            /* the dimmer whose fader is openFader, or null */
        Tile openThermo = null;            /* the thermostat whose pop-over is open, or null */
        float[][] thermoBoxes = null;      /* its panels l,t,r,b (screen px) ... */
        int[] thermoKinds = null;          /* ... and what each is (Thermostat.SETPOINT..) */
        int thermoPressPanel = -1;         /* a finger on that panel ... */
        int thermoPressRow = 0;            /* ... on this row (the setpoint: +1 / -1) */
        final Runnable closeThermoIdle = new Runnable() {
            public void run() { closeThermostat("idle"); }
        };
        boolean dimmerPowerPressed = false; /* a finger on the open dimmer's on/off icon */
        final Gesture gesture = new Gesture(); /* pressedTile's tap / hold (Gesture.java) */
        Tile confirmTile = null;           /* the key whose confirm overlay is open, or null */
        boolean confirmHold;               /* the overlay confirms its hold (else its tap) */
        long confirmAt;                    /* uptimeMillis the overlay opened */
        int confirmPressed = CONFIRM_NONE; /* the overlay key under the finger */
        int[] confirmCells;                /* Gesture.confirmCells: {row, icon, cancel, ok} */
        static final int CONFIRM_NONE = 0, CONFIRM_OK = 1, CONFIRM_CANCEL = 2, CONFIRM_OUT = 3;
        static final int CONFIRM_OK_COLOR = 0xFF1B4A2A;   /* the confirm key's fill */
        static final int CONFIRM_OK_ICON = 0xFF7FE08A;    /* its tick */
        static final int HOLD_TRACK = 0x30FFFFFF;          /* the hold bar's empty part */
        static final long HOLD_FRAME_MS = 30;              /* hold bar animation step */
        Set<String> iconNames;             /* icons this APK ships (assets/icons/*.png) */
        BuildInfo build;                   /* git commit + build time (assets/build.txt) */

        /* Key-tap tick and notification chime: chosen by the bridge, see Sounds.java. */

        /* Push notifications (protocol.md's "notify" type): a transient top banner, not part of
           the tile grid. Chosen over a permanent strip since the 3-row grid already nearly fills
           this device's 480x272 screen. */
        static final int BANNER_HEIGHT = 30;
        static final long BANNER_MS = 6000;
        static final int MAX_RECENT_NOTIFICATIONS = 3;
        /* DISABLED -- both public Android TTS synthesis paths were tried against this device's
           TTS engine (com.tomtom.audio.tts.vocalizer, which has a real installed Dutch voice,
           "Xander", and binds/connects fine) and both fail:
             - tts.speak() (streaming): FATAL EXCEPTION in
               AudioPlaybackHandler.createStreamingAudioTrack, root-caused to a bug in this ROM's
               generic android.speech.tts streaming audio-effect setup (Tagc) -- not fixable from
               app code.
             - tts.synthesizeToFile() (non-streaming, writes a WAV): confirmed via on-device
               logging that it returns TextToSpeech.ERROR (-1) immediately, with and without an
               utteranceId param -- this engine simply doesn't implement it, it's not a params
               issue.
           The engine only works through TomTom's own private SpeechQueryService interface
           (what NavKit uses for voice guidance), which is out of reach for a third-party app.
           The banner/ticker (confirmed working via logs) ships with the click-sound cue only.
           Real speech, if wanted later, needs pre-rendered audio clips (fixed phrases only --
           "Iemand is thuis" is trivial; the AC announcement's dynamic temperature number would
           need several pre-rendered variants or digit-splicing) rather than live synthesis.
           See android/README.md's notifications section before revisiting. */
        static final boolean SPEAK_NOTIFICATIONS = false;

        final Paint facePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final Paint rimPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final Paint iconPaint = new Paint(Paint.ANTI_ALIAS_FLAG | Paint.FILTER_BITMAP_FLAG);
        final Paint glyphPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final Paint labelPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final Paint valuePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final Paint dotPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final Paint pctPaint = new Paint(Paint.ANTI_ALIAS_FLAG);    /* a dimmer key's "42%" */
        final Paint bannerPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final Paint bannerTextPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final Paint lampPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final Paint housingRimPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final RectF rect = new RectF();
        final Path path = new Path();

        final Map<String, Tile> byId = new HashMap<String, Tile>();
        final Map<String, Bitmap> icons = new HashMap<String, Bitmap>();
        final Bridge bridge = new Bridge(this);
        Tile pressedTile = null;
        /* A display-only tile under the finger: it looks pressed (like a key) and ticks, but
           makes no click and sends nothing -- so a sensor tile doesn't look dead. */
        Tile pressedStat = null;

        /* Bridge link health, see the traffic light above. */
        String haStatus = null;          /* last "status"/"ha" value; null until one arrives */
        int light = LIGHT_RED;
        boolean lightPressed = false;
        final Runnable lightTick = new Runnable() {
            public void run() {
                updateLight();
                applyBacklight();
                maybeReportPower();
                postDelayed(this, 1000);
            }
        };

        /* Dutch TTS -- every notification text in this house is Dutch (see actions.toml /
           script.office_announce). */
        TextToSpeech tts;
        boolean ttsReady = false;
        final String ttsOutputPath;
        final List<String> recentNotifications = new ArrayList<String>();
        int notificationIndex = -1;
        boolean bannerVisible = false;
        boolean bannerPressed = false;
        String bannerStatusText = null;  /* set while the banner shows link status, not a notify */
        final Runnable hideBanner = new Runnable() {
            public void run() { bannerVisible = false; bannerStatusText = null; invalidate(); }
        };

        final Sounds sounds;
        final Haptics haptics;
        /* The deck's own UI language (Strings), from the bridge's "settings" message and kept
           across restarts; null = none received yet (then the layout's lang, else Dutch). */
        static final String PREF_LANGUAGE = "language";
        final android.content.SharedPreferences prefs;
        volatile String uiLang;
        /* Push-to-talk voice (docs/protocol.md "Voice", README "Voice"). The voice banner sits
           in the same top strip as notifications and wins over them while it shows; a tapped
           traffic-light status still wins over it. */
        Voice voice;
        String voiceText = null;
        int voiceAccent = 0xFFFF5C5C;
        boolean voicePressed = false;
        static final long VOICE_BANNER_MS = 10000;
        final Runnable hideVoice = new Runnable() {
            public void run() { voiceText = null; invalidate(); }
        };
        BroadcastReceiver debugReceiver;

        /* Camera overlay (openCamera): the model, guarded by camLock; its id for the stream
           thread; the stream itself; whether the touch going on started on the overlay. */
        final Object camLock = new Object();
        CameraOverlay camera = null;
        volatile String camOpenId = null;
        boolean camTouch = false;
        final CameraStream camStream = new CameraStream(new CameraStream.Host() {
            public String openId() { return camOpenId(); }
            public void onFrame(CameraStream.Feed f) { camFrame(f); }
            public void onStreamEnd(String id, String why) { camStreamEnd(id, why); }
        });
        final Paint camPaint = new Paint();
        final Paint camBadgePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        final android.graphics.Rect camDst = new android.graphics.Rect();

        /* The speaker (volume) and sun (screen brightness) under the traffic light. A tap flies
           out a Fader (Fader.java) over the grid's last column; dragging changes the level live,
           releasing keeps it (volume: a click at the new level; both: reported to the bridge).
           A touch outside the fly-out closes it and presses nothing; it also closes by itself
           Fader.CLOSE_MS after the last touch. The dimmer key reuses the same fly-out: give
           its Fader its own kind and handle that kind in faderChanged/faderReleased. */
        Fader openFader = null;
        Fader openCt = null;                /* an open dimmer's kelvin fader, or null */
        float[] swatchBox = null;           /* an open dimmer's preset column l,t,r,b, or null */
        int swatchPressed = -1;             /* a finger on that preset */
        float faderBefore = 0f;             /* restored if the drag is cancelled */
        boolean faderClosingTouch = false;  /* the rest of the touch that closed the fly-out */
        int stripIconPressed = -1;          /* 0 = speaker, 1 = sun */
        String volumeSent = null;           /* last "volume" report sent on this link */
        static final String[] STRIP_KINDS = { "volume", "brightness" };
        static final String[] STRIP_ICONS = { "volume_up", "light_mode" };
        static final int VOLUME_ACCENT = 0xFF6CB6FF;
        static final int BRIGHT_ACCENT = 0xFFFFC94D;
        static final int FADER_SCRIM = 0xB0000000;   /* over the deck while a fly-out is open */
        static final int FADER_TRACK = 0xFF2A2C31;
        /* strip icons, design units (x scale): stacked in the bottom-right corner, the sun's level
           text on the last row's bottom edge and the speaker STRIP_ICON_STEP above it.
           STRIP_ICON_BOTTOM is a centre's distance from that edge (label baseline: centre + 17). */
        static final float STRIP_ICON = 22, STRIP_ICON_STEP = 46, STRIP_ICON_BOTTOM = 19;
        final Runnable closeFader = new Runnable() {
            public void run() {
                if (openFader != null && !openFader.dragging
                        && (openCt == null || !openCt.dragging)) {
                    if (openDimmer != null) {
                        closeDimmer("idle");
                    } else {
                        openFader = null;
                        invalidate();
                    }
                }
            }
        };

        /* Backlight (docs/protocol.md "Backlight and power"): the deck owns its screen
           brightness through its window's brightness override, so it needs no root and no
           bridge: idle dimming works on its own, and if the app goes away the override goes
           with it (the system brightness comes back). The bridge sends settings, the night
           flag and key commands. */
        final Backlight backlight = new Backlight(SystemClock.uptimeMillis());
        int appliedLevel = -1;            /* what the window override says now; -1 = none yet */
        String screenSent = null;         /* last "screen" report sent on this link */
        /* Power: the sticky battery broadcast, or a debug simulation while one is set. */
        Power realPower, simPower, sentPower;
        long powerSentAt = 0;
        boolean shownOnBattery = false, shownLow = false;
        BroadcastReceiver batteryReceiver;
        static final long POWER_REPORT_MS = 60000;

        DeckView(Context context) {
            super(context);
            sounds = new Sounds(context);
            prefs = context.getSharedPreferences("navdeck", Context.MODE_PRIVATE);
            haptics = new Haptics(context, prefs);
            uiLang = Strings.normalize(prefs.getString(PREF_LANGUAGE, null));
            loadBacklightPrefs();
            Typeface face;
            try {
                face = Typeface.createFromAsset(context.getAssets(), "fonts/Roboto-Medium.ttf");
            } catch (Exception e) {
                Log.w("NavDeck", "Roboto-Medium asset missing, using default bold: " + e);
                face = Typeface.DEFAULT_BOLD;
            }
            labelPaint.setTypeface(face);
            labelPaint.setTextSize(11);
            labelPaint.setTextAlign(Paint.Align.CENTER);
            valuePaint.setTypeface(face);
            valuePaint.setTextAlign(Paint.Align.CENTER);
            glyphPaint.setStyle(Paint.Style.STROKE);
            glyphPaint.setStrokeWidth(4.5f);
            glyphPaint.setStrokeCap(Paint.Cap.ROUND);
            glyphPaint.setStrokeJoin(Paint.Join.ROUND);
            rimPaint.setStyle(Paint.Style.STROKE);
            rimPaint.setStrokeWidth(1.2f);
            pctPaint.setTypeface(face);
            pctPaint.setTextSize(10);
            pctPaint.setTextAlign(Paint.Align.LEFT);
            bannerPaint.setColor(0xF2202226);
            bannerTextPaint.setTypeface(face);
            bannerTextPaint.setColor(Color.WHITE);
            bannerTextPaint.setTextSize(13);
            bannerTextPaint.setTextAlign(Paint.Align.LEFT);
            housingRimPaint.setStyle(Paint.Style.STROKE);
            housingRimPaint.setStrokeWidth(1f);
            housingRimPaint.setColor(0xFF2E3036);

            iconNames = listIcons(context);
            build = readBuild(context);
            Log.i("NavDeck", "build " + build);
            applyLayout(loadSavedLayout());
            ttsOutputPath = context.getCacheDir().getAbsolutePath() + "/notify.wav";
            /* Kept wired up (engine explicitly named -- the only one installed, with the Dutch
               "Xander" voice) even though SPEAK_NOTIFICATIONS is false, so turning real speech
               back on is a one-line flip IF a future engine/ROM update ever fixes one of the two
               failure modes documented above. */
            tts = Compat.textToSpeech(context, new TextToSpeech.OnInitListener() {
                public void onInit(int status) {
                    if (status == TextToSpeech.SUCCESS) {
                        tts.setLanguage(new Locale("nl"));
                        tts.setOnUtteranceCompletedListener(
                            new TextToSpeech.OnUtteranceCompletedListener() {
                                public void onUtteranceCompleted(String utteranceId) {
                                    post(new Runnable() {
                                        public void run() { playTtsOutput(); }
                                    });
                                }
                            });
                        ttsReady = true;
                    } else {
                        Log.w("NavDeck", "TextToSpeech init failed: " + status);
                    }
                }
            }, "com.tomtom.audio.tts.vocalizer");
        }

        /* ------------------------------------------------------------------ layouts */

        /* assets/build.txt, stamped by build.sh; "unknown" if missing (an older build script). */
        static BuildInfo readBuild(Context context) {
            java.io.InputStream in = null;
            try {
                in = context.getAssets().open("build.txt");
                java.io.ByteArrayOutputStream buf = new java.io.ByteArrayOutputStream();
                byte[] b = new byte[256];
                for (int n; (n = in.read(b)) > 0; ) buf.write(b, 0, n);
                return BuildInfo.parse(new String(buf.toByteArray(), "UTF-8"));
            } catch (Exception e) {
                Log.w("NavDeck", "no build stamp: " + e);
                return BuildInfo.parse(null);
            } finally {
                if (in != null) try { in.close(); } catch (java.io.IOException ignored) { }
            }
        }

        static Set<String> listIcons(Context context) {
            Set<String> names = new HashSet<String>();
            try {
                String[] files = context.getAssets().list("icons");
                if (files != null) {
                    for (String f : files) {
                        if (f.endsWith(".png")) names.add(f.substring(0, f.length() - 4));
                    }
                }
            } catch (Exception e) {
                Log.w("NavDeck", "can't list icon assets: " + e);
            }
            return names;
        }

        /* files/layout.json (the last deployed layout), else the built-in office screen. */
        DeckLayout loadSavedLayout() {
            File f = new File(getContext().getFilesDir(), LAYOUT_FILE);
            if (f.exists()) {
                Reader r = null;
                try {
                    r = new InputStreamReader(new FileInputStream(f), "UTF-8");
                    StringBuilder b = new StringBuilder();
                    char[] buf = new char[4096];
                    int n;
                    while ((n = r.read(buf)) > 0) b.append(buf, 0, n);
                    DeckLayout l = DeckLayout.parse(b.toString(), null);
                    Log.i("NavDeck", "loaded saved layout " + l.id + " rev " + l.rev);
                    return l;
                } catch (Exception e) {
                    Log.w("NavDeck", "saved layout unusable, using the built-in one: " + e);
                } finally {
                    if (r != null) try { r.close(); } catch (Exception ignored) { }
                }
            }
            return DeckLayout.builtin();
        }

        /* Atomic: write a temp file, then rename over the old one, so a power cut mid-write
           never leaves half a layout behind. */
        void saveLayout(DeckLayout l) throws Exception {
            File dir = getContext().getFilesDir();
            File tmp = new File(dir, LAYOUT_FILE + ".tmp");
            Writer w = new OutputStreamWriter(new FileOutputStream(tmp), "UTF-8");
            try {
                w.write(l.json);
            } finally {
                w.close();
            }
            if (!tmp.renameTo(new File(dir, LAYOUT_FILE))) {
                throw new java.io.IOException("rename failed");
            }
        }

        static int or(Integer v, int dflt) { return v != null ? v : dflt; }

        /* UI thread only. Builds the tiles; keeps live values for ids that survive, so a
           redeploy doesn't flash "--" until the bridge's resync lands. */
        void applyLayout(DeckLayout l) {
            Map<String, Tile> old = new HashMap<String, Tile>(byId);
            layout = l;
            layoutId = l.id;
            layoutRev = l.rev;
            rows = l.rows;
            cols = l.cols;
            gridTiles.clear();
            byId.clear();
            openPicker = null;
            if (openDimmer != null) {  /* its tile is gone: close the fly-out with it */
                openFader = null;
                openCt = null;
                swatchBox = null;
                openDimmer = null;
            }
            if (openThermo != null) {
                openThermo = null;
                thermoBoxes = null;
                thermoPressPanel = -1;
                removeCallbacks(closeThermoIdle);
            }
            pressedTile = null;
            pressedStat = null;
            gesture.cancel();
            removeCallbacks(holdTick);
            closeConfirm("new layout");
            int keyColor = or(l.keyColor, KEY_COLOR);
            int iconColor = or(l.iconColor, ICON_COLOR);
            Map<String, Tile> built = new HashMap<String, Tile>();
            for (DeckLayout.Item it : l.items) {
                Tile t = new Tile();
                t.id = it.id;
                t.row = it.row;
                t.col = it.col;
                t.label = it.label;
                t.icon = it.icon;
                if (it.kind == DeckLayout.KIND_TILE) t.kind = KIND_STAT;
                else if (it.kind == DeckLayout.KIND_PICKER) t.kind = KIND_PICKER;
                else if ("step_up".equals(it.style)) t.kind = KIND_STEP_UP;
                else if ("step_down".equals(it.style)) t.kind = KIND_STEP_DOWN;
                else t.kind = KIND_BUTTON;
                t.isLocal = t.kind == KIND_PICKER;
                t.isDimmer = it.dimmer;
                t.isWeather = it.weather;
                t.flyoutOnHold = it.flyoutOnHold;
                t.hold = it.hold;
                t.confirm = it.confirm;
                t.holdConfirm = it.holdConfirm;
                t.fillColor = or(it.fillColor, Dimmer.FILL);
                t.fillSet = it.fillColor != null;
                t.colors = it.colors != null ? it.colors : Dimmer.DEFAULT_COLORS;
                t.closeAfterS = it.closeAfter;
                t.isThermostat = it.thermostat;
                t.color = or(it.color, keyColor);
                t.iconColor = or(it.iconColor, iconColor);
                t.activeColor = or(it.activeColor, ACTIVE_COLOR);
                t.activeIconColor = or(it.activeIconColor, Color.WHITE);
                Tile prev = old.get(t.id);
                if (prev != null) {
                    t.active = prev.active;
                    t.valueText = prev.valueText;
                    t.valueAt = prev.valueAt;
                    t.wxIcon = prev.wxIcon;
                    t.wxSub = prev.wxSub;
                    t.dim = prev.dim;
                    t.clim = prev.clim;
                }
                if (t.isDimmer && t.dim == null) t.dim = new Dimmer.Model();
                if (t.isThermostat && t.clim == null) t.clim = new Thermostat.Model();
                built.put(t.id, t);
                if (!t.isLocal) byId.put(t.id, t);
                if (it.onGrid()) gridTiles.add(t);
                loadIcon(t.icon);
            }
            for (DeckLayout.Item it : l.items) {
                if (it.kind != DeckLayout.KIND_PICKER) continue;
                Tile p = built.get(it.id);
                int c = 0;
                for (String o : it.options) {
                    Tile opt = built.get(o);
                    opt.row = p.row;   /* options take over the picker's row, from the left */
                    opt.col = c++;
                    p.options.add(opt);
                }
            }
            requestLayout();
            invalidate();
        }

        /* Bridge.Listener, bridge thread: validate, persist, then swap on the UI thread. */
        @Override
        public String onLayout(String line) {
            String id = "", rev = "";
            try {
                Map<String, Object> msg = Json.parseObject(line);
                if (msg.get("id") instanceof String) id = (String) msg.get("id");
                if (msg.get("rev") instanceof String) rev = (String) msg.get("rev");
                final DeckLayout l = DeckLayout.parse(line, iconNames.isEmpty() ? null : iconNames);
                saveLayout(l);
                layoutId = l.id;     /* a reconnect's hello reports it even before the UI swap */
                layoutRev = l.rev;
                post(new Runnable() {
                    public void run() { applyLayout(l); }
                });
                Log.i("NavDeck", "layout " + l.id + " rev " + l.rev + " applied");
                return "{\"type\":\"layout_ack\",\"id\":" + Json.quote(id) + ",\"rev\":"
                    + Json.quote(rev) + ",\"ok\":true}";
            } catch (Exception e) {
                Log.w("NavDeck", "layout refused: " + e);
                String why = e.getMessage() != null ? e.getMessage() : e.toString();
                return "{\"type\":\"layout_ack\",\"id\":" + Json.quote(id) + ",\"rev\":"
                    + Json.quote(rev) + ",\"ok\":false,\"error\":" + Json.quote(why) + "}";
            }
        }

        /* The layout half of the hello (docs/layouts.md): which layout is on screen and what
           this deck can draw. helloLine() merges it with the sounds half (Sounds.helloJson). */
        @SuppressWarnings("unchecked")
        String helloWithLayout(String soundsHello) {
            android.util.DisplayMetrics dm = getResources().getDisplayMetrics();
            int w = getWidth() > 0 ? getWidth() : dm.widthPixels;
            int h = getHeight() > 0 ? getHeight() : dm.heightPixels;
            /* Largest grid whose keys still come out >= MIN_KEY_PX after scaling. */
            float minScale = MIN_KEY_PX / (float) KEY;
            int maxCols = (int) ((w / minScale - LIGHT_STRIP - MARGIN + GAP) / (KEY + GAP));
            int maxRows = (int) ((h / minScale - 2 * MARGIN + GAP) / (KEY + GAP));
            List<Object> icons = new ArrayList<Object>(iconNames);
            java.util.Collections.sort((List<String>) (List<?>) icons);
            Map<String, Object> hello;
            try {
                hello = Json.parseObject(soundsHello);
            } catch (RuntimeException e) {
                Log.w("NavDeck", "sounds hello unparsable, sending the layout part only: " + e);
                hello = new java.util.LinkedHashMap<String, Object>();
                hello.put("type", "hello");
                hello.put("app", "android");
            }
            hello.put("app_version", APP_VERSION);
            Map<String, Object> bi = new java.util.LinkedHashMap<String, Object>();
            bi.put("commit", build.commit);
            bi.put("time", build.time);
            if (build.version.length() > 0) bi.put("version", build.version);
            hello.put("build", bi);
            hello.put("proto", 3L);
            hello.put("layout", layoutId);
            hello.put("rev", layoutRev);
            Object c = hello.get("caps");
            Map<String, Object> caps = c instanceof Map ? (Map<String, Object>) c
                : new java.util.LinkedHashMap<String, Object>();
            List<Object> screen = new ArrayList<Object>();
            screen.add((long) w);
            screen.add((long) h);
            caps.put("screen", screen);
            caps.put("density", (long) dm.densityDpi);
            caps.put("orientation", w >= h ? "landscape" : "portrait");
            caps.put("max_rows", (long) Math.max(1, maxRows));
            caps.put("max_cols", (long) Math.max(1, maxCols));
            caps.put("min_key_px", (long) MIN_KEY_PX);
            List<Object> styles = new ArrayList<Object>();
            for (String st : DeckLayout.STYLES) styles.add(st);
            caps.put("styles", styles);
            caps.put("pickers", Boolean.TRUE);
            caps.put("dimmers", Boolean.TRUE);    /* opens type = "dimmer" keys as a fly-out */
            caps.put("weather", Boolean.TRUE);    /* draws "weather" lines on weather tiles */
            caps.put("thermostats", Boolean.TRUE); /* type = "thermostat": face + fly-out */
            caps.put("hold", Boolean.TRUE);       /* hold, confirm, flyout (Gesture.java) */
            caps.put("icons", icons);
            List<Object> langs = new ArrayList<Object>();
            langs.add("en");
            langs.add("nl");
            caps.put("langs", langs);
            caps.put("backlight", Boolean.TRUE);  /* understands backlight / backlight_set */
            caps.put("power", Boolean.TRUE);      /* sends power / screen reports */
            caps.put("volume", Boolean.TRUE);     /* settings.volume, "volume" reports */
            caps.put("haptics", haptics.available()); /* can vibrate: settings.haptics matters */
            caps.put("camera", Boolean.TRUE);     /* camera_overlay + the camera port (7071) */
            caps.put("device", Compat.deviceInfo(getContext()).caps()); /* which device this is */
            hello.put("caps", caps);
            Object st = hello.get("settings");
            Map<String, Object> settings = st instanceof Map ? (Map<String, Object>) st
                : new java.util.LinkedHashMap<String, Object>();
            settings.put("language", lang());
            settings.put("haptics", haptics.on());
            hello.put("settings", settings);
            return Json.write(hello);
        }

        /* The language of the deck's own text: what the bridge last set, else the layout's. */
        String lang() {
            String l = uiLang;
            if (l != null) return l;
            l = layout == null ? null : Strings.normalize(layout.lang);
            return l != null ? l : Strings.fallback(java.util.Locale.getDefault().getLanguage());
        }

        String tr(String key, Object... args) { return Strings.get(lang(), key, args); }

        /* "settings" language (bridge thread): persist, then redraw on the UI thread. */
        void setLanguage(String language) {
            String l = Strings.normalize(language);
            if (l == null) {
                Log.w("NavDeck", "settings: unsupported language '" + language + "' ignored");
                return;
            }
            if (l.equals(uiLang)) return;
            uiLang = l;
            prefs.edit().putString(PREF_LANGUAGE, l).commit();
            Log.i("NavDeck", "language " + l);
            post(new Runnable() {
                public void run() {
                    if (bannerStatusText != null) bannerStatusText = lightDescription();
                    invalidate();
                }
            });
        }

        /* Icons ship as APK assets (assets/icons/*.png, staged from deck/icons/ by build.sh):
           white on transparent, so a SRC_IN colour filter tints them to any colour. */
        Bitmap loadIcon(String name) {
            if (name == null) return null;
            if (icons.containsKey(name)) return icons.get(name);
            Bitmap b = null;
            InputStream in = null;
            try {
                in = getContext().getAssets().open("icons/" + name + ".png");
                b = BitmapFactory.decodeStream(in);
            } catch (Exception e) {
                Log.w("NavDeck", "icon " + name + " not found: " + e);
            } finally {
                if (in != null) try { in.close(); } catch (Exception ignored) { }
            }
            icons.put(name, b);
            return b;
        }

        /* What's actually drawn/hit-tested this frame: the grid, with an open picker's row
           replaced by its options. */
        List<Tile> visibleTiles() {
            if (openPicker == null) return gridTiles;
            List<Tile> out = new ArrayList<Tile>();
            for (Tile t : gridTiles) if (t.row != openPicker.row) out.add(t);
            out.addAll(openPicker.options);
            return out;
        }

        @Override
        protected void onAttachedToWindow() {
            super.onAttachedToWindow();
            setupVoice();
            setupBattery();
            bridge.start();
            camStream.start();
            post(lightTick);
            postDelayed(forceBacklight, 5000);   /* see forceBacklight */
        }

        @Override
        protected void onDetachedFromWindow() {
            removeCallbacks(lightTick);
            removeCallbacks(forceBacklight);
            if (batteryReceiver != null) {
                getContext().unregisterReceiver(batteryReceiver);
                batteryReceiver = null;
            }
            if (debugReceiver != null) {
                getContext().unregisterReceiver(debugReceiver);
                debugReceiver = null;
            }
            if (voice != null) voice.stop();
            camStream.stop();
            bridge.stop();
            if (tts != null) {
                tts.stop();
                tts.shutdown();
            }
            super.onDetachedFromWindow();
        }

        /* ------------------------------------------------------------------ voice */

        void setupVoice() {
            if (voice != null) return;
            voice = new Voice(bridge, getContext().getCacheDir(), new Voice.Callback() {
                public void onRecording(final boolean active) {
                    post(new Runnable() {
                        public void run() {
                            /* local feedback right away; the bridge's voice_state follows */
                            if (active) {
                                showVoice("listening", tr("voice_listening"));
                                wakeScreen(false);
                            }
                        }
                    });
                }
            });
            voiceGain();
            bridge.setVoiceListener(new Bridge.VoiceListener() {
                public void onVoiceListen() { voice.listen(); }
                public void onVoiceStop() { voice.stop(); }
                public void onVoiceState(final String state, final String text) {
                    post(new Runnable() {
                        public void run() { showVoice(state, text); }
                    });
                }
                public void onPlayAudio(String format, byte[] data) { voice.play(data, format); }
            });
            /* Debug hooks for testing without tapping keys (taps fire real HA actions):
                 adb shell am broadcast -a com.navdeck.VOICE_LISTEN
                 adb shell am broadcast -a com.navdeck.VOICE_RECORD_TEST [--ei ms 5000] [--ei source 1]
                 adb shell am broadcast -a com.navdeck.SHOW_STATUS
                 adb shell am broadcast -a com.navdeck.BACKLIGHT_WAKE
                 adb shell am broadcast -a com.navdeck.BACKLIGHT_TEST --ei idle_s 20   (0 = off)
                 adb shell am broadcast -a com.navdeck.BACKLIGHT_TEST --ei level 0 [--ei for_s 15]  (like a key; wakes after for_s)
                 adb shell am broadcast -a com.navdeck.POWER_SIM --ei plugged 0 --ei level 15
                 adb shell am broadcast -a com.navdeck.POWER_SIM --ez clear true
                 adb shell am broadcast -a com.navdeck.SET_VOLUME --ei level 60
                 adb shell am broadcast -a com.navdeck.SET_BRIGHTNESS --ei level 100   (min 10)
                 adb shell am broadcast -a com.navdeck.OPEN_FADER --es kind volume|brightness
                 adb shell am broadcast -a com.navdeck.CLICK_BURST [--ei n 4] [--ei gap_ms 40] [--es sound ui/Effect_Tick.ogg]
               The second writes cache/voice_test.wav and logs a level summary. The third shows
               the traffic-light status banner, as a tap on the light does (local only: it sends
               nothing to the bridge), e.g. to screenshot the deck's own text per language.
               BACKLIGHT_WAKE wakes the screen like a touch, without touching anything;
               BACKLIGHT_TEST sets a short idle timeout until the app restarts; POWER_SIM fakes
               the battery state (sent to the bridge like the real one) until cleared.
               SET_VOLUME / SET_BRIGHTNESS do what releasing that fader does (keep the level,
               report it; volume clicks); CLICK_BURST plays n key clicks gap_ms apart, as fast
               taps would, without touching a key.
                 adb shell am broadcast -a com.navdeck.DIMMER_OPEN --es id staanlamp
                 adb shell am broadcast -a com.navdeck.DIMMER_DRAG --ei level 40 [--ez final true]
                 adb shell am broadcast -a com.navdeck.DIMMER_CLOSE
               open a dimmer's fly-out as a tap on its key would, move its fader as a finger
               would (same throttled "dimmer" lines to the bridge, so this really dims the
               light; without final the drag stays open, as if the finger were still down) and
               close it. Nothing else on the deck is touched.
                 adb shell am broadcast -a com.navdeck.CONFIRM_SHOW --es id office_off [--ez hold true]
                 adb shell am broadcast -a com.navdeck.CONFIRM_SHOW --es id staanlamp --ei hold_bar 60
               show a key's confirm overlay (closed by the next touch or its 5 s timeout) or
               its hold bar at that % for 2 s, for a screenshot. Neither sends anything: the
               overlay's yes is only a real touch.
                 adb shell am broadcast -a com.navdeck.THERMO_OPEN --es id ac_thermostat
                 adb shell am broadcast -a com.navdeck.THERMO_CLOSE
               open / close a thermostat's pop-over as a tap on its key / outside it would
               (nothing is sent: only a tap on -/+ or a choice talks to HA).
                 adb shell am broadcast -a com.navdeck.WAITING_SHOW [--ei s 10]
               shows the "waiting for PC" screen for s seconds, as after a boot (looks only).
                 adb shell am broadcast -a com.navdeck.CAMERA_OPEN --es id garage [--es label Garage]
                     [--ei duration 15] [--es sound none] [--ei w 352 --ei h 206]
                 adb shell am broadcast -a com.navdeck.CAMERA_CLOSE
               open the camera overlay as a camera_overlay line would (its picture comes from
               whoever connects to the camera port, 7071) / close it. Sends nothing to HA. */
            debugReceiver = new BroadcastReceiver() {
                public void onReceive(Context c, final Intent intent) {
                    if ("com.navdeck.VOICE_LISTEN".equals(intent.getAction())) {
                        voice.listen();
                        return;
                    }
                    if ("com.navdeck.SHOW_STATUS".equals(intent.getAction())) {
                        bannerStatusText = lightDescription();
                        showBanner();
                        return;
                    }
                    if (handleBacklightDebug(intent)) return;
                    if (handleVolumeDebug(intent)) return;
                    if (handleDimmerDebug(intent)) return;
                    if (handleThermoDebug(intent)) return;
                    if ("com.navdeck.WAITING_SHOW".equals(intent.getAction())) {
                        debugWaitingUntil = SystemClock.uptimeMillis()
                            + 1000L * Math.max(1, Math.min(60, intent.getIntExtra("s", 10)));
                        invalidate();
                        return;
                    }
                    if (handleConfirmDebug(intent)) return;
                    if ("com.navdeck.CAMERA_OPEN".equals(intent.getAction())) {
                        String id = intent.getStringExtra("id");
                        String label = intent.getStringExtra("label");
                        String sound = intent.getStringExtra("sound");
                        onCamera("camera_overlay", "{\"type\":\"camera_overlay\",\"id\":"
                            + Json.quote(id != null ? id : "test") + ",\"label\":"
                            + Json.quote(label != null ? label : (id != null ? id : "test"))
                            + ",\"duration\":" + intent.getIntExtra("duration", 15)
                            + ",\"sound\":" + Json.quote(sound != null ? sound : "")
                            + ",\"w\":" + intent.getIntExtra("w", 0)
                            + ",\"h\":" + intent.getIntExtra("h", 0) + "}");
                        return;
                    }
                    if ("com.navdeck.CAMERA_CLOSE".equals(intent.getAction())) {
                        post(new Runnable() {
                            public void run() { closeCamera("close"); }
                        });
                        return;
                    }
                    final int ms = intent.getIntExtra("ms", 5000);
                    Voice.audioSource = intent.getIntExtra("source", Voice.audioSource);
                    new Thread(new Runnable() {
                        public void run() {
                            Log.i("NavDeck", "voice test: rates " + Voice.probeRates());
                            java.io.File f = new java.io.File(getContext().getCacheDir(), "voice_test.wav");
                            Log.i("NavDeck", "voice test: " + voice.recordWav(f, ms) + " -> " + f);
                        }
                    }).start();
                }
            };
            IntentFilter filter = new IntentFilter();
            filter.addAction("com.navdeck.VOICE_LISTEN");
            filter.addAction("com.navdeck.VOICE_RECORD_TEST");
            filter.addAction("com.navdeck.SHOW_STATUS");
            filter.addAction("com.navdeck.BACKLIGHT_WAKE");
            filter.addAction("com.navdeck.BACKLIGHT_TEST");
            filter.addAction("com.navdeck.POWER_SIM");
            filter.addAction("com.navdeck.SET_VOLUME");
            filter.addAction("com.navdeck.CLICK_BURST");
            filter.addAction("com.navdeck.DIMMER_OPEN");
            filter.addAction("com.navdeck.CONFIRM_SHOW");
            filter.addAction("com.navdeck.DIMMER_DRAG");
            filter.addAction("com.navdeck.DIMMER_CLOSE");
            filter.addAction("com.navdeck.THERMO_OPEN");
            filter.addAction("com.navdeck.THERMO_CLOSE");
            filter.addAction("com.navdeck.WAITING_SHOW");
            filter.addAction("com.navdeck.CAMERA_OPEN");
            filter.addAction("com.navdeck.CAMERA_CLOSE");
            filter.addAction("com.navdeck.SET_BRIGHTNESS");
            filter.addAction("com.navdeck.OPEN_FADER");
            getContext().registerReceiver(debugReceiver, filter);
        }

        void showVoice(String state, String text) {
            removeCallbacks(hideVoice);
            if ("idle".equals(state) && (text == null || text.length() == 0)) {
                voiceText = null;
                invalidate();
                return;
            }
            if ("listening".equals(state)) voiceAccent = 0xFFFF5C5C;       /* red: mic open */
            else if ("thinking".equals(state)) voiceAccent = 0xFFFFB020;   /* amber */
            else if ("speaking".equals(state)) voiceAccent = 0xFF3DDC84;   /* green */
            else if ("error".equals(state)) voiceAccent = 0xFF8A8F98;
            else voiceAccent = 0xFF6CB6FF;
            if (text != null && text.length() > 0) voiceText = text;
            else if (voiceText == null) {
                voiceText = Strings.has("voice_" + state) ? tr("voice_" + state) : state;
            }
            /* listening/thinking stay up until the next state; answers fade like notifications */
            if (!"listening".equals(state) && !"thinking".equals(state)) {
                postDelayed(hideVoice, VOICE_BANNER_MS);
            }
            invalidate();
        }

        /* Bridge.Listener -- called from the bridge's own background thread, so hop to the UI
           thread (post() is safe to call from any thread) before touching view state. */
        @Override
        public void onTileText(final String id, final String text) {
            post(new Runnable() {
                public void run() {
                    Tile t = byId.get(id);
                    if (t != null) {
                        t.valueText = text;
                        t.valueAt = SystemClock.uptimeMillis();
                        invalidate();
                    }
                }
            });
        }

        @Override
        public void onWeather(final String id, final String icon, final String sub) {
            post(new Runnable() {
                public void run() {
                    Tile t = byId.get(id);
                    if (t == null || !t.isWeather) return;
                    t.wxIcon = icon;
                    t.wxSub = sub;
                    if (icon.length() > 0) loadIcon(icon);
                    invalidate();
                }
            });
        }

        @Override
        public void onButtonState(final String id, final boolean active) {
            post(new Runnable() {
                public void run() {
                    Tile t = byId.get(id);
                    if (t != null) { t.active = active; invalidate(); }
                }
            });
        }

        @Override
        public void onLevel(final String id, final int value, final boolean on,
                            final boolean dimmable, final boolean available,
                            final Dimmer.Look look) {
            post(new Runnable() {
                public void run() {
                    Tile t = byId.get(id);
                    if (t == null || t.dim == null) return;
                    int panels = dimmerPanels(t);
                    t.dim.remote(value, on, dimmable, available);
                    t.dim.remoteLook(look);
                    if (!dimmable && openDimmer == t) closeDimmer("light can't dim");
                    else if (openDimmer == t && panels != dimmerPanels(t)
                            && (openCt == null || !openCt.dragging)) {
                        placeDimmerPanels(t);  /* HA now says what colour it takes */
                    }
                    invalidate();
                }
            });
        }

        @Override
        public void onCamera(final String type, final String line) {
            if ("camera_close".equals(type)) {
                final String id;
                try {
                    Object v = Json.parseObject(line).get("id");
                    id = v instanceof String ? (String) v : "";
                } catch (RuntimeException e) {
                    return;
                }
                post(new Runnable() {
                    public void run() {
                        if (camera != null && camera.id.equals(id)) closeCamera("close");
                    }
                });
                return;
            }
            final CameraOverlay o;
            try {
                o = CameraOverlay.parse(line, SystemClock.uptimeMillis());
            } catch (RuntimeException e) {
                Log.w("NavDeck", "camera_overlay refused: " + e);
                return;
            }
            camOpenId = o.id;  /* now: the stream may connect before the UI thread runs */
            post(new Runnable() {
                public void run() { openCamera(o); }
            });
        }

        /* ------------------------------------------------------------------ camera overlay */

        /* A live camera clip over the whole deck (docs/protocol.md "Camera overlay"): the
           bridge's frames (CameraStream), a small "<dot> <label>" badge, the notification
           chime. It wakes the screen, swallows every touch (a tap closes it; nothing reaches
           the keys) and closes on camera_close, a stall, a tap or a lost link. The deck under
           it is left exactly as it was. */
        void openCamera(CameraOverlay o) {
            long now = SystemClock.uptimeMillis();
            synchronized (camLock) {
                if (camera != null && camera.id.equals(o.id)) {
                    camera.extend(o, now);
                    Log.i("NavDeck", "camera " + o.id + " again: extended");
                    return;
                }
            }
            if (camera != null) closeCamera("replaced");
            camOpenId = o.id;
            synchronized (camLock) { camera = o; }
            /* a finger already on a key: end that press as a cancelled touch would */
            if (pressedTile != null) {
                removeCallbacks(holdTick);
                if (gesture.cancel() == Gesture.RELEASE) bridge.sendEvent(pressedTile.id, "release");
                pressedTile = null;
            }
            pressedStat = null;
            camTouch = false;
            wakeScreen(false);  /* also at night: an alert asked for (quiet hours are the bridge's) */
            if (!"none".equals(o.sound)) {
                if (o.sound.length() == 0 || !sounds.playId(o.sound)) playNotifySound();
            }
            Log.i("NavDeck", "camera " + o.id + " open (" + o.durationMs / 1000 + " s)");
            removeCallbacks(camTick);
            post(camTick);
            invalidate();
        }

        void closeCamera(String reason) {
            CameraOverlay c;
            synchronized (camLock) {
                c = camera;
                camera = null;
            }
            if (c == null) return;
            if (c.id.equals(camOpenId)) camOpenId = null;
            removeCallbacks(camTick);
            camStream.closeCurrent();
            long now = SystemClock.uptimeMillis();
            String line;
            synchronized (camLock) { line = c.closedJson(reason, now); }
            bridge.sendLine(line);
            Log.i("NavDeck", "camera " + c.id + " closed (" + reason + ") " + line);
            invalidate();
        }

        /* While the overlay shows: keep the screen awake, close on a stall / no picture. */
        final Runnable camTick = new Runnable() {
            public void run() {
                long now = SystemClock.uptimeMillis();
                String why;
                synchronized (camLock) {
                    if (camera == null) return;
                    why = camera.closeReason(now);
                }
                if (why != null) {
                    closeCamera(why);
                    return;
                }
                backlight.wake(now);
                applyBacklight();
                postDelayed(this, 500);
            }
        };

        /* CameraStream.Host, on the stream thread */
        String camOpenId() { return camOpenId; }

        void camFrame(CameraStream.Feed f) {
            long now = SystemClock.uptimeMillis();
            String shown = null;
            synchronized (camLock) {
                if (camera != null && camera.id.equals(f.id) && camera.frame(now)) {
                    shown = camera.shownJson(now);
                }
            }
            if (shown != null) {
                bridge.sendLine(shown);
                Log.i("NavDeck", "camera " + f.id + " first frame " + shown);
            }
            postInvalidate();
        }

        void camStreamEnd(String id, String why) {
            Log.i("NavDeck", "camera stream " + id + " ended (" + why + ")");
            postInvalidate();
        }

        /* The camera window: the deck dimmed behind it, a frame in the keys' style, a title
           bar with "<dot> label" (red once live) and an X, the video inside
           (CameraOverlay.layout). A tap anywhere closes it, the X included. */
        static final int CAM_DIM = 0xC0000000;
        static final int CAM_RIM = 0xFF3A3D44;
        static final int CAM_X_FILL = 0xFF2E3036;
        static final int CAM_X_COLOR = 0xFFD6D9DE;

        void drawCamera(Canvas canvas) {
            CameraStream.Feed f = camStream.feed();
            CameraOverlay c = camera;
            if (c == null) return;
            boolean mine = f != null && f.id.equals(c.id);
            int[] g = CameraOverlay.layout(getWidth(), getHeight(), mine ? f.w : c.w,
                mine ? f.h : c.h);
            int title = CameraOverlay.chrome(getHeight())[0];
            canvas.drawColor(CAM_DIM);
            float r = Math.max(6, title * 0.3f);
            rect.set(g[0], g[1], g[2], g[3]);
            camBadgePaint.setStyle(Paint.Style.FILL);
            camBadgePaint.setColor(KEY_COLOR);
            canvas.drawRoundRect(rect, r, r, camBadgePaint);
            camBadgePaint.setStyle(Paint.Style.STROKE);
            camBadgePaint.setStrokeWidth(Math.max(1.5f, title * 0.05f));
            camBadgePaint.setColor(CAM_RIM);
            canvas.drawRoundRect(rect, r, r, camBadgePaint);
            camBadgePaint.setStyle(Paint.Style.FILL);
            camBadgePaint.setColor(Color.BLACK);
            canvas.drawRect(g[4], g[5], g[6], g[7], camBadgePaint);
            boolean live = false;
            if (mine) {
                synchronized (f.lock) {
                    Bitmap b = f.front;
                    if (b != null && !b.isRecycled()) {
                        camDst.set(g[4], g[5], g[6], g[7]);
                        camPaint.setFilterBitmap(b.getWidth() != camDst.width()
                            || b.getHeight() != camDst.height());
                        canvas.drawBitmap(b, null, camDst, camPaint);
                        live = true;
                    }
                }
            }
            /* title bar: "<dot> Garage" (Stream Deck terse), then the X */
            float cy = g[1] + (g[5] - g[1]) / 2f;
            float dot = title * 0.14f;
            dotPaint.setColor(live ? 0xFFFF3B30 : 0xFF8A8F98);
            float dx = g[0] + title * 0.45f;
            canvas.drawCircle(dx, cy, dot, dotPaint);
            String label = c.label;
            float maxText = g[8] - (dx + dot * 2.5f) - title * 0.3f;
            fitText(bannerTextPaint, label, maxText, title * 0.46f, title * 0.3f);
            canvas.drawText(label, dx + dot * 2.5f, cy + bannerTextPaint.getTextSize() * 0.36f,
                bannerTextPaint);
            rect.set(g[8], g[9], g[10], g[11]);
            camBadgePaint.setColor(CAM_X_FILL);
            canvas.drawRoundRect(rect, r * 0.7f, r * 0.7f, camBadgePaint);
            float in = (g[10] - g[8]) * 0.3f;
            glyphPaint.setColor(CAM_X_COLOR);
            float sw = glyphPaint.getStrokeWidth();
            glyphPaint.setStrokeWidth(Math.max(2f, title * 0.08f));
            canvas.drawLine(g[8] + in, g[9] + in, g[10] - in, g[11] - in, glyphPaint);
            canvas.drawLine(g[10] - in, g[9] + in, g[8] + in, g[11] - in, glyphPaint);
            glyphPaint.setStrokeWidth(sw);
        }

        public void onClimate(final String line) {
            final Map<String, Object> msg;
            try {
                msg = Json.parseObject(line);
            } catch (RuntimeException e) {
                Log.w("NavDeck", "bad climate line: " + e);
                return;
            }
            final Object id = msg.get("id");
            post(new Runnable() {
                public void run() {
                    Tile t = byId.get(id);
                    if (t == null || t.clim == null) return;
                    t.clim.remote(msg);
                    t.activeColor = Thermostat.modeFill(t.clim.mode);    /* lit in its mode's */
                    t.activeIconColor = Thermostat.modeIconColor(t.clim.mode);   /* colours */
                    if (openThermo == t) placeThermo();
                    invalidate();
                }
            });
        }

        @Override
        public void onStatus(final String id, final String state) {
            post(new Runnable() {
                public void run() {
                    if ("ha".equals(id)) { haStatus = state; updateLight(); }
                }
            });
        }

        @Override
        public void onLinkChanged(final boolean connected) {
            post(new Runnable() {
                public void run() {
                    if (!connected) haStatus = null; /* a new link must report HA health again */
                    if (!connected) closeCamera("link_down");
                    if (connected && !everLinked) {
                        everLinked = true;
                        Log.i("NavDeck", "first bridge link: waiting screen off");
                    }
                    if (!connected) {   /* the waiting screen comes back after the grace */
                        linkLostAt = SystemClock.uptimeMillis();
                        /* nothing under it may stay half-open (a drag whose release is
                           swallowed, a confirm waiting for a tap that can't be sent) */
                        closeConfirm("link_down");
                        closeThermostat("link_down");
                        if (openDimmer != null) closeDimmer("link_down");
                        else openFader = null;
                        removeCallbacks(waitTick);
                        postDelayed(waitTick, DROP_GRACE_MS);
                    }
                    invalidate();
                    updateLight();
                    if (connected) {   /* a new link gets the full picture at once */
                        sentPower = null;
                        screenSent = null;
                        volumeSent = null;
                        maybeReportPower();
                        reportScreen();
                        reportVolume();
                    }
                }
            });
        }

        int computeLight() {
            if (!bridge.isConnected()) return LIGHT_RED;
            if (SystemClock.uptimeMillis() - bridge.lastRxMs() > LINK_QUIET_MS) return LIGHT_AMBER;
            return "ok".equals(haStatus) ? LIGHT_GREEN : LIGHT_AMBER;
        }

        /* The deck's own text (Strings), in lang(): the bridge resolves the layout's labels;
           these few strings are built into the app. */
        String lightDescription() {
            switch (light) {
                case LIGHT_GREEN:
                    return tr("light_ok");
                case LIGHT_AMBER:
                    if (SystemClock.uptimeMillis() - bridge.lastRxMs() > LINK_QUIET_MS) {
                        long s = (SystemClock.uptimeMillis() - bridge.lastRxMs()) / 1000;
                        return tr("light_silent", s);
                    }
                    if ("down".equals(haStatus)) return tr("light_ha_down");
                    if ("off".equals(haStatus)) return tr("light_ha_off");
                    return tr("light_waiting");
                default:
                    return tr("light_none");
            }
        }

        void updateLight() {
            int l = computeLight();
            if (l != light) {
                light = l;
                invalidate();
            }
            if (bannerStatusText != null) {
                String d = lightDescription();
                if (!d.equals(bannerStatusText)) { bannerStatusText = d; invalidate(); }
            }
        }

        @Override
        public void onNotify(final String text) {
            post(new Runnable() {
                public void run() {
                    recentNotifications.add(text);
                    while (recentNotifications.size() > MAX_RECENT_NOTIFICATIONS) {
                        recentNotifications.remove(0);
                    }
                    notificationIndex = recentNotifications.size() - 1;
                    bannerStatusText = null;
                    showBanner();
                    wakeScreen(true);
                    if (SPEAK_NOTIFICATIONS) {
                        speak(text);
                    } else {
                        playNotifySound(); /* audible cue while real speech is disabled, see above */
                    }
                }
            });
        }

        void showBanner() {
            bannerVisible = true;
            removeCallbacks(hideBanner);
            postDelayed(hideBanner, BANNER_MS);
            invalidate();
        }

        void speak(String text) {
            if (!SPEAK_NOTIFICATIONS || !ttsReady) { playNotifySound(); return; }
            try {
                HashMap<String, String> params = new HashMap<String, String>();
                params.put("utteranceId", "notify");
                int result = tts.synthesizeToFile(text, params, ttsOutputPath);
                if (result != TextToSpeech.SUCCESS) {
                    Log.w("NavDeck", "synthesizeToFile returned failure: " + result);
                    playNotifySound();
                }
            } catch (Exception e) {
                Log.w("NavDeck", "tts synthesizeToFile failed: " + e);
                playNotifySound();
            }
        }

        void playTtsOutput() {
            try {
                MediaPlayer mp = new MediaPlayer();
                mp.setAudioStreamType(AudioManager.STREAM_MUSIC);
                mp.setDataSource(ttsOutputPath);
                mp.setOnCompletionListener(new MediaPlayer.OnCompletionListener() {
                    public void onCompletion(MediaPlayer p) {
                        p.release();
                        new java.io.File(ttsOutputPath).delete();
                    }
                });
                mp.prepare();
                mp.start();
            } catch (Exception e) {
                Log.w("NavDeck", "tts playback failed: " + e);
                playNotifySound();
            }
        }

        void playNotifySound() {
            if (!sounds.playNotify()) playClick();
        }

        void playClick() {
            sounds.playClick();
        }

        /* A press the deck answers: the click, plus a haptic tick where there is a vibrator
           (Haptics.java; the TomTom NAV4 has none, so there the click is all). */
        void pressClick() {
            playClick();
            haptics.tap();
        }

        /* A hold reached: the second click, and a longer tick. */
        void holdClick() {
            playClick();
            haptics.hold();
        }

        /* Bridge.Listener, bridge thread: the first line of every connection -- one hello with
           both the sounds (caps.sounds, settings) and the layout (layout/rev, layout caps). */
        @Override
        public String helloLine() {
            return helloWithLayout(sounds.helloJson());
        }

        @Override
        public void onSettings(String notifySound, String clickSound, String language) {
            sounds.apply(notifySound, clickSound);
            if (language != null) setLanguage(language);
        }

        /* ------------------------------------------------------------------ volume */

        /* ------------------------------------------------------------------ fly-out faders */

        float stripIconCy(int i) {
            int last = STRIP_KINDS.length - 1;
            return gridBottom() - (STRIP_ICON_BOTTOM + (last - i) * STRIP_ICON_STEP) * scale();
        }

        /* Which strip icon (0 speaker, 1 sun) is at (x, y), or -1. */
        int stripIconAt(float x, float y) {
            if (x < stripLeft()) return -1;
            for (int i = 0; i < STRIP_KINDS.length; i++) {
                if (Math.abs(y - stripIconCy(i)) <= STRIP_ICON_STEP * scale() / 2f) return i;
            }
            return -1;
        }

        /* Open the speaker's or the sun's fader over the grid's last column. */
        void openStripFader(int i) {
            if (openDimmer != null) closeDimmer("strip fader");  /* one fly-out at a time */
            if (openThermo != null) closeThermostat("strip fader");
            Fader f = i == 0
                ? new Fader("volume", "volume_up", VOLUME_ACCENT,
                    Fader.fromPercent(sounds.volume()), 0f)
                : new Fader("brightness", "light_mode", BRIGHT_ACCENT,
                    Fader.fromPercent(backlight.bright), Backlight.MIN_BRIGHT / 100f);
            float s = scale();
            f.at(keyX(cols - 1) * s, lightTop(), (keyX(cols - 1) + KEY) * s, gridBottom());
            f.scale = s;
            openFader = f;
            scheduleFaderClose();
            invalidate();
        }

        void scheduleFaderClose() {
            removeCallbacks(closeFader);
            /* a dimmer stays open for its layout's close_after; the speaker and sun 5 s */
            postDelayed(closeFader, openDimmer != null ? openDimmer.closeAfterS * 1000L
                : Fader.CLOSE_MS);
        }

        /* While dragging: apply the value live, store nothing yet. */
        void faderChanged(Fader f) {
            if (Dimmer.KIND.equals(f.kind) && openDimmer != null) {
                Tile t = openDimmer;
                long now = SystemClock.uptimeMillis();
                int send = t.dim.dragging ? t.dim.drag(f.percent(), now)
                    : t.dim.start(f.percent(), now);
                if (send >= 0) bridge.sendLine(Dimmer.levelJson(t.id, send, false));
            } else if (Dimmer.CT_KIND.equals(f.kind) && openDimmer != null) {
                Tile t = openDimmer;
                long now = SystemClock.uptimeMillis();
                int k = Dimmer.kelvinAt(f.value, t.dim.look.kmin, t.dim.look.kmax);
                int send = t.dim.temp.dragging ? t.dim.temp.drag(k, now)
                    : t.dim.temp.start(k, now);
                if (send >= 0) bridge.sendLine(Dimmer.kelvinJson(t.id, send, false));
            } else if ("volume".equals(f.kind)) {
                sounds.setVolume(f.percent());
                voiceGain();
            } else if ("brightness".equals(f.kind)) {
                backlight.bright = Math.max(Backlight.MIN_BRIGHT, f.percent());
                applyBacklight();
            }
            invalidate();
        }

        /* The finger lifted: keep the value. */
        void faderReleased(Fader f) {
            if (Dimmer.KIND.equals(f.kind) && openDimmer != null) {
                Tile t = openDimmer;
                int send = t.dim.release(f.percent(), SystemClock.uptimeMillis());
                bridge.sendLine(Dimmer.levelJson(t.id, send, true));
                Log.i("NavDeck", "dimmer " + t.id + " set to " + send + "%");
            } else if (Dimmer.CT_KIND.equals(f.kind) && openDimmer != null) {
                Tile t = openDimmer;
                int k = Dimmer.kelvinAt(f.value, t.dim.look.kmin, t.dim.look.kmax);
                int send = t.dim.temp.release(k, SystemClock.uptimeMillis());
                bridge.sendLine(Dimmer.kelvinJson(t.id, send, true));
                Log.i("NavDeck", "dimmer " + t.id + " set to " + send + " K");
            } else if ("volume".equals(f.kind)) commitVolume(f.percent(), "fader");
            else if ("brightness".equals(f.kind)) commitBrightness(f.percent(), "fader");
        }

        /* UI thread: keep the screen's normal ("bright") level, never below MIN_BRIGHT (0 would
           put the device to sleep); it goes to the bridge in the "screen" report. */
        void commitBrightness(int pct, String source) {
            backlight.bright = Math.max(Backlight.MIN_BRIGHT, Math.min(100, pct));
            saveBacklightPrefs();
            backlight.wake(SystemClock.uptimeMillis());
            Log.i("NavDeck", "brightness " + backlight.bright + " set by " + source);
            applyBacklight();
            invalidate();
        }

        /* UI thread: a final level (fader release, the bridge, a debug broadcast): keep it,
           tell the bridge, and click at the new level so it can be heard. */
        void commitVolume(int pct, String source) {
            sounds.saveVolume(pct);
            voiceGain();
            Log.i("NavDeck", "volume set by " + source);
            reportVolume();
            playClick();
            invalidate();
        }

        void voiceGain() {
            if (voice != null) voice.gain = sounds.gain();
        }

        /* "volume" report to the bridge (docs/protocol.md): on link up and on every change. */
        void reportVolume() {
            if (!bridge.isConnected()) return;
            String line = Volume.reportJson(sounds.volume());
            if (line.equals(volumeSent)) return;
            volumeSent = line;
            bridge.sendLine(line);
        }

        /* Bridge.Listener, bridge thread: "settings" with haptics (the Windows app's switch). */
        @Override
        public void onHaptics(boolean on) {
            haptics.set(on);
        }

        /* Bridge.Listener, bridge thread: "settings" with a volume (the tray app set it). */
        @Override
        public void onVolume(final int pct) {
            post(new Runnable() {
                public void run() {
                    Fader f = openFader;
                    if (f != null && f.dragging && "volume".equals(f.kind)) return;  /* finger wins */
                    commitVolume(pct, "bridge");
                    if (f != null && "volume".equals(f.kind)) f.value = Fader.fromPercent(pct);
                }
            });
        }

        @Override
        public void onPlaySound(String sound) {
            sounds.playId(sound); /* preview only: never touches tiles or sends a button event */
        }

        /* ------------------------------------------------------------------ backlight */

        static final String BL_PREFIX = "bl_";

        void loadBacklightPrefs() {
            Backlight b = backlight;
            b.idleEnabled = prefs.getBoolean(BL_PREFIX + "idle", b.idleEnabled);
            b.idleMs = Math.max(Backlight.MIN_IDLE_MS, prefs.getLong(BL_PREFIX + "idle_ms", b.idleMs));
            b.dim = prefs.getInt(BL_PREFIX + "dim", b.dim);
            b.bright = Math.max(Backlight.MIN_BRIGHT, prefs.getInt(BL_PREFIX + "bright", b.bright));
            b.nightLevel = prefs.getInt(BL_PREFIX + "night_level", b.nightLevel);
            b.lowBatteryDim = prefs.getBoolean(BL_PREFIX + "low_battery_dim", b.lowBatteryDim);
        }

        void saveBacklightPrefs() {
            Backlight b = backlight;
            prefs.edit().putBoolean(BL_PREFIX + "idle", b.idleEnabled)
                .putLong(BL_PREFIX + "idle_ms", b.idleMs).putInt(BL_PREFIX + "dim", b.dim)
                .putInt(BL_PREFIX + "bright", b.bright)
                .putInt(BL_PREFIX + "night_level", b.nightLevel)
                .putBoolean(BL_PREFIX + "low_battery_dim", b.lowBatteryDim).commit();
        }

        /* Bridge.Listener, bridge thread: "backlight" settings or a "backlight_set" command. */
        @Override
        public void onBacklight(final String type, String line) {
            final Map<String, Object> msg;
            try {
                msg = Json.parseObject(line);
            } catch (RuntimeException e) {
                Log.w("NavDeck", type + ": unparsable, ignored: " + e);
                return;
            }
            post(new Runnable() {
                public void run() {
                    long now = SystemClock.uptimeMillis();
                    if ("backlight".equals(type)) {
                        backlight.applySettings(msg);
                        saveBacklightPrefs();
                        Log.i("NavDeck", "backlight settings: idle " + backlight.idleEnabled + " "
                            + backlight.idleMs / 1000 + " s, dim " + backlight.dim + ", bright "
                            + backlight.bright + ", night " + backlight.night + " ("
                            + backlight.nightLevel + ")");
                    } else {
                        backlight.applyCommand(msg, now);
                        Log.i("NavDeck", "backlight command -> " + backlight.target(now));
                    }
                    applyBacklight();
                }
            });
        }

        /* Wake the screen without a touch. notAtNight: leave a night-dark screen dark (a
           notification shouldn't light up a dark bedroom). */
        void wakeScreen(boolean notAtNight) {
            if (notAtNight && backlight.night) return;
            backlight.wake(SystemClock.uptimeMillis());
            applyBacklight();
        }

        void setWindowBrightness(float b) {
            try {
                android.view.Window w = ((Activity) getContext()).getWindow();
                WindowManager.LayoutParams lp = w.getAttributes();
                lp.screenBrightness = b;
                w.setAttributes(lp);
            } catch (RuntimeException e) {
                Log.w("NavDeck", "backlight: can't set the window brightness: " + e);
            }
        }

        /* Make the power manager really apply our override. On this ICS build an override
           set early (right after boot) is stored but not applied until the next power-state
           change (dumpsys power: override 255, target -1, the system's 51 on screen), and
           setting the same value again is a no-op. So: a slightly different value now, the
           real one a moment later. Called on window focus and a few seconds after start. */
        final Runnable forceBacklight = new Runnable() {
            public void run() {
                int level = backlight.target(SystemClock.uptimeMillis());
                float b = Backlight.windowBrightness(level);
                setWindowBrightness(b >= 0.5f ? b - 0.02f : b + 0.02f);
                appliedLevel = -1;
                postDelayed(new Runnable() {
                    public void run() { applyBacklight(); }
                }, 300);
            }
        };

        @Override
        public void onWindowFocusChanged(boolean hasFocus) {
            super.onWindowFocusChanged(hasFocus);
            if (hasFocus) {
                removeCallbacks(forceBacklight);
                postDelayed(forceBacklight, 500);
            }
        }

        /* UI thread. Sets the window's brightness override when the level changes. */
        void applyBacklight() {
            long now = SystemClock.uptimeMillis();
            int level = backlight.target(now);
            if (level != appliedLevel) {
                setWindowBrightness(Backlight.windowBrightness(level));
                boolean redraw = (appliedLevel == 0) != (level == 0);
                Log.i("NavDeck", "backlight " + appliedLevel + " -> " + level + " ("
                    + backlight.reason(now) + ")");
                appliedLevel = level;
                if (redraw) invalidate();
            }
            reportScreen();
        }

        /* "screen" report to the bridge when level or reason changed (docs/protocol.md). */
        void reportScreen() {
            if (!bridge.isConnected() || appliedLevel < 0) return;
            String reason = backlight.reason(SystemClock.uptimeMillis());
            String line = "{\"type\":\"screen\",\"level\":" + appliedLevel + ",\"reason\":\""
                + reason + "\",\"bright\":"
                + Math.max(Backlight.MIN_BRIGHT, Math.min(100, backlight.bright)) + "}";
            if (line.equals(screenSent)) return;
            screenSent = line;
            bridge.sendLine(line);
        }

        /* Debug broadcasts for the backlight and power (see setupVoice). */
        boolean handleBacklightDebug(Intent intent) {
            String a = intent.getAction();
            long now = SystemClock.uptimeMillis();
            if ("com.navdeck.BACKLIGHT_WAKE".equals(a)) {
                Log.i("NavDeck", "debug: wake");
                backlight.wake(now);
                applyBacklight();
                return true;
            }
            if ("com.navdeck.BACKLIGHT_TEST".equals(a) && intent.hasExtra("level")) {
                /* what a type = "backlight" key does, without tapping one */
                backlight.set(intent.getIntExtra("level", 0), now);
                /* a test must never leave the screen dark: wake again after for_s (default 15) */
                final long forMs = Math.max(1, intent.getIntExtra("for_s", 15)) * 1000L;
                Log.i("NavDeck", "debug: manual level " + backlight.target(now) + " for "
                    + forMs / 1000 + " s");
                applyBacklight();
                postDelayed(new Runnable() {
                    public void run() {
                        Log.i("NavDeck", "debug: manual level test over, waking");
                        wakeScreen(false);
                    }
                }, forMs);
                return true;
            }
            if ("com.navdeck.BACKLIGHT_TEST".equals(a)) {
                backlight.testIdleMs = Math.max(0, intent.getIntExtra("idle_s", 0)) * 1000L;
                Log.i("NavDeck", "debug: test idle timeout " + backlight.testIdleMs / 1000 + " s");
                backlight.wake(now);
                applyBacklight();
                return true;
            }
            if ("com.navdeck.POWER_SIM".equals(a)) {
                if (intent.getBooleanExtra("clear", false)) {
                    simPower = null;
                } else {
                    int plugged = intent.getIntExtra("plugged", Power.PLUGGED_NONE);
                    int level = intent.getIntExtra("level", 50);
                    int status = intent.getIntExtra("status", plugged == Power.PLUGGED_NONE
                        ? Power.STATUS_DISCHARGING : Power.STATUS_CHARGING);
                    simPower = new Power(plugged, status, level, intent.getIntExtra("voltage", 3700));
                }
                Log.i("NavDeck", "debug: power sim " + simPower);
                updatePower();
                return true;
            }
            return false;
        }

        /* Debug broadcasts for the volume (see setupVoice). */
        boolean handleVolumeDebug(Intent intent) {
            String a = intent.getAction();
            if ("com.navdeck.SET_BRIGHTNESS".equals(a)) {
                commitBrightness(intent.getIntExtra("level", 100), "debug");
                return true;
            }
            if ("com.navdeck.OPEN_FADER".equals(a)) {  /* for screenshots: as a tap on the icon */
                openStripFader("brightness".equals(intent.getStringExtra("kind")) ? 1 : 0);
                return true;
            }
            if ("com.navdeck.SET_VOLUME".equals(a)) {
                commitVolume(intent.getIntExtra("level", Volume.DEFAULT), "debug");
                return true;
            }
            if ("com.navdeck.CLICK_BURST".equals(a)) {
                String test = intent.getStringExtra("sound");
                if (test != null && !sounds.tryClick(test)) {
                    Log.w("NavDeck", "debug: click burst: unknown sound " + test);
                    return true;
                }
                if (test != null) {  /* the click player prepares in the background: wait a moment */
                    Intent again = new Intent(intent);
                    again.removeExtra("sound");
                    final Intent burst = again;
                    postDelayed(new Runnable() {
                        public void run() { handleVolumeDebug(burst); }
                    }, 500);
                    return true;
                }
                int n = Math.max(1, Math.min(20, intent.getIntExtra("n", 4)));
                long gap = Math.max(0, Math.min(1000, intent.getIntExtra("gap_ms", 40)));
                Log.i("NavDeck", "debug: click burst " + n + " x " + gap + " ms");
                for (int i = 0; i < n; i++) {
                    postDelayed(new Runnable() {
                        public void run() { playClick(); }
                    }, i * gap);
                }
                return true;
            }
            return false;
        }

        /* ------------------------------------------------------------------ power */

        void setupBattery() {
            if (batteryReceiver != null) return;
            batteryReceiver = new BroadcastReceiver() {
                public void onReceive(Context c, Intent i) {
                    realPower = Power.of(i.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0),
                        i.getIntExtra(BatteryManager.EXTRA_STATUS, Power.STATUS_UNKNOWN),
                        i.getIntExtra(BatteryManager.EXTRA_LEVEL, -1),
                        i.getIntExtra(BatteryManager.EXTRA_SCALE, 100),
                        i.getIntExtra(BatteryManager.EXTRA_VOLTAGE, -1));
                    updatePower();
                }
            };
            /* sticky: delivered at once with the current state */
            getContext().registerReceiver(batteryReceiver,
                new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        }

        Power power() { return simPower != null ? simPower : realPower; }

        /* UI thread: a new power reading (real or simulated). */
        void updatePower() {
            Power p = power();
            if (p == null) return;
            backlight.batteryLow = p.low();
            if (p.onBattery() && !shownOnBattery) {
                Log.w("NavDeck", "on battery: " + p);
                showPowerBanner(tr("battery_on", p.level), p.low());
                wakeScreen(true);
            } else if (p.low() && !shownLow) {
                Log.w("NavDeck", "battery low: " + p);
                showPowerBanner(tr("battery_low", p.level), true);
            } else if (!p.onBattery() && shownOnBattery) {
                Log.i("NavDeck", "back on USB power: " + p);
            }
            shownOnBattery = p.onBattery();
            shownLow = p.low();
            applyBacklight();
            invalidate();
            maybeReportPower();
        }

        /* The on-battery / low-battery banner: the top strip like a notification, for
           POWER_BANNER_MS. Its own field, because the traffic-light banner text is rewritten
           every second while it shows. */
        String powerText = null;
        int powerAccent = 0;
        static final long POWER_BANNER_MS = 10000;
        final Runnable hidePower = new Runnable() {
            public void run() { powerText = null; invalidate(); }
        };

        void showPowerBanner(String text, boolean low) {
            powerText = text;
            powerAccent = low ? LAMP_COLORS[LIGHT_RED] : LAMP_COLORS[LIGHT_AMBER];
            removeCallbacks(hidePower);
            postDelayed(hidePower, POWER_BANNER_MS);
            invalidate();
        }

        /* "power" to the bridge: on link up, on a change, and every POWER_REPORT_MS. */
        void maybeReportPower() {
            Power p = power();
            if (p == null || !bridge.isConnected()) return;
            long now = SystemClock.uptimeMillis();
            if (!p.differs(sentPower) && now - powerSentAt < POWER_REPORT_MS) return;
            sentPower = p;
            powerSentAt = now;
            bridge.sendLine(p.json(System.currentTimeMillis()));
        }

        /* A small battery badge under the traffic light while running on battery. */
        void drawPower(Canvas canvas) {
            Power p = power();
            if (p == null || !p.onBattery()) return;
            float cx = lightCx();
            float u = scale();                     /* design units, like the light */
            float top = lightTop() + (LIGHT_H + 8) * u;  /* between the light and the slider */
            int color = p.low() ? LAMP_COLORS[LIGHT_RED] : LAMP_COLORS[LIGHT_AMBER];
            float bw = 24 * u, bh = 12 * u;
            housingRimPaint.setColor(color);
            rect.set(cx - bw / 2f, top, cx + bw / 2f - 2 * u, top + bh);
            canvas.drawRoundRect(rect, 2 * u, 2 * u, housingRimPaint);
            dotPaint.setColor(color);
            rect.set(cx + bw / 2f - 2 * u, top + 3 * u, cx + bw / 2f, top + bh - 3 * u);
            canvas.drawRect(rect, dotPaint);
            float frac = p.level < 0 ? 0 : p.level / 100f;
            rect.set(cx - bw / 2f + 2 * u, top + 2 * u, cx - bw / 2f + 2 * u + (bw - 8 * u) * frac,
                top + bh - 2 * u);
            canvas.drawRect(rect, dotPaint);
            housingRimPaint.setColor(0xFF2E3036);
            labelPaint.setColor(color);
            labelPaint.setTextSize(10 * u);
            canvas.drawText(p.level < 0 ? "?" : p.level + "%", cx, top + bh + 12 * u, labelPaint);
            labelPaint.setTextSize(11);
        }

        /* ------------------------------------------------------------------ geometry */

        /* Grid coordinates are design units (72 px keys); `scale` maps them to the screen.
           The office grid is exactly 440 x 268 units, so on the GO 5000 (480x272) scale = 1. */
        static float keyX(int col) { return MARGIN + col * (KEY + GAP); }
        static float keyY(int row) { return MARGIN + row * (KEY + GAP); }
        float gridW() { return MARGIN + cols * (KEY + GAP) - GAP; }
        float gridH() { return 2 * MARGIN + rows * (KEY + GAP) - GAP; }
        float scale() {
            if (getWidth() <= 0 || getHeight() <= 0) return 1f;
            return Math.min(getWidth() / (gridW() + LIGHT_STRIP), getHeight() / gridH());
        }

        /* The status light: one lamp, green, amber or red, centred in the strip right of the
           grid, its top on row 0's top edge. The strip is LIGHT_STRIP design units wide and
           everything in it (light, battery badge, speaker, sun, their fly-out faders, the
           banner) is sized in design units times scale(), like the keys: on the GO 5000's
           480x272 with the 3x5 office grid scale() is exactly 1. The speaker and sun (fly-out
           faders) sit under it. LIGHT_H is the lamp's box, halo excluded. */
        static final float LIGHT_H = 20, LAMP_R = 7f;
        float lightCx() { return (gridW() * scale() + getWidth()) / 2f; }
        float lightTop() { return keyY(0) * scale(); }
        float stripLeft() { return gridW() * scale(); }
        float gridBottom() { return (gridH() - MARGIN) * scale(); }  /* last row's bottom edge */
        boolean inLight(float x, float y) {
            return x >= stripLeft() && y <= lightTop() + (LIGHT_H + 12) * scale();
        }

        /* x, y in screen pixels. */
        Tile tileAt(float x, float y) {
            float s = scale();
            for (Tile t : visibleTiles()) {
                if (hit(t, x / s, y / s)) return t;
            }
            return null;
        }

        boolean hit(Tile t, float x, float y) {
            float tx = keyX(t.col);
            float ty = keyY(t.row);
            return x >= tx && x <= tx + KEY && y >= ty && y <= ty + KEY;
        }

        boolean inBanner(float y) {
            return bannerVisible && y <= BANNER_HEIGHT * scale()
                && (bannerStatusText != null || !recentNotifications.isEmpty());
        }

        /* ------------------------------------------------------------------ touch */

        /* Every touch goes through the backlight first. It wakes a dimmed screen and still
           presses the key; on a black screen the whole waking gesture is swallowed here, so a
           key you can't see is never pressed. */
        @Override
        public boolean dispatchTouchEvent(MotionEvent event) {
            int a = event.getActionMasked();
            int mapped = a == MotionEvent.ACTION_DOWN ? Backlight.DOWN
                : a == MotionEvent.ACTION_UP ? Backlight.UP
                : a == MotionEvent.ACTION_CANCEL ? Backlight.CANCEL : Backlight.MOVE;
            if (camera != null || camTouch) {
                /* the camera overlay takes the whole touch: a tap closes it, no key sees it */
                if (mapped == Backlight.DOWN) {
                    camTouch = true;
                    backlight.wake(SystemClock.uptimeMillis());
                    applyBacklight();
                    closeCamera("tap");
                } else if (mapped == Backlight.UP || mapped == Backlight.CANCEL) {
                    camTouch = false;
                }
                return true;
            }
            boolean swallow = backlight.onTouch(mapped, SystemClock.uptimeMillis());
            if (mapped == Backlight.DOWN) applyBacklight();
            if (swallow) return true;
            return super.dispatchTouchEvent(event);
        }

        @Override
        public boolean onTouchEvent(MotionEvent event) {
            int action = event.getAction();
            if (handleConfirmTouch(action, event.getX(), event.getY())) return true;
            if (handleWaitingTouch(action)) return true;
            if (handleThermoTouch(action, event.getX(), event.getY())) return true;
            if (handleFaderTouch(action, event.getX(), event.getY())) return true;
            if (action == MotionEvent.ACTION_DOWN && voiceText != null && bannerStatusText == null
                    && event.getY() <= BANNER_HEIGHT * scale()) {
                voicePressed = true; /* tapping the voice banner dismisses it */
                return true;
            }
            if (voicePressed) {
                if (action == MotionEvent.ACTION_UP) { hideVoice.run(); removeCallbacks(hideVoice); }
                if (action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_CANCEL) {
                    voicePressed = false;
                }
                return true;
            }
            if (action == MotionEvent.ACTION_DOWN && inBanner(event.getY())) {
                bannerPressed = true;
                return true;
            }
            if (bannerPressed) {
                if (action == MotionEvent.ACTION_UP && inBanner(event.getY())) {
                    if (bannerStatusText != null || recentNotifications.isEmpty()) {
                        hideBanner.run(); removeCallbacks(hideBanner);
                    } else {
                        int size = recentNotifications.size();
                        notificationIndex = (notificationIndex - 1 + size) % size; /* cycle back */
                        showBanner(); /* also resets the 6s timer */
                    }
                }
                if (action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_CANCEL) {
                    bannerPressed = false;
                }
                return true;
            }
            if (action == MotionEvent.ACTION_DOWN && inLight(event.getX(), event.getY())) {
                lightPressed = true;
                return true;
            }
            if (lightPressed) {
                if (action == MotionEvent.ACTION_UP && inLight(event.getX(), event.getY())) {
                    pressClick();
                    bannerStatusText = lightDescription();
                    showBanner();
                }
                if (action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_CANCEL) {
                    lightPressed = false;
                }
                return true;
            }
            Tile t = tileAt(event.getX(), event.getY());
            long now = SystemClock.uptimeMillis();
            switch (action) {
                case MotionEvent.ACTION_DOWN:
                    if (t != null && t.isButton()) {
                        pressedTile = t;
                        pressClick();
                        Gesture.Key k = keyOf(t);
                        if (gesture.down(k, now) == Gesture.PRESS_NOW) {
                            bridge.sendEvent(t.id, "press");
                        }
                        if (k.hold) postDelayed(holdTick, Gesture.FEEDBACK_MS);
                        invalidate();
                    } else if (t != null) {
                        pressedStat = t;  /* display-only: look pressed and tick, no click */
                        haptics.tap();
                        invalidate();
                    }
                    return true;
                case MotionEvent.ACTION_MOVE:
                    if (pressedStat != null && t != pressedStat) {
                        pressedStat = null;  /* slid off: no longer pressed */
                        invalidate();
                    }
                    if (pressedTile != null && t != pressedTile) {
                        /* dragged off the key -- cancel the press (and any hold) */
                        if (gesture.cancel() == Gesture.RELEASE) {
                            bridge.sendEvent(pressedTile.id, "release");
                        }
                        removeCallbacks(holdTick);
                        pressedTile = null;
                        invalidate();
                    }
                    return true;
                case MotionEvent.ACTION_UP:
                    removeCallbacks(holdTick);
                    pressedStat = null;
                    if (pressedTile != null && t == pressedTile) {
                        Tile p = pressedTile;
                        pressedTile = null;
                        onGesture(gesture.up(now), p);
                    } else {
                        gesture.cancel();
                        pressedTile = null;
                    }
                    invalidate();
                    return true;
                case MotionEvent.ACTION_CANCEL:
                    removeCallbacks(holdTick);
                    pressedStat = null;
                    if (pressedTile != null && gesture.cancel() == Gesture.RELEASE) {
                        bridge.sendEvent(pressedTile.id, "release");
                    }
                    pressedTile = null;
                    invalidate();
                    return true;
            }
            return super.onTouchEvent(event);
        }

        /* ------------------------------------------------------------------ tap and hold */

        /* What a key can do with a finger (docs/layouts.md "Tap and hold"). A dimmer whose
           light can't dim is a plain toggle: no fader to open on tap or hold. */
        static Gesture.Key keyOf(Tile t) {
            boolean fader = opensFlyout(t);
            return new Gesture.Key(t.id, t.kind == KIND_PICKER || (fader && !t.flyoutOnHold)
                || t.isThermostat,
                t.hold || (fader && t.flyoutOnHold), t.confirm, t.holdConfirm);
        }

        /* While the finger is down on a key with a hold: animate the bar, fire the hold. */
        final Runnable holdTick = new Runnable() {
            public void run() {
                Tile p = pressedTile;
                if (p == null || !gesture.active()) return;
                int r = gesture.tick(SystemClock.uptimeMillis());
                if (r != Gesture.NONE) {
                    onGesture(r, p);  /* the lift that follows does nothing */
                } else {
                    postDelayed(this, HOLD_FRAME_MS);
                }
                invalidate();
            }
        };

        void onGesture(int r, Tile t) {
            switch (r) {
                case Gesture.RELEASE:
                    bridge.sendEvent(t.id, "release");
                    optionChosen(t);
                    break;
                case Gesture.TAP:
                    doTap(t, false);
                    break;
                case Gesture.HOLD:
                    holdClick();  /* the second tick says "held" */
                    doHold(t, false);
                    break;
                case Gesture.CONFIRM_TAP:
                case Gesture.CONFIRM_HOLD:
                    if (r == Gesture.CONFIRM_HOLD) holdClick();
                    openConfirm(t, r == Gesture.CONFIRM_HOLD);
                    break;
                default:
                    break;
            }
        }

        void doTap(Tile t, boolean confirmed) {
            if (t.kind == KIND_PICKER) {
                /* picker tap: open/close it, no bridge send */
                openPicker = openPicker == t ? null : t;
            } else if (opensFlyout(t) && !t.flyoutOnHold) {
                openDimmer(t, "tap"); /* local: the fader sends */
            } else if (t.isThermostat) {
                openThermostat(t, "tap");
            } else {
                bridge.sendEvent(t.id, "press", confirmed);
                bridge.sendEvent(t.id, "release");
                optionChosen(t);
            }
            invalidate();
        }

        void doHold(Tile t, boolean confirmed) {
            if (pressedTile == t) {  /* still under the finger: the lift is the hold's */
                pressedTile = null;
                gesture.cancel();
                removeCallbacks(holdTick);
            }
            if (opensFlyout(t) && t.flyoutOnHold) {
                openDimmer(t, "hold");
            } else {
                bridge.sendEvent(t.id, "hold", confirmed);
                Log.i("NavDeck", "hold " + t.id + (confirmed ? " (confirmed)" : ""));
                optionChosen(t);
            }
            invalidate();
        }

        /* An option chosen (tapped or held) closes its picker. */
        void optionChosen(Tile t) {
            if (openPicker != null && openPicker.options.contains(t)) openPicker = null;
        }

        /* The confirm overlay: the deck's middle row shows the key's icon, a cross and a tick,
           over a scrim. Nothing is sent until the tick; the cross, a tap anywhere else or 5 s
           without a touch cancel. Touches in its first 300 ms are ignored (a bouncing finger). */
        void openConfirm(Tile t, boolean hold) {
            if (pressedTile == t) {
                pressedTile = null;
                gesture.cancel();
                removeCallbacks(holdTick);
            }
            confirmTile = t;
            confirmHold = hold;
            confirmAt = SystemClock.uptimeMillis();
            confirmPressed = CONFIRM_NONE;
            confirmCells = Gesture.confirmCells(rows, cols, t.row, t.col);
            removeCallbacks(confirmTimeout);
            postDelayed(confirmTimeout, Gesture.CONFIRM_TIMEOUT_MS);
            Log.i("NavDeck", "confirm " + t.id + (hold ? " hold" : " tap") + "?");
            invalidate();
        }

        void closeConfirm(String why) {
            if (confirmTile == null) return;
            Log.i("NavDeck", "confirm " + confirmTile.id + ": " + why);
            confirmTile = null;
            confirmPressed = CONFIRM_NONE;
            removeCallbacks(confirmTimeout);
            invalidate();
        }

        final Runnable confirmTimeout = new Runnable() {
            public void run() { closeConfirm("timeout"); }
        };

        int confirmKeyAt(float x, float y) {
            float s = scale();
            int[] c = confirmCells;
            if (c[3] >= 0 && hitCell(c[0], c[3], x / s, y / s)) return CONFIRM_OK;
            if (c[2] >= 0 && hitCell(c[0], c[2], x / s, y / s)) return CONFIRM_CANCEL;
            return CONFIRM_OUT;
        }

        boolean hitCell(int row, int col, float x, float y) {
            float tx = keyX(col), ty = keyY(row);
            return x >= tx && x <= tx + KEY && y >= ty && y <= ty + KEY;
        }

        /* Modal while open: every touch is the overlay's. A lift needs its own touch-down on
           the overlay, so the finger that opened it (a hold) does nothing when it lifts. */
        boolean handleConfirmTouch(int action, float x, float y) {
            if (confirmTile == null) return false;
            if (action == MotionEvent.ACTION_DOWN) {
                confirmPressed = SystemClock.uptimeMillis() - confirmAt < Gesture.CONFIRM_ARM_MS
                    ? CONFIRM_NONE : confirmKeyAt(x, y);
                if (confirmPressed == CONFIRM_OK || confirmPressed == CONFIRM_CANCEL) pressClick();
                removeCallbacks(confirmTimeout);
                postDelayed(confirmTimeout, Gesture.CONFIRM_TIMEOUT_MS);
                invalidate();
            } else if (action == MotionEvent.ACTION_MOVE) {
                if (confirmPressed != CONFIRM_NONE && confirmKeyAt(x, y) != confirmPressed) {
                    confirmPressed = CONFIRM_NONE;  /* slid off: nothing on lift */
                    invalidate();
                }
            } else if (action == MotionEvent.ACTION_UP) {
                int was = confirmPressed;
                confirmPressed = CONFIRM_NONE;
                if (was != CONFIRM_NONE && confirmKeyAt(x, y) == was) {
                    Tile t = confirmTile;
                    boolean hold = confirmHold;
                    closeConfirm(was == CONFIRM_OK ? "yes" : "cancelled");
                    if (was == CONFIRM_OK) {
                        if (hold) doHold(t, true); else doTap(t, true);
                    }
                }
                invalidate();
            } else if (action == MotionEvent.ACTION_CANCEL) {
                confirmPressed = CONFIRM_NONE;
                invalidate();
            }
            return true;
        }

        /* The fly-out is modal: while one is open every touch is its. Then the strip icons. */
        boolean handleFaderTouch(int action, float x, float y) {
            Fader f = openFader;
            if (f != null) {
                if (action == MotionEvent.ACTION_DOWN) {
                    /* a dimmer's panels: 0 brightness, 1 kelvin, 2 presets (-1 none) */
                    int panel = openDimmer != null ? dimmerPanelAt(x, y) : -2;
                    if (panel == 2) {
                        swatchPressed = swatchIndex(x, y);
                        removeCallbacks(closeFader);
                        pressClick();
                        invalidate();
                        return true;
                    }
                    if (panel == 1) {
                        faderBefore = openCt.value;
                        removeCallbacks(closeFader);
                        haptics.tap();  /* grabbed: a tick, no click (the drag is live) */
                        openCt.drag(y);
                        faderChanged(openCt);
                        return true;
                    }
                    if (panel == 0 && Dimmer.onPower(f, x, y)) {
                        dimmerPowerPressed = true;  /* the lamp icon: on/off on release */
                        removeCallbacks(closeFader);
                        pressClick();
                        invalidate();
                    } else if (panel == 0 || (panel == -2 && f.contains(x, y))) {
                        faderBefore = f.value;
                        removeCallbacks(closeFader);
                        haptics.tap();  /* grabbed: a tick, no click (the drag is live) */
                        f.drag(y);
                        faderChanged(f);
                    } else {  /* outside: close, press nothing (also the icon that opened it) */
                        if (openDimmer != null) closeDimmer("tap outside");
                        openFader = null;
                        faderClosingTouch = true;
                        invalidate();
                    }
                    return true;
                }
                if (swatchPressed >= 0) {
                    if (action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_CANCEL) {
                        int i = swatchPressed;
                        swatchPressed = -1;
                        if (action == MotionEvent.ACTION_UP && openDimmer != null
                                && dimmerPanelAt(x, y) == 2 && swatchIndex(x, y) == i) {
                            dimmerPreset(openDimmer, i);
                        }
                        scheduleFaderClose();
                        invalidate();
                    }
                    return true;
                }
                if (dimmerPowerPressed) {
                    if (action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_CANCEL) {
                        dimmerPowerPressed = false;
                        if (action == MotionEvent.ACTION_UP && openDimmer != null
                                && Dimmer.onPower(f, x, y)) {
                            dimmerPower(openDimmer);
                        }
                        scheduleFaderClose();
                        invalidate();
                    }
                    return true;
                }
                Fader d = openCt != null && openCt.dragging ? openCt : f;
                if (d.dragging) {
                    if (action == MotionEvent.ACTION_MOVE) {
                        if (d.drag(y)) faderChanged(d);
                    } else if (action == MotionEvent.ACTION_UP) {
                        if (d.drag(y)) faderChanged(d);
                        d.release();
                        faderReleased(d);
                        scheduleFaderClose();
                    } else if (action == MotionEvent.ACTION_CANCEL) {
                        d.release();
                        d.value = faderBefore;
                        if (d == openCt && openDimmer != null) openDimmer.dim.temp.cancel();
                        else if (openDimmer != null) openDimmer.dim.cancel();
                        else faderChanged(d);
                        scheduleFaderClose();
                    }
                    invalidate();
                }
                return true;
            }
            if (faderClosingTouch) {
                if (action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_CANCEL) {
                    faderClosingTouch = false;
                }
                return true;
            }
            if (action == MotionEvent.ACTION_DOWN) {
                int i = stripIconAt(x, y);
                if (i >= 0) {
                    stripIconPressed = i;
                    invalidate();
                    return true;
                }
                return false;
            }
            if (stripIconPressed >= 0) {
                if (action == MotionEvent.ACTION_UP && stripIconAt(x, y) == stripIconPressed) {
                    pressClick();
                    openStripFader(stripIconPressed);
                }
                if (action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_CANCEL) {
                    stripIconPressed = -1;
                    invalidate();
                }
                return true;
            }
            return false;
        }

        /* ------------------------------------------------------------------ drawing */

        @Override
        protected void onDraw(Canvas canvas) {
            canvas.drawColor(layout != null && layout.background != null
                ? layout.background : Color.BLACK);
            float s = scale();
            canvas.save();
            canvas.scale(s, s);
            drawEmptyKeys(canvas);
            for (Tile t : visibleTiles()) drawTile(canvas, t);
            canvas.restore();
            drawTrafficLight(canvas);
            drawPower(canvas);
            drawStripIcons(canvas);
            if (voiceText != null && !(bannerVisible && bannerStatusText != null)) {
                drawBannerLine(canvas, voiceText, voiceAccent);
            } else if (powerText != null && !(bannerVisible && bannerStatusText != null)) {
                drawBannerLine(canvas, powerText, powerAccent);
            } else if (bannerVisible && (bannerStatusText != null || !recentNotifications.isEmpty())) {
                drawBanner(canvas);
            }
            if (openFader != null) {
                canvas.drawColor(FADER_SCRIM);
                drawFader(canvas, openFader);
                if (openCt != null) drawFader(canvas, openCt);
                if (swatchBox != null && openDimmer != null) drawSwatches(canvas, openDimmer);
            }
            if (openThermo != null && thermoBoxes != null) {
                canvas.drawColor(FADER_SCRIM);
                drawThermoPanels(canvas);
            }
            if (waiting()) drawWaiting(canvas);
            if (confirmTile != null) {
                canvas.drawColor(FADER_SCRIM);
                canvas.save();
                canvas.scale(s, s);
                drawConfirm(canvas);
                canvas.restore();
            }
            if (camera != null) drawCamera(canvas);
            if (appliedLevel == 0) canvas.drawColor(Color.BLACK); /* "off": nothing shows */
        }

        /* The banner's dot (dotPaint, already coloured) and text, in design units x u. */
        void drawBannerText(Canvas canvas, String text, float w, float u) {
            canvas.drawCircle(18 * u, (3 + BANNER_HEIGHT) / 2f * u, 4 * u, dotPaint);
            fitText(bannerTextPaint, text, (w - 44 * u) / u, 13, 10);
            bannerTextPaint.setTextSize(bannerTextPaint.getTextSize() * u);
            canvas.drawText(text, 30 * u, ((3 + BANNER_HEIGHT) / 2f + 4.5f) * u, bannerTextPaint);
        }

        void drawBannerLine(Canvas canvas, String text, int accent) {
            float w = getWidth();
            float u = scale();                     /* design units, like the light */
            rect.set(4 * u, 3 * u, w - 4 * u, BANNER_HEIGHT * u);
            canvas.drawRoundRect(rect, 8 * u, 8 * u, bannerPaint);
            dotPaint.setColor(accent);
            drawBannerText(canvas, text, w, u);
        }

        /* Unused slots are drawn as faint, flat keys so the grid
           reads as one panel (Stream Deck style). */
        void drawEmptyKeys(Canvas canvas) {
            facePaint.setShader(null);
            facePaint.setColor(EMPTY_KEY_COLOR);
            float r = KEY * 0.14f;
            for (int row = 0; row < rows; row++) {
                for (int col = 0; col < cols; col++) {
                    if (occupied(row, col)) continue;
                    rect.set(keyX(col), keyY(row), keyX(col) + KEY, keyY(row) + KEY);
                    canvas.drawRoundRect(rect, r, r, facePaint);
                }
            }
        }

        boolean occupied(int row, int col) {
            for (Tile t : visibleTiles()) if (t.row == row && t.col == col) return true;
            return false;
        }

        void drawTile(Canvas canvas, Tile t) {
            float x = keyX(t.col);
            float y = keyY(t.row);
            float cx = x + KEY / 2f;
            boolean pressed = t == pressedTile || t == pressedStat;
            boolean lit = t.active && t.kind == KIND_BUTTON;
            float r = KEY * 0.14f;

            canvas.save();
            if (pressed) canvas.scale(0.92f, 0.92f, cx, y + KEY / 2f); /* pressed: 92%, dimmed to 70% */

            /* Face: soft top-to-bottom gradient, lit keys in their own active colour. */
            int base = lit ? t.activeColor : t.color;
            int top = mix(base, Color.WHITE, lit ? 0.14f : 0.07f);
            int bottom = mix(base, Color.BLACK, 0.28f);
            if (pressed) { top = dim(top); bottom = dim(bottom); }
            facePaint.setColor(Color.WHITE);
            facePaint.setShader(new LinearGradient(0, y, 0, y + KEY, top, bottom,
                Shader.TileMode.CLAMP));
            rect.set(x, y, x + KEY, y + KEY);
            canvas.drawRoundRect(rect, r, r, facePaint);
            facePaint.setShader(null);

            /* Rim: a faint bevel highlight; lit keys get a glow-coloured rim instead. */
            int rimTop = lit ? withAlpha(t.activeIconColor, 0xC0) : 0x2EFFFFFF;
            int rimBottom = lit ? withAlpha(t.activeIconColor, 0x40) : 0x0AFFFFFF;
            rimPaint.setShader(new LinearGradient(0, y, 0, y + KEY, rimTop, rimBottom,
                Shader.TileMode.CLAMP));
            rect.set(x + 0.6f, y + 0.6f, x + KEY - 0.6f, y + KEY - 0.6f);
            canvas.drawRoundRect(rect, r, r, rimPaint);
            rimPaint.setShader(null);

            int iconTint = lit ? t.activeIconColor : t.iconColor;
            int glow = t.activeIconColor;  /* the LED */
            if (opensFlyout(t) && t.dim.known && t.dim.shownOn(SystemClock.uptimeMillis())) {
                /* a light with colour: its colour (temperature) tints the icon and the LED */
                int c = t.dim.tint(SystemClock.uptimeMillis());
                if (c != 0) iconTint = glow = c;
            }
            if (pressed) iconTint = dim(iconTint);

            if (t.isThermostat && t.clim != null && t.clim.known) {
                drawThermoFace(canvas, t, x, y, lit, pressed);
            } else if (t.kind == KIND_STAT) {
                /* A weather tile: the condition's icon, a bit larger, and today's high/low
                   in the label's place (each falls back to the layout's until the bridge
                   sends them). */
                boolean wx = t.isWeather;
                String icon = wx && t.wxIcon.length() > 0 && loadIcon(t.wxIcon) != null
                    ? t.wxIcon : t.icon;
                if (wx) drawIcon(canvas, icon, cx, y + WX_ICON_Y, WX_ICON, iconTint);
                else drawIcon(canvas, icon, cx, y + 17, 22, iconTint);
                String v = t.valueText != null ? t.valueText : "--";
                boolean fresh = light == LIGHT_GREEN && t.valueText != null;
                valuePaint.setColor(fresh ? Color.WHITE : STALE_COLOR);
                fitText(valuePaint, v, KEY - 10, 20, 11);
                canvas.drawText(v, cx, y + 49, valuePaint);
                labelPaint.setColor(LABEL_COLOR);
                canvas.drawText(wx && t.wxSub.length() > 0 ? t.wxSub : t.label, cx, y + 64,
                    labelPaint);
            } else {
                if (t.kind == KIND_STEP_UP || t.kind == KIND_STEP_DOWN) {
                    drawChevron(canvas, cx, y + 27, t.kind == KIND_STEP_UP, iconTint);
                } else if (t.kind == KIND_PICKER) {
                    /* Show the option that's actually on, in its own colour. */
                    Tile mode = activeOption(t);
                    drawIcon(canvas, mode != null ? mode.icon : t.icon, cx, y + 27, 32,
                        pressed ? dim(mode != null ? mode.activeIconColor : t.iconColor)
                                : (mode != null ? mode.activeIconColor : t.iconColor));
                } else {
                    drawIcon(canvas, t.icon, cx, y + 27, 32, iconTint);
                }
                labelPaint.setColor(lit ? Color.WHITE : BUTTON_LABEL_COLOR);
                String label = t.label;
                if (t.kind == KIND_PICKER) {
                    Tile mode = activeOption(t);
                    if (mode != null) label = t.label + " · " + mode.label;
                }
                fitText(labelPaint, label, KEY - 8, 11, 9);
                canvas.drawText(label, cx, y + 63, labelPaint);
                labelPaint.setTextSize(11);
                if (opensFlyout(t)) {
                    /* the brightness, small, top left (the lit LED is top right) */
                    long now = SystemClock.uptimeMillis();
                    if (t.dim.known && t.dim.shownOn(now)) {
                        pctPaint.setColor(lit ? t.activeIconColor : BUTTON_LABEL_COLOR);
                        canvas.drawText(t.dim.shown(now) + "%", x + 7, y + 15, pctPaint);
                    }
                }
            }

            /* Lit keys get a small status LED, top right. */
            if (lit) {
                dotPaint.setColor(withAlpha(glow, 0x55));
                canvas.drawCircle(x + KEY - 9, y + 9, 4.5f, dotPaint);
                dotPaint.setColor(glow);
                canvas.drawCircle(x + KEY - 9, y + 9, 2.5f, dotPaint);
            }
            if (t == debugHoldBar) {
                drawHoldBar(canvas, x, y, debugHoldPct / 100f, lit ? t.activeIconColor : t.iconColor);
            } else if (t == pressedTile) {
                float p = gesture.progress(SystemClock.uptimeMillis());
                if (p > 0) drawHoldBar(canvas, x, y, p, lit ? t.activeIconColor : t.iconColor);
            }
            canvas.restore();
        }

        /* ------------------------------------------------------------------ thermostats */

        /* A thermostat key (Thermostat.java) shows the room temperature, the setpoint and an
           action pill. A tap opens its pop-over, the dimmer's family (drawPanel, FADER_SCRIM,
           Dimmer.columns): key-column-wide panels over the grid -- the setpoint with its -/+
           over the key, then the HVAC modes, the fan modes and the presets. -/+ and every
           choice send a "climate" line; the bridge debounces the -/+ into one
           climate.set_temperature. A tap outside closes it, as does close_after s without a
           touch and a new layout. */
        void openThermostat(Tile t, String why) {
            if (openDimmer != null) closeDimmer("thermostat");
            if (openFader != null) openFader = null;
            openPicker = null;
            openThermo = t;
            thermoPressPanel = -1;
            placeThermo();
            touchThermo();
            Log.i("NavDeck", "thermostat " + t.id + " opened (" + why + ")");
            invalidate();
        }

        void closeThermostat(String why) {
            Tile t = openThermo;
            if (t == null) return;
            openThermo = null;
            thermoBoxes = null;
            thermoPressPanel = -1;
            removeCallbacks(closeThermoIdle);
            Log.i("NavDeck", "thermostat " + t.id + " closed (" + why + ")");
            invalidate();
        }

        void touchThermo() {
            removeCallbacks(closeThermoIdle);
            if (openThermo != null) postDelayed(closeThermoIdle, openThermo.closeAfterS * 1000L);
        }

        /* The panels, each a key column wide and as tall as the dimmer's: the setpoint over
           the key, the rest in the next columns (Dimmer.columns: right while they fit, then
           left). Again when HA's lists change (a "climate" line). */
        void placeThermo() {
            Tile t = openThermo;
            if (t == null) return;
            int[] kinds = Thermostat.panels(t.clim);
            int[] cs = Dimmer.columns(t.col, cols, kinds.length);
            float s = scale();
            float top = lightTop(), bottom = gridBottom();
            float[][] boxes = new float[cs.length][];
            for (int i = 0; i < cs.length; i++) {
                boxes[i] = new float[] { keyX(cs[i]) * s, top, (keyX(cs[i]) + KEY) * s, bottom };
            }
            thermoKinds = java.util.Arrays.copyOf(kinds, cs.length);
            thermoBoxes = boxes;
            if (thermoPressPanel >= boxes.length) thermoPressPanel = -1;
            invalidate();
        }

        /* Which panel (x, y) is on, or -1: an exact hit first, then with Fader.HIT's margin. */
        int thermoPanelAt(float x, float y) {
            float[][] bs = thermoBoxes;
            if (bs == null) return -1;
            for (int pass = 0; pass < 2; pass++) {
                float m = pass == 0 ? 0 : Fader.HIT * scale();
                for (int i = 0; i < bs.length; i++) {
                    float[] b = bs[i];
                    if (Fader.hit(x, y, b[0], b[1], b[2], b[3], m)) return i;
                }
            }
            return -1;
        }

        /* What on panel i a touch at y is: the setpoint's +1 / -1 / 0 (the number), else the
           choice's row (-1: none, e.g. the fan icon). */
        int thermoHit(int i, float y) {
            float u = scale();                     /* the rows are laid out in design units */
            float top = thermoBoxes[i][1] / u, bottom = thermoBoxes[i][3] / u;
            int kind = thermoKinds[i];
            if (kind == Thermostat.SETPOINT) return Thermostat.stepAt(top, bottom, y / u);
            int n = Thermostat.fit(top, bottom, kind,
                Thermostat.choices(openThermo.clim, kind).size());
            return Thermostat.rowAt(top, bottom, kind, n, y / u);
        }

        static boolean isPress(int kind, int hit) {
            return kind == Thermostat.SETPOINT ? hit != 0 : hit >= 0;
        }

        /* The pop-over is modal like the dimmer's: every touch is its; one outside closes it
           and presses nothing (faderClosingTouch swallows the rest of that touch). */
        boolean handleThermoTouch(int action, float x, float y) {
            if (openThermo == null || thermoBoxes == null) return false;
            if (action == MotionEvent.ACTION_DOWN) {
                int i = thermoPanelAt(x, y);
                if (i < 0) {
                    closeThermostat("tap outside");
                    faderClosingTouch = true;
                    return true;
                }
                int hit = thermoHit(i, y);
                touchThermo();
                if (!isPress(thermoKinds[i], hit)) return true;
                thermoPressPanel = i;
                thermoPressRow = hit;
                pressClick();
                invalidate();
                return true;
            }
            if (action == MotionEvent.ACTION_MOVE && thermoPressPanel >= 0) {
                int i = thermoPanelAt(x, y);
                if (i != thermoPressPanel || thermoHit(i, y) != thermoPressRow) {
                    thermoPressPanel = -1;   /* slid off: nothing happens, like a key */
                    invalidate();
                }
                return true;
            }
            if (action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_CANCEL) {
                int i = thermoPressPanel;
                thermoPressPanel = -1;
                if (action == MotionEvent.ACTION_UP && i >= 0) thermoAct(thermoKinds[i], thermoPressRow);
                touchThermo();
                invalidate();
            }
            return true;
        }

        /* A -/+ (dir) or a choice (row) of the open pop-over. */
        void thermoAct(int kind, int row) {
            Tile o = openThermo;
            if (o == null) return;
            Thermostat.Model m = o.clim;
            if (kind == Thermostat.SETPOINT) {
                double v = m.bump(row, SystemClock.uptimeMillis());
                if (!Double.isNaN(v)) {
                    bridge.sendLine(Thermostat.targetJson(o.id, v));
                    Log.i("NavDeck", "thermostat " + o.id + " set point " + v);
                }
                return;
            }
            List<Thermostat.Choice> cs = Thermostat.choices(m, kind);
            if (row < 0 || row >= cs.size()) return;
            String id = cs.get(row).id;
            String field = kind == Thermostat.MODES ? "hvac_mode"
                : kind == Thermostat.FANS ? "fan_mode" : "preset_mode";
            bridge.sendLine(Thermostat.choiceJson(o.id, field, id));
            Log.i("NavDeck", "thermostat " + o.id + " " + field + " " + id);
            /* shown at once; HA's next "climate" line confirms it */
            if (kind == Thermostat.MODES) {
                m.mode = id;
                o.activeColor = Thermostat.modeFill(id);
                o.activeIconColor = Thermostat.modeIconColor(id);
            } else if (kind == Thermostat.FANS) {
                m.fan = id;
            } else {
                m.preset = id;
            }
        }

        void drawThermoPanels(Canvas canvas) {
            float[][] bs = thermoBoxes;
            Thermostat.Model m = openThermo.clim;
            float u = scale();
            for (int i = 0; i < bs.length; i++) {
                float[] px = bs[i];
                drawPanel(canvas, px[0], px[1], px[2], px[3]);
                /* the contents in design units, like the keys: the GO 5000's sizes everywhere */
                float[] b = { px[0] / u, px[1] / u, px[2] / u, px[3] / u };
                int press = thermoPressPanel == i ? thermoPressRow : Integer.MIN_VALUE;
                canvas.save();
                canvas.scale(u, u);
                if (thermoKinds[i] == Thermostat.SETPOINT) drawSetpointPanel(canvas, b, m, press);
                else drawChoicePanel(canvas, b, thermoKinds[i], m, press);
                canvas.restore();
            }
        }

        /* The setpoint panel: the up chevron in the top third, the setpoint large in the
           middle with the room temperature above and the action pill below, the down chevron
           in the bottom third (HA's thermostat card, as a column). */
        void drawSetpointPanel(Canvas canvas, float[] b, Thermostat.Model m, int press) {
            float cx = (b[0] + b[2]) / 2f, w = b[2] - b[0];
            float third = (b[3] - b[1]) / 3f, mid = (b[1] + b[3]) / 2f;
            boolean fresh = light == LIGHT_GREEN && m.known && m.available;
            boolean can = m.canStep();
            int up = can ? Thermostat.UP_COLOR : STALE_COLOR;
            int down = can ? Thermostat.DOWN_COLOR : STALE_COLOR;
            drawChevron(canvas, cx, b[1] + third / 2f, true, press == 1 ? dim(up) : up);
            drawChevron(canvas, cx, b[3] - third / 2f, false, press == -1 ? dim(down) : down);
            String cur = m.available && !Double.isNaN(m.current)
                ? Thermostat.fmtCurrent(m.current) : "--";
            labelPaint.setColor(fresh ? LABEL_COLOR : STALE_COLOR);
            labelPaint.setTextSize(11);
            canvas.drawText(cur, cx, mid - 22, labelPaint);
            String tgt = thermoTargetText(m);
            valuePaint.setColor(fresh && can ? Color.WHITE : STALE_COLOR);
            fitText(valuePaint, tgt, w - 10, 26, 12);
            canvas.drawText(tgt, cx, mid + 9, valuePaint);
            if (m.available && m.actionLabel.length() > 0) {
                float pt = mid + 17, pb = pt + (Thermostat.PILL_BOTTOM - Thermostat.PILL_TOP);
                rect.set(b[0] + Thermostat.PILL_INSET, pt, b[2] - Thermostat.PILL_INSET, pb);
                float pr = (pb - pt) / 2f;
                dotPaint.setColor(Thermostat.actionColor(m.action));
                canvas.drawRoundRect(rect, pr, pr, dotPaint);
                labelPaint.setColor(Color.WHITE);
                fitText(labelPaint, m.actionLabel, w - 2 * Thermostat.PILL_INSET - 6, 10, 8);
                canvas.drawText(m.actionLabel, cx, pb - 4, labelPaint);
                labelPaint.setTextSize(11);
            }
        }

        String thermoTargetText(Thermostat.Model m) {
            if (!m.available) return "--";
            double tgt = m.shownTarget(SystemClock.uptimeMillis());
            if (!Double.isNaN(tgt)) return Thermostat.fmtTarget(tgt, m.step);
            if (!Double.isNaN(m.low) && !Double.isNaN(m.high)) {
                return Thermostat.fmtTarget(m.low, m.step) + "-" + Thermostat.fmtTarget(m.high, m.step);
            }
            return "--";
        }

        /* A choice panel: the modes as round icons (the active one in its colours, ringed like
           a dimmer's preset) with their name below, or the fan modes (under a fan icon) and
           the presets as pills, the active one filled. */
        void drawChoicePanel(Canvas canvas, float[] b, int kind, Thermostat.Model m, int press) {
            List<Thermostat.Choice> cs = Thermostat.choices(m, kind);
            int n = Thermostat.fit(b[1], b[3], kind, cs.size());
            String act = Thermostat.active(m, kind);
            float cx = (b[0] + b[2]) / 2f, w = b[2] - b[0];
            float rh = Thermostat.rowH(b[1], b[3], kind, n);
            if (kind == Thermostat.FANS) {
                drawIcon(canvas, "mode_fan", cx, b[1] + Thermostat.HEAD_H / 2f + 4, 18, ICON_COLOR);
            }
            for (int j = 0; j < n; j++) {
                Thermostat.Choice c = cs.get(j);
                float cy = Thermostat.rowCy(b[1], b[3], kind, n, j);
                boolean on = c.id.equals(act);
                boolean pr = press == j;
                if (kind == Thermostat.MODES) {
                    boolean named = rh >= 48;
                    float rr = Math.min(w / 2f - 16, (named ? rh - 22 : rh - 8) / 2f);
                    float ccy = named ? cy - 6 : cy;
                    if (on) {
                        dotPaint.setColor(Color.WHITE);
                        canvas.drawCircle(cx, ccy, rr + 3.5f, dotPaint);
                        dotPaint.setColor(mix(KEY_COLOR, Color.BLACK, 0.15f));
                        canvas.drawCircle(cx, ccy, rr + 1.5f, dotPaint);
                    }
                    int fill = on ? Thermostat.modeFill(c.id) : Thermostat.CHOICE_IDLE;
                    dotPaint.setColor(pr ? dim(fill) : fill);
                    canvas.drawCircle(cx, ccy, rr, dotPaint);
                    int ic = on ? Thermostat.modeIconColor(c.id) : ICON_COLOR;
                    drawIcon(canvas, Thermostat.modeIcon(c.id), cx, ccy, rr * 1.15f,
                        pr ? dim(ic) : ic);
                    if (named) {
                        labelPaint.setColor(on ? Color.WHITE : LABEL_COLOR);
                        fitText(labelPaint, c.label, w - 8, 10, 8);
                        canvas.drawText(c.label, cx, ccy + rr + 13, labelPaint);
                        labelPaint.setTextSize(11);
                    }
                } else {
                    float ph = Math.min(Thermostat.CHOICE_H, rh - 4);
                    rect.set(b[0] + 8, cy - ph / 2f, b[2] - 8, cy + ph / 2f);
                    int fill = on ? Thermostat.CHOICE_FILL : Thermostat.CHOICE_IDLE;
                    dotPaint.setColor(pr ? dim(fill) : fill);
                    canvas.drawRoundRect(rect, ph / 2f, ph / 2f, dotPaint);
                    labelPaint.setColor(on ? Color.WHITE : BUTTON_LABEL_COLOR);
                    fitText(labelPaint, c.label, w - 24, 12, 8);
                    canvas.drawText(c.label, cx, cy + 4, labelPaint);
                    labelPaint.setTextSize(11);
                }
            }
        }

        /* The thermostat key's face: the room temperature large, the setpoint small top-left
           while it runs, the action pill at the bottom. */
        void drawThermoFace(Canvas canvas, Tile o, float x, float y, boolean lit,
                            boolean pressed) {
            Thermostat.Model m = o.clim;
            float cx = x + KEY / 2f;
            boolean fresh = light == LIGHT_GREEN && m.known && m.available;
            String big = m.available && !Double.isNaN(m.current)
                ? Thermostat.fmtCurrent(m.current) : "--";
            String small = m.available && m.running() ? thermoTargetText(m) : null;
            int bigColor = fresh ? Color.WHITE : STALE_COLOR;
            if (pressed) bigColor = dim(bigColor);
            valuePaint.setColor(bigColor);
            fitText(valuePaint, big, KEY - 10, 22, 11);
            canvas.drawText(big, cx, y + 40, valuePaint);
            if (small != null) {
                pctPaint.setColor(lit ? Thermostat.modeIconColor(m.mode) : BUTTON_LABEL_COLOR);
                canvas.drawText(small, x + 7, y + 15, pctPaint);
            }
            if (m.available && m.actionLabel.length() > 0) {
                rect.set(x + Thermostat.PILL_INSET, y + Thermostat.PILL_TOP,
                    x + KEY - Thermostat.PILL_INSET, y + Thermostat.PILL_BOTTOM);
                float pr = (Thermostat.PILL_BOTTOM - Thermostat.PILL_TOP) / 2f;
                dotPaint.setColor(Thermostat.actionColor(m.action));
                canvas.drawRoundRect(rect, pr, pr, dotPaint);
                labelPaint.setColor(Color.WHITE);
                fitText(labelPaint, m.actionLabel, KEY - 2 * Thermostat.PILL_INSET - 6, 10, 8);
                canvas.drawText(m.actionLabel, cx, y + Thermostat.PILL_BOTTOM - 4, labelPaint);
                labelPaint.setTextSize(11);
            }
        }

        /* ------------------------------------------------------------------ waiting for the PC */

        /* Whenever no bridge is linked the deck shows the last layout under a scrim with one
           panel: a monitor and "Waiting for PC" (a dot pulses). From the app's start that is
           at once (a booting deck doesn't look broken); after a drop it waits DROP_GRACE_MS,
           so a quick relink (the PC app restarting) doesn't flash it. Touches do nothing
           while the link is down, grace included: nothing could reach Home Assistant. */
        boolean everLinked = false;
        long linkLostAt = 0;                /* uptime of the last drop */
        long debugWaitingUntil = 0;         /* WAITING_SHOW: shown until then (looks only) */
        static final long WAIT_FRAME_MS = 500;
        static final long DROP_GRACE_MS = 3000;

        boolean waiting() {
            if (SystemClock.uptimeMillis() < debugWaitingUntil) return true;
            if (bridge.isConnected()) return false;
            return !everLinked || SystemClock.uptimeMillis() - linkLostAt >= DROP_GRACE_MS;
        }

        boolean handleWaitingTouch(int action) {
            return waiting() || !bridge.isConnected();
        }

        final Runnable waitTick = new Runnable() {
            public void run() { if (waiting()) invalidate(); }
        };

        void drawWaiting(Canvas canvas) {
            canvas.drawColor(FADER_SCRIM);
            float s = scale();
            float l = keyX(1) * s, r = (keyX(cols - 2) + KEY) * s;
            float t = keyY(rows / 2) * s, b = (keyY(rows / 2) + KEY) * s;
            if (cols < 3) { l = keyX(0) * s; r = (keyX(cols - 1) + KEY) * s; }
            drawPanel(canvas, l, t, r, b);
            canvas.save();                         /* the contents in design units */
            canvas.scale(s, s);
            l /= s; t /= s; r /= s; b /= s;
            String text = tr("waiting_pc");
            labelPaint.setTextSize(15);
            float tw = labelPaint.measureText(text);
            float gw = 34, gap = 12;
            float x0 = (l + r) / 2f - (gw + gap + tw) / 2f;
            float cy = (t + b) / 2f;
            /* the monitor: a screen, its stand and foot */
            int phase = (int) ((SystemClock.uptimeMillis() / WAIT_FRAME_MS) % 2);
            glyphPaint.setColor(ICON_COLOR);
            glyphPaint.setStrokeWidth(2.5f);
            rect.set(x0, cy - 14, x0 + gw, cy + 8);
            canvas.drawRoundRect(rect, 3, 3, glyphPaint);
            canvas.drawLine(x0 + gw / 2f, cy + 8, x0 + gw / 2f, cy + 13, glyphPaint);
            canvas.drawLine(x0 + gw / 2f - 7, cy + 14, x0 + gw / 2f + 7, cy + 14, glyphPaint);
            glyphPaint.setStrokeWidth(4.5f);
            dotPaint.setColor(phase == 0 ? 0xFFFFC94D : mix(0xFFFFC94D, Color.BLACK, 0.6f));
            canvas.drawCircle(x0 + gw / 2f, cy - 3, 3.5f, dotPaint);
            labelPaint.setColor(BUTTON_LABEL_COLOR);
            canvas.drawText(text, x0 + gw + gap + tw / 2f, cy + 5, labelPaint);
            labelPaint.setTextSize(11);
            canvas.restore();
            removeCallbacks(waitTick);
            postDelayed(waitTick, WAIT_FRAME_MS);
        }

        /* Debug broadcasts (see setupVoice): open/close the pop-over for screenshots. Nothing
           here presses a key or talks to HA. */
        boolean handleThermoDebug(Intent intent) {
            String a = intent.getAction();
            if ("com.navdeck.THERMO_OPEN".equals(a)) {
                Tile t = byId.get(intent.getStringExtra("id"));
                if (t == null || !t.isThermostat) {
                    Log.w("NavDeck", "debug: no thermostat " + intent.getStringExtra("id"));
                } else {
                    openThermostat(t, "debug");
                }
                return true;
            }
            if ("com.navdeck.THERMO_CLOSE".equals(a)) {
                closeThermostat("debug");
                return true;
            }
            return false;
        }

        /* A hold under way: a thin bar along the key's bottom edge fills in 0.5 s. */
        void drawHoldBar(Canvas canvas, float x, float y, float p, int color) {
            float left = x + 10, right = x + KEY - 10, top = y + KEY - 5, bottom = y + KEY - 2.5f;
            dotPaint.setColor(HOLD_TRACK);
            rect.set(left, top, right, bottom);
            canvas.drawRoundRect(rect, 1.25f, 1.25f, dotPaint);
            dotPaint.setColor(color);
            rect.set(left, top, left + (right - left) * p, bottom);
            canvas.drawRoundRect(rect, 1.25f, 1.25f, dotPaint);
        }

        /* The confirm overlay's keys (design units; see openConfirm). */
        void drawConfirm(Canvas canvas) {
            Tile t = confirmTile;
            int[] c = confirmCells;
            int row = c[0];
            if (c[1] >= 0) {
                boolean lit = t.active && t.kind == KIND_BUTTON;
                drawPlainKey(canvas, row, c[1], lit ? t.activeColor : t.color, false);
                float cx = keyX(c[1]) + KEY / 2f, cy = keyY(row) + KEY / 2f;
                int tint = lit ? t.activeIconColor : t.iconColor;
                if (t.kind == KIND_STEP_UP || t.kind == KIND_STEP_DOWN) {
                    drawChevron(canvas, cx, cy, t.kind == KIND_STEP_UP, tint);
                } else {
                    drawIcon(canvas, t.icon, cx, cy, 32, tint);
                }
            }
            if (c[2] >= 0) {
                boolean p = confirmPressed == CONFIRM_CANCEL;
                drawPlainKey(canvas, row, c[2], KEY_COLOR, p);
                drawCross(canvas, keyX(c[2]) + KEY / 2f, keyY(row) + KEY / 2f,
                    p ? dim(ICON_COLOR) : ICON_COLOR);
            }
            boolean p = confirmPressed == CONFIRM_OK;
            drawPlainKey(canvas, row, c[3], CONFIRM_OK_COLOR, p);
            drawCheck(canvas, keyX(c[3]) + KEY / 2f, keyY(row) + KEY / 2f,
                p ? dim(CONFIRM_OK_ICON) : CONFIRM_OK_ICON);
        }

        /* A key face like drawTile's, without content. */
        void drawPlainKey(Canvas canvas, int row, int col, int base, boolean pressed) {
            float x = keyX(col), y = keyY(row), r = KEY * 0.14f;
            canvas.save();
            if (pressed) canvas.scale(0.92f, 0.92f, x + KEY / 2f, y + KEY / 2f);
            int top = mix(base, Color.WHITE, 0.07f);
            int bottom = mix(base, Color.BLACK, 0.28f);
            if (pressed) { top = dim(top); bottom = dim(bottom); }
            facePaint.setColor(Color.WHITE);
            facePaint.setShader(new LinearGradient(0, y, 0, y + KEY, top, bottom,
                Shader.TileMode.CLAMP));
            rect.set(x, y, x + KEY, y + KEY);
            canvas.drawRoundRect(rect, r, r, facePaint);
            facePaint.setShader(null);
            rimPaint.setShader(new LinearGradient(0, y, 0, y + KEY, 0x2EFFFFFF, 0x0AFFFFFF,
                Shader.TileMode.CLAMP));
            rect.set(x + 0.6f, y + 0.6f, x + KEY - 0.6f, y + KEY - 0.6f);
            canvas.drawRoundRect(rect, r, r, rimPaint);
            rimPaint.setShader(null);
            canvas.restore();
        }

        /* Cancel: a cross; confirm: a tick. Stroked like drawChevron, no text. */
        void drawCross(Canvas canvas, float cx, float cy, int color) {
            glyphPaint.setColor(color);
            float h = 11;
            canvas.drawLine(cx - h, cy - h, cx + h, cy + h, glyphPaint);
            canvas.drawLine(cx - h, cy + h, cx + h, cy - h, glyphPaint);
        }

        void drawCheck(Canvas canvas, float cx, float cy, int color) {
            glyphPaint.setColor(color);
            path.reset();
            path.moveTo(cx - 13, cy + 1);
            path.lineTo(cx - 4, cy + 10);
            path.lineTo(cx + 14, cy - 9);
            canvas.drawPath(path, glyphPaint);
        }

        /* ------------------------------------------------------------------ dimmers */

        /* A dimmer key opens the shared fly-out fader (Fader.java) over its own column, the
           one the speaker and the sun open: the % on top, the pill in the lamp's colour, the
           lamp's icon at the bottom, which switches the light on/off. Unless HA said the light
           can't dim: then the key is a plain toggle (press/release to the bridge, which maps it
           to light.toggle). Dimmer.java holds the light-specific state. */
        static boolean opensFlyout(Tile t) {
            return t.isDimmer && t.dim != null && t.dim.dimmable;
        }

        void openDimmer(Tile t, String why) {
            if (openDimmer != null) closeDimmer("another dimmer");
            if (openThermo != null) closeThermostat("dimmer");
            openPicker = null;
            float s = scale();
            Fader f = new Fader(Dimmer.KIND, t.icon, t.fillColor, 0f, 0f);
            f.at(keyX(t.col) * s, lightTop(), (keyX(t.col) + KEY) * s, gridBottom());
            f.scale = s;
            openFader = f;
            openDimmer = t;
            placeDimmerPanels(t);
            syncDimmerFader(f, t);
            Log.i("NavDeck", "dimmer " + t.id + " opened (" + why + ")");
            scheduleFaderClose();
            invalidate();
        }

        void closeDimmer(String why) {
            Tile t = openDimmer;
            if (t == null) return;
            Fader f = openFader;
            if (t.dim.dragging && f != null) {  /* closed mid-drag: the value still goes */
                f.release();
                faderReleased(f);
            }
            if (openCt != null && openCt.dragging) {
                openCt.release();
                faderReleased(openCt);
            }
            openDimmer = null;
            openFader = null;
            openCt = null;
            swatchBox = null;
            swatchPressed = -1;
            dimmerPowerPressed = false;
            removeCallbacks(closeFader);
            Log.i("NavDeck", "dimmer " + t.id + " closed (" + why + ")");
            invalidate();
        }

        /* What the fader shows comes from the light (unless the finger is on it). */
        void syncDimmerFader(Fader f, Tile t) {
            long now = SystemClock.uptimeMillis();
            Dimmer.Model d = t.dim;
            if (!f.dragging) f.value = Fader.fromPercent(d.shown(now));
            boolean on = d.known && d.available && d.shownOn(now);
            f.iconLit = on;
            f.text = !d.known || !d.available ? "--" : on ? null : tr("dimmer_off");
            /* the pill in the light's colour, as HA's tile does (unless the layout chose one) */
            int c = on ? d.tint(now) : 0;
            f.accent = t.fillSet || c == 0 ? t.fillColor : c;
        }

        /* The kelvin fader: the finger's kelvin, else HA's; "--" when the light isn't in
           colour-temperature mode (off, or showing a colour). */
        void syncCtFader(Fader ct, Tile t) {
            Dimmer.Look l = t.dim.look;
            int k = t.dim.shownKelvin(SystemClock.uptimeMillis());
            if (!ct.dragging && k > 0) ct.value = Dimmer.kelvinValue(k, l.kmin, l.kmax);
            if (ct.dragging) k = Dimmer.kelvinAt(ct.value, l.kmin, l.kmax);
            ct.blank = k <= 0;
            ct.text = k > 0 ? k + "K" : "--";
        }

        /* The colour presets of a dimmer's light, or null (no colour, or colors = []). */
        static int[] presets(Tile t) {
            return t.dim != null && t.dim.look.color && t.colors != null && t.colors.length > 0
                ? t.colors : null;
        }

        /* How many panels its fly-out has: brightness, + kelvin, + presets. */
        static int dimmerPanels(Tile t) {
            if (t.dim == null) return 1;
            return 1 + (t.dim.look.hasCt() ? 1 : 0) + (presets(t) != null ? 1 : 0);
        }

        /* The open dimmer's panels, each a key column wide and as tall as the fly-out: the
           brightness fader over its key, then the kelvin fader and the presets in the next
           columns (Dimmer.columns: right while they fit, then left). */
        void placeDimmerPanels(Tile t) {
            float s = scale();
            float top = lightTop(), bottom = gridBottom();
            int[] cs = Dimmer.columns(t.col, cols, dimmerPanels(t));
            openFader.at(keyX(cs[0]) * s, top, (keyX(cs[0]) + KEY) * s, bottom);
            openCt = null;
            swatchBox = null;
            int i = 1;
            Dimmer.Look l = t.dim.look;
            if (l.hasCt() && i < cs.length) {
                Fader ct = new Fader(Dimmer.CT_KIND, null, Color.WHITE, 0f, 0f);
                ct.gradient = Dimmer.kelvinGradient(l.kmin, l.kmax);
                ct.at(keyX(cs[i]) * s, top, (keyX(cs[i]) + KEY) * s, bottom);
                ct.scale = s;
                openCt = ct;
                i++;
            }
            if (presets(t) != null && i < cs.length) {
                swatchBox = new float[] { keyX(cs[i]) * s, top, (keyX(cs[i]) + KEY) * s, bottom };
            }
            invalidate();
        }

        /* Which of the open dimmer's panels (x, y) is on: 0 brightness, 1 kelvin, 2 presets,
           -1 none. An exact hit first, then with Fader.HIT's margin (columns are close). */
        int dimmerPanelAt(float x, float y) {
            for (int pass = 0; pass < 2; pass++) {
                float m = pass == 0 ? 0 : Fader.HIT * scale();
                Fader f = openFader;
                if (f != null && Fader.hit(x, y, f.left, f.top, f.right, f.bottom, m)) return 0;
                Fader c = openCt;
                if (c != null && Fader.hit(x, y, c.left, c.top, c.right, c.bottom, m)) return 1;
                float[] b = swatchBox;
                if (b != null && Fader.hit(x, y, b[0], b[1], b[2], b[3], m)) return 2;
            }
            return -1;
        }

        int swatchIndex(float x, float y) {
            float[] b = swatchBox;
            int[] p = openDimmer != null ? presets(openDimmer) : null;
            if (b == null || p == null) return -1;
            return Dimmer.swatchAt(b[0], b[1], b[2], b[3], p.length, x, y);
        }

        /* A preset tapped: that colour now (the key and pill follow at once; HA's next state
           confirms it), and no pending kelvin. */
        void dimmerPreset(Tile t, int i) {
            int[] p = presets(t);
            if (p == null || i < 0 || i >= p.length) return;
            t.dim.temp.cancel();
            t.dim.look.rgb = p[i];
            t.dim.look.kelvin = -1;
            bridge.sendLine(Dimmer.rgbJson(t.id, p[i]));
            Log.i("NavDeck", "dimmer " + t.id + " colour " + Dimmer.hex(p[i]));
            invalidate();
        }

        void dimmerPower(Tile t) {
            boolean on = t.dim.togglePower(SystemClock.uptimeMillis());
            bridge.sendLine(Dimmer.powerJson(t.id, on));
            Log.i("NavDeck", "dimmer " + t.id + " switched " + (on ? "on" : "off"));
            invalidate();
        }

        /* Debug broadcasts (see setupVoice): drive the fly-out without touching the screen. */
        /* CONFIRM_SHOW (see the debug receiver): looks only, never a bridge line. */
        boolean handleConfirmDebug(Intent intent) {
            if (!"com.navdeck.CONFIRM_SHOW".equals(intent.getAction())) return false;
            final Tile t = byId.get(intent.getStringExtra("id"));
            if (t == null || !t.isButton()) {
                Log.w("NavDeck", "debug: no key " + intent.getStringExtra("id"));
                return true;
            }
            int bar = intent.getIntExtra("hold_bar", -1);
            if (bar < 0) {
                openConfirm(t, intent.getBooleanExtra("hold", false));
                return true;
            }
            debugHoldBar = t;
            debugHoldPct = Math.max(1, Math.min(100, bar));
            invalidate();
            postDelayed(new Runnable() {
                public void run() {
                    debugHoldBar = null;
                    invalidate();
                }
            }, 2000);
            return true;
        }

        Tile debugHoldBar;   /* CONFIRM_SHOW hold_bar: drawn as if held, nothing sent */
        int debugHoldPct;

        boolean handleDimmerDebug(Intent intent) {
            String a = intent.getAction();
            if ("com.navdeck.DIMMER_OPEN".equals(a)) {
                Tile t = byId.get(intent.getStringExtra("id"));
                if (t == null || !t.isDimmer) {
                    Log.w("NavDeck", "debug: no dimmer " + intent.getStringExtra("id"));
                } else {
                    openDimmer(t, "debug");
                }
                return true;
            }
            if ("com.navdeck.DIMMER_DRAG".equals(a)) {
                Fader f = openFader;
                if (openDimmer == null || f == null) {
                    Log.w("NavDeck", "debug: no dimmer fly-out open");
                    return true;
                }
                int level = Fader.clamp(intent.getIntExtra("level", 50));
                /* the finger's y for that level, so it takes the touch path exactly */
                f.drag(f.trackBottom() - (f.trackBottom() - f.trackTop()) * level / 100f);
                faderChanged(f);
                if (intent.getBooleanExtra("final", false)) {
                    f.release();
                    faderReleased(f);
                }
                scheduleFaderClose();
                invalidate();
                return true;
            }
            if ("com.navdeck.DIMMER_CLOSE".equals(a)) {
                closeDimmer("debug");
                return true;
            }
            return false;
        }

        Tile activeOption(Tile picker) {
            for (Tile m : picker.options) if (m.active) return m;
            return null;
        }

        void drawIcon(Canvas canvas, String name, float cx, float cy, float size, int color) {
            Bitmap b = loadIcon(name);
            if (b == null) return;
            iconPaint.setColorFilter(new PorterDuffColorFilter(color, PorterDuff.Mode.SRC_IN));
            rect.set(cx - size / 2f, cy - size / 2f, cx + size / 2f, cy + size / 2f);
            canvas.drawBitmap(b, null, rect, iconPaint);
        }

        void drawChevron(Canvas canvas, float cx, float cy, boolean up, int color) {
            glyphPaint.setColor(color);
            float w = 12, h = 12;
            float dir = up ? 1 : -1;   /* up: apex on top; down: apex at the bottom */
            path.reset();
            path.moveTo(cx - w, cy + dir * h / 2f);
            path.lineTo(cx, cy - dir * h / 2f);
            path.lineTo(cx + w, cy + dir * h / 2f);
            canvas.drawPath(path, glyphPaint);
        }

        /* Shrinks the paint's text size (from max down to min) until text fits in width. */
        static void fitText(Paint p, String text, float width, float max, float min) {
            float size = max;
            p.setTextSize(size);
            while (size > min && p.measureText(text) > width) {
                size -= 1;
                p.setTextSize(size);
            }
        }

        void drawTrafficLight(Canvas canvas) {
            float cx = lightCx();
            float u = scale();                     /* design units, like the keys */
            float cy = lightTop() + LIGHT_H / 2f * u;
            float r = LAMP_R * u;
            float s = lightPressed ? 0.92f : 1f;
            int c = LAMP_COLORS[light];
            canvas.save();
            canvas.scale(s, s, cx, cy);
            /* halo */
            lampPaint.setShader(new RadialGradient(cx, cy, r * 2.1f,
                withAlpha(c, 0x80), withAlpha(c, 0x00), Shader.TileMode.CLAMP));
            canvas.drawCircle(cx, cy, r * 2.1f, lampPaint);
            /* lens: hot centre, offset up-left like a real lamp */
            lampPaint.setShader(new RadialGradient(cx - 2f * u, cy - 2f * u, r * 1.3f,
                mix(c, Color.WHITE, 0.55f), c, Shader.TileMode.CLAMP));
            canvas.drawCircle(cx, cy, r, lampPaint);
            lampPaint.setShader(null);
            canvas.restore();
        }

        /* Speaker and sun under the light, each with its level in small print. */
        void drawStripIcons(Canvas canvas) {
            float cx = lightCx();
            float u = scale();                     /* design units, like the keys */
            int[] levels = { sounds.volume(), backlight.bright };
            int[] accents = { VOLUME_ACCENT, BRIGHT_ACCENT };
            for (int i = 0; i < STRIP_KINDS.length; i++) {
                float cy = stripIconCy(i);
                boolean open = openFader != null && STRIP_KINDS[i].equals(openFader.kind);
                int color = open ? accents[i] : ICON_COLOR;
                if (stripIconPressed == i) color = dim(color);
                drawIcon(canvas, STRIP_ICONS[i], cx, cy - 6 * u, STRIP_ICON * u, color);
                labelPaint.setColor(LABEL_COLOR);
                labelPaint.setTextSize(9 * u);
                canvas.drawText(String.valueOf(levels[i]), cx, cy + 17 * u, labelPaint);
                labelPaint.setTextSize(11);
            }
        }

        /* A fly-out fader (Fader.java): a key-style panel, a pill filled from the bottom, the
           value on top and the icon at the bottom. Design units x f.scale, like the light. */
        void drawFader(Canvas canvas, Fader f) {
            if (openDimmer != null && Dimmer.KIND.equals(f.kind)) syncDimmerFader(f, openDimmer);
            if (openDimmer != null && Dimmer.CT_KIND.equals(f.kind)) syncCtFader(f, openDimmer);
            float cx = (f.left + f.right) / 2f;
            float u = f.scale;
            drawPanel(canvas, f.left, f.top, f.right, f.bottom);
            float r = (Fader.TRACK_W / 2f - 3) * u;
            float th = Fader.THUMB_H * u;
            rect.set(f.trackLeft(), f.trackTop(), f.trackRight(), f.trackBottom());
            if (f.gradient != null) {
                /* the whole track in colour (kelvin: warm at the bottom), a thumb at the value */
                dotPaint.setColor(Color.WHITE);
                dotPaint.setShader(new LinearGradient(0, f.trackBottom(), 0, f.trackTop(),
                    f.gradient, null, Shader.TileMode.CLAMP));
                canvas.drawRoundRect(rect, r, r, dotPaint);
                dotPaint.setShader(null);
                if (!f.blank) {
                    float ty = Math.max(f.trackTop() + th / 2f,
                        Math.min(f.trackBottom() - th / 2f, f.fillTop()));
                    dotPaint.setColor(0x99000000);
                    rect.set(f.trackLeft() - 4 * u, ty - th / 2f - 1.5f * u,
                        f.trackRight() + 4 * u, ty + th / 2f + 1.5f * u);
                    canvas.drawRoundRect(rect, 4 * u, 4 * u, dotPaint);
                    dotPaint.setColor(f.dragging ? Color.WHITE : 0xFFE8E8E8);
                    rect.set(f.trackLeft() - 3 * u, ty - th / 2f,
                        f.trackRight() + 3 * u, ty + th / 2f);
                    canvas.drawRoundRect(rect, 3 * u, 3 * u, dotPaint);
                }
            } else {
                dotPaint.setColor(FADER_TRACK);
                canvas.drawRoundRect(rect, r, r, dotPaint);
            }
            float ft = f.fillTop();
            if (f.gradient == null && !f.blank && f.trackBottom() - ft >= 1) {
                dotPaint.setColor(f.dragging ? f.accent : mix(f.accent, Color.BLACK, 0.15f));
                float fr = Math.min(r, (f.trackBottom() - ft) / 2f);
                rect.set(f.trackLeft(), ft, f.trackRight(), f.trackBottom());
                canvas.drawRoundRect(rect, fr, fr, dotPaint);
            }
            valuePaint.setColor(Color.WHITE);
            valuePaint.setTextSize(15 * u);
            canvas.drawText(f.text != null ? f.text : f.percent() + "%", cx, f.top + 18 * u,
                valuePaint);
            int iconTint = f.dragging || f.iconLit ? f.accent : ICON_COLOR;
            if (dimmerPowerPressed && openDimmer != null) iconTint = dim(iconTint);
            if (f.icon != null) drawIcon(canvas, f.icon, cx, f.bottom - Fader.ICON_H / 2f * u,
                20 * u, iconTint);
        }

        /* A fly-out panel: the key look (soft gradient, faint rim), rounder. */
        void drawPanel(Canvas canvas, float l, float t, float r, float b) {
            facePaint.setColor(Color.WHITE);
            facePaint.setShader(new LinearGradient(0, t, 0, b,
                mix(KEY_COLOR, Color.WHITE, 0.07f), mix(KEY_COLOR, Color.BLACK, 0.28f),
                Shader.TileMode.CLAMP));
            rect.set(l, t, r, b);
            float pr = Fader.RADIUS * scale();
            canvas.drawRoundRect(rect, pr, pr, facePaint);
            facePaint.setShader(null);
            rimPaint.setColor(0x2EFFFFFF);
            rect.inset(0.6f, 0.6f);
            canvas.drawRoundRect(rect, pr, pr, rimPaint);
        }

        /* A colour light's presets: a column of swatches, the light's colour ringed. */
        void drawSwatches(Canvas canvas, Tile t) {
            float[] b = swatchBox;
            int[] p = presets(t);
            if (b == null || p == null) return;
            drawPanel(canvas, b[0], b[1], b[2], b[3]);
            long now = SystemClock.uptimeMillis();
            int sel = t.dim.shownOn(now) && t.dim.shownKelvin(now) <= 0
                ? Dimmer.presetFor(t.dim.look.rgb, p) : -1;
            float cx = (b[0] + b[2]) / 2f;
            float rr = Dimmer.swatchR(b[0], b[1], b[2], b[3], p.length);
            for (int i = 0; i < p.length; i++) {
                float cy = Dimmer.swatchCy(b[1], b[3], p.length, i);
                if (i == sel) {
                    dotPaint.setColor(Color.WHITE);
                    canvas.drawCircle(cx, cy, rr + 3.5f, dotPaint);
                    dotPaint.setColor(mix(KEY_COLOR, Color.BLACK, 0.15f));
                    canvas.drawCircle(cx, cy, rr + 1.5f, dotPaint);
                }
                dotPaint.setColor(i == swatchPressed ? dim(p[i]) : p[i]);
                canvas.drawCircle(cx, cy, rr, dotPaint);
            }
        }

        void drawBanner(Canvas canvas) {
            float w = getWidth();
            float u = scale();                     /* design units, like the light */
            rect.set(4 * u, 3 * u, w - 4 * u, BANNER_HEIGHT * u);
            canvas.drawRoundRect(rect, 8 * u, 8 * u, bannerPaint);
            String text;
            int accent;
            if (bannerStatusText != null) {
                text = bannerStatusText;
                accent = LAMP_COLORS[light];
            } else {
                text = recentNotifications.get(notificationIndex);
                accent = 0xFF6CB6FF;
            }
            dotPaint.setColor(accent);
            drawBannerText(canvas, text, w, u);
        }

        /* ------------------------------------------------------------------ colour math */

        static int dim(int color) {
            /* same press-dim math as the native deck's gfx.c: 70% brightness per channel */
            int a = (color >> 24) & 0xFF;
            int r = (int) (((color >> 16) & 0xFF) * 0.70f);
            int g = (int) (((color >> 8) & 0xFF) * 0.70f);
            int b = (int) ((color & 0xFF) * 0.70f);
            return (a << 24) | (r << 16) | (g << 8) | b;
        }

        /* Linear blend of a towards b by f (0..1); keeps a's alpha. */
        static int mix(int a, int b, float f) {
            int r = (int) (Color.red(a) + (Color.red(b) - Color.red(a)) * f);
            int g = (int) (Color.green(a) + (Color.green(b) - Color.green(a)) * f);
            int bl = (int) (Color.blue(a) + (Color.blue(b) - Color.blue(a)) * f);
            return Color.argb(Color.alpha(a), r, g, bl);
        }

        static int withAlpha(int color, int alpha) {
            return (color & 0x00FFFFFF) | (alpha << 24);
        }
    }
}
