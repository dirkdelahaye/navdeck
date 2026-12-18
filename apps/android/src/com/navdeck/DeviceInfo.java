package com.navdeck;

import java.util.LinkedHashMap;
import java.util.Map;

/* What kind of device the deck runs on, for the few things that differ per device model
   (docs/adding-a-device.md). Plain Java, no Android imports, so the host tests can run it;
   Compat.deviceInfo(Context) fills it from android.os.Build and the package manager.

   The one behaviour it switches today: a TomTom PND (the NAV4 family: GO, Start, Via, Rider on
   TomTom's Android-based software; tested on the GO 5000: no lock screen, its own sleep
   button, a stock UI that must be left alone) keeps the window flags it always had;
   every other device is treated as a phone or tablet: show over the lock screen, dismiss a
   non-secure one, switch the screen on and keep it on (Compat.phoneWindowFlags). Before this,
   that was keyed on the Android version (API < 14), which would have left a newer phone
   behind its keyguard. */
final class DeviceInfo {
    /* Installed on every TomTom NAV4 PND (the stock navigation app); never on a phone. */
    static final String TOMTOM_NAVAPP = "com.tomtom.pnd.navapp";
    /* TomTom's boot animation, on every NAV4 PND's system partition. */
    static final String TT_BOOT_ANIM = "/system/usr/share/tt_boot_anim";

    final String manufacturer;
    final String model;
    final int sdk;
    final boolean tomtomPnd;

    /* The boot animation is looked up on this device's file system (absent on a phone, and on
       the PC that runs the host tests). */
    DeviceInfo(String manufacturer, String model, int sdk, boolean hasTomTomNavApp) {
        this(manufacturer, model, sdk, hasTomTomNavApp, hasTomTomBootAnim());
    }

    /* A NAV4 PND by family traits, any one is enough: manufacturer TomTom, its navigation app,
       or its boot animation. */
    DeviceInfo(String manufacturer, String model, int sdk, boolean hasTomTomNavApp,
               boolean hasTomTomBootAnim) {
        this.manufacturer = manufacturer == null ? "" : manufacturer.trim();
        this.model = model == null ? "" : model.trim();
        this.sdk = sdk;
        this.tomtomPnd = hasTomTomNavApp || hasTomTomBootAnim
            || this.manufacturer.toLowerCase(java.util.Locale.ROOT).contains("tomtom");
    }

    static boolean hasTomTomBootAnim() {
        try {
            return new java.io.File(TT_BOOT_ANIM).exists();
        } catch (SecurityException e) {
            return false;
        }
    }

    /* Phone-style window flags (keyguard, screen on): everything but a TomTom PND. */
    boolean phoneWindow() {
        return !tomtomPnd;
    }

    /* caps.device in the hello (docs/protocol.md): lets the PC show which device a deck is. */
    Map<String, Object> caps() {
        Map<String, Object> m = new LinkedHashMap<String, Object>();
        m.put("manufacturer", manufacturer);
        m.put("model", model);
        m.put("sdk", (long) sdk);
        m.put("pnd", tomtomPnd);
        return m;
    }

    public String toString() {
        return manufacturer + " " + model + " (API " + sdk + (tomtomPnd ? ", TomTom PND)" : ")");
    }
}
