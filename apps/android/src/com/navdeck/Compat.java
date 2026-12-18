package com.navdeck;

import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Build;
import android.speech.tts.TextToSpeech;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;

/* The only place that calls Android APIs newer than the app's minSdk (10, the HTC Desire Z's
   2.3.3). Every call is behind a Build.VERSION.SDK_INT check, and they all live in this one
   class so the API-10 audit is easy: compiling the app against android-2.3.3.jar must fail in
   this file only (apps/android/README.md "Android 2.3 (API 10)").

   The newer calls themselves sit in the nested class Ics, which Android 2.3 never loads (so
   its verifier doesn't log "VFY: unable to resolve" for them).

   On the TomTom GO 5000 (API 15) every branch takes the newer path, exactly as before.
   Behaviour that differs by device *kind* rather than API level goes through DeviceInfo. */
final class Compat {
    private Compat() { }

    static final int ICE_CREAM_SANDWICH = 14;

    static final int KITKAT = 19;

    /* Hide the navigation bar / dim the status bar. API 19+ (any phone or tablet from
       Android 4.4 on): immersive sticky, so the navigation bar stays hidden while the deck is
       touched (a swipe from the edge shows it for a moment, then it hides again) and the deck
       is laid out over the full screen. API 14-18 (the TomTom GO 5000, API 15): hide the
       navigation bar and dim the status bar, as before; there the bar comes back at the first
       touch, which a PND without one never notices. API 10 has neither: the activity's
       FLAG_FULLSCREEN already hides the status bar there. Called again whenever the window
       gets focus. */
    static void hideSystemUi(View v) {
        if (Build.VERSION.SDK_INT >= KITKAT) Ics.immersiveSticky(v);
        else if (Build.VERSION.SDK_INT >= ICE_CREAM_SANDWICH) Ics.hideSystemUi(v);
    }

    /* TextToSpeech with a named engine (API 14); older Androids get the default engine. */
    static TextToSpeech textToSpeech(Context context, TextToSpeech.OnInitListener l,
                                     String engine) {
        if (Build.VERSION.SDK_INT >= ICE_CREAM_SANDWICH) {
            return Ics.textToSpeech(context, l, engine);
        }
        return new TextToSpeech(context, l);
    }

    /* The device the deck runs on (DeviceInfo): Build fields plus "is TomTom's navigation app
       installed", which marks a TomTom PND. */
    static DeviceInfo deviceInfo(Context context) {
        boolean navapp;
        try {
            context.getPackageManager().getPackageInfo(DeviceInfo.TOMTOM_NAVAPP, 0);
            navapp = true;
        } catch (PackageManager.NameNotFoundException e) {
            navapp = false;
        } catch (RuntimeException e) {
            navapp = false;
        }
        return new DeviceInfo(Build.MANUFACTURER, Build.MODEL, Build.VERSION.SDK_INT, navapp);
    }

    /* A phone or tablet deck (the Desire Z, any device but a TomTom PND) has a lock screen and
       a short screen timeout, so after a reboot the deck would sit behind the keyguard and then
       go dark. Show over the keyguard, dismiss a non-secure one, switch the screen on at start
       and keep it on while the deck is in front (the deck's own backlight dimming still works:
       it uses the window brightness, never 0). A TomTom PND has no keyguard and its own sleep
       button, so it keeps exactly its old flags: this does nothing there. All four flags exist
       since API 5. */
    static void phoneWindowFlags(Window w, DeviceInfo device) {
        if (!device.phoneWindow()) return;
        w.addFlags(WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
            | WindowManager.LayoutParams.FLAG_DISMISS_KEYGUARD
            | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
            | WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
    }

    static final int HONEYCOMB = 11;

    /* The camera overlay's frames (CameraStream): API 11+ decodes into the previous frame's
       bitmap (inBitmap; same size, which the bridge guarantees), API 10 gets a new bitmap per
       frame. A reuse the decoder refuses falls back to a fresh bitmap. */
    static boolean canReuseBitmaps() { return Build.VERSION.SDK_INT >= HONEYCOMB; }

    static android.graphics.Bitmap decodeFrame(byte[] data, int len,
                                               android.graphics.BitmapFactory.Options o,
                                               android.graphics.Bitmap reuse) {
        if (Build.VERSION.SDK_INT >= HONEYCOMB) return Hc.decodeFrame(data, len, o, reuse);
        return android.graphics.BitmapFactory.decodeByteArray(data, 0, len, o);
    }

    /* Has the device a vibrator? Vibrator.hasVibrator is API 11; on API 10 (the Desire Z,
       which has one) a Vibrator service counts as one, and vibrating where there is none
       does nothing. */
    static boolean hasVibrator(android.os.Vibrator v) {
        if (Build.VERSION.SDK_INT >= HONEYCOMB) return Hc.hasVibrator(v);
        return true;
    }

    /* API 11+ only, like Ics below. */
    static final class Hc {
        private Hc() { }

        static boolean hasVibrator(android.os.Vibrator v) {
            try {
                return v.hasVibrator();
            } catch (RuntimeException e) {
                return false;
            }
        }

        static android.graphics.Bitmap decodeFrame(byte[] data, int len,
                                                   android.graphics.BitmapFactory.Options o,
                                                   android.graphics.Bitmap reuse) {
            o.inMutable = true;
            o.inSampleSize = 1;
            o.inBitmap = reuse;
            try {
                return android.graphics.BitmapFactory.decodeByteArray(data, 0, len, o);
            } catch (IllegalArgumentException e) {
                o.inBitmap = null;  /* the decoder can't reuse it: a new one this time */
                return android.graphics.BitmapFactory.decodeByteArray(data, 0, len, o);
            } finally {
                o.inBitmap = null;
            }
        }
    }

    /* API 14+ only: loaded on first use, which an older Android never gets to. */
    static final class Ics {
        private Ics() { }

        static void hideSystemUi(View v) {
            v.setSystemUiVisibility(View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_LOW_PROFILE);
        }

        /* View.SYSTEM_UI_FLAG_* of API 16 and 19, as literals: the app compiles against the
           API 14/15 jar (build.sh), which doesn't have them. Values from the Android SDK. */
        static final int FLAG_FULLSCREEN = 0x00000004;               /* API 16 */
        static final int FLAG_LAYOUT_STABLE = 0x00000100;            /* API 16 */
        static final int FLAG_LAYOUT_HIDE_NAVIGATION = 0x00000200;   /* API 16 */
        static final int FLAG_LAYOUT_FULLSCREEN = 0x00000400;        /* API 16 */
        static final int FLAG_IMMERSIVE_STICKY = 0x00001000;         /* API 19 */

        /* API 19+ only (Compat.hideSystemUi checks). */
        static void immersiveSticky(View v) {
            v.setSystemUiVisibility(FLAG_IMMERSIVE_STICKY
                | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION | FLAG_FULLSCREEN
                | FLAG_LAYOUT_STABLE | FLAG_LAYOUT_HIDE_NAVIGATION | FLAG_LAYOUT_FULLSCREEN);
        }

        static TextToSpeech textToSpeech(Context context, TextToSpeech.OnInitListener l,
                                         String engine) {
            return new TextToSpeech(context, l, engine);
        }
    }
}
