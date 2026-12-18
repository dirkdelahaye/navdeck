package com.navdeck;

import android.os.SystemClock;
import android.util.Base64;
import android.util.Log;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * The deck <-> bridge wire protocol (docs/protocol.md at the repo root): deck listens on
 * 127.0.0.1:7070 (the host reaches it via `adb forward tcp:7070 tcp:7070`), newline-delimited
 * JSON, one object per line. No org.json in this old Android's public API surface, and the
 * message shapes are small/fixed, so this hand-rolls both directions rather than depend on a
 * library that may not even exist on-device at this API level.
 */
public class Bridge {
    public interface Listener {
        void onTileText(String id, String text);
        void onButtonState(String id, boolean active);
        /** A one-shot push (protocol.md's "notify" type) -- not persistent state like tile/state. */
        void onNotify(String text);
        /** Link health (protocol.md's "status" type, id "ha"): "ok" / "down" / "off". */
        void onStatus(String id, String state);
        /** A bridge client connected (true) or went away (false). */
        void onLinkChanged(boolean connected);
        /** The "hello" line sent as the first line of every bridge connection (bridge thread). */
        String helloLine();
        /** "settings": a field is null when absent from the message (= leave it unchanged). */
        void onSettings(String notifySound, String clickSound, String language);
        /** "settings" with a "volume" (0..100): the host sets the deck's volume. Only called
         *  when the field is present (the bridge sends it only when the tray app changed it). */
        void onVolume(int pct);
        /** "settings" with a "haptics" (true/false): the deck's own vibrate-on-press switch.
         *  Only called when the field is present. */
        void onHaptics(boolean on);
        /** "play_sound": preview one of the sounds listed in hello. */
        void onPlaySound(String sound);
        /** A pushed layout message (the raw line). Validate, persist, apply; return the
         *  layout_ack JSON object to send back. Called on the bridge thread. */
        String onLayout(String line);
        /** "backlight" (settings) or "backlight_set" (a key's command): the raw line, parsed
         *  by the listener (docs/protocol.md "Backlight and power"). Bridge thread. */
        void onBacklight(String type, String line);
        /** "level": a dimmer's light as HA reports it (docs/protocol.md "Dimmers"), value
         *  0..100, and its colour (temperature), {@code look}. Bridge thread. */
        void onLevel(String id, int value, boolean on, boolean dimmable, boolean available,
                     Dimmer.Look look);
        /** "weather": a weather tile's condition icon ("" = the layout's own) and the line
         *  under the temperature ("" = the label), docs/protocol.md "Weather tiles". */
        void onWeather(String id, String icon, String sub);
        /** "climate": a thermostat's entity as HA reports it (docs/protocol.md
         *  "Thermostats"), the raw line. Bridge thread. */
        void onClimate(String line);
        /** "camera_overlay" / "camera_close": the raw line (docs/protocol.md "Camera
         *  overlay"). Bridge thread. */
        void onCamera(String type, String line);
    }

    /** Voice messages (docs/protocol.md "Voice"), kept apart from Listener so the voice
     *  plumbing stays optional: without one, these types are ignored like any unknown type. */
    public interface VoiceListener {
        /** Bridge asks the deck to start one push-to-talk utterance. */
        void onVoiceListen();
        /** Bridge asks the deck to stop recording now. */
        void onVoiceStop();
        /** idle / listening / thinking / speaking / error, with optional banner text. */
        void onVoiceState(String state, String text);
        /** An answer to play: the bytes of an audio file (mp3/wav/ogg). */
        void onPlayAudio(String format, byte[] data);
    }

    private static final int PORT = 7070;
    /** Drop a bridge link that has been silent this long (docs/protocol.md "Link liveness").
     *  Over adb-over-network a pulled cable never closes the socket, so without this the deck
     *  would sit on a dead link forever -- and, accepting one client at a time, never take the
     *  bridge's reconnect either. The bridge sends a heartbeat every 5 s (heartbeat_interval). */
    static final int LINK_TIMEOUT_MS = 15000;
    private static final Pattern TYPE_P = Pattern.compile("\"type\"\\s*:\\s*\"([^\"]*)\"");
    private static final Pattern ID_P = Pattern.compile("\"id\"\\s*:\\s*\"([^\"]*)\"");
    private static final Pattern TEXT_P = Pattern.compile("\"text\"\\s*:\\s*\"([^\"]*)\"");
    private static final Pattern ACTIVE_P = Pattern.compile("\"active\"\\s*:\\s*(true|false)");
    private static final Pattern STATE_P = Pattern.compile("\"state\"\\s*:\\s*\"([^\"]*)\"");
    private static final Pattern ICON_P = Pattern.compile("\"icon\"\\s*:\\s*\"([^\"]*)\"");
    private static final Pattern SUB_P = Pattern.compile("\"sub\"\\s*:\\s*\"([^\"]*)\"");
    private static final Pattern SOUND_P = Pattern.compile("\"sound\"\\s*:\\s*\"([^\"]*)\"");
    private static final Pattern NOTIFY_SOUND_P =
        Pattern.compile("\"notify_sound\"\\s*:\\s*\"([^\"]*)\"");
    private static final Pattern CLICK_SOUND_P =
        Pattern.compile("\"click_sound\"\\s*:\\s*\"([^\"]*)\"");
    private static final Pattern VALUE_P = Pattern.compile("\"value\"\\s*:\\s*(-?\\d+)");
    private static final Pattern ON_P = Pattern.compile("\"on\"\\s*:\\s*(true|false)");
    private static final Pattern DIMMABLE_P =
        Pattern.compile("\"dimmable\"\\s*:\\s*(true|false)");
    private static final Pattern AVAILABLE_P =
        Pattern.compile("\"available\"\\s*:\\s*(true|false)");
    private static final Pattern LANGUAGE_P =
        Pattern.compile("\"language\"\\s*:\\s*\"([^\"]*)\"");
    private static final Pattern HAPTICS_P =
        Pattern.compile("\"haptics\"\\s*:\\s*(true|false)");
    private static final Pattern VOLUME_P = Pattern.compile("\"volume\"\\s*:\\s*(-?\\d{1,9})\\b");

    private static final Pattern FORMAT_P = Pattern.compile("\"format\"\\s*:\\s*\"([^\"]*)\"");
    private static final Pattern DATA_P = Pattern.compile("\"data\"\\s*:\\s*\"([A-Za-z0-9+/=]*)\"");
    /* Like TEXT_P, but allows escaped characters inside the text (spoken answers have quotes). */
    private static final Pattern TEXT_ESC_P =
        Pattern.compile("\"text\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"");

    private final Listener listener;
    private volatile VoiceListener voiceListener;
    private volatile PrintWriter out;
    private volatile boolean running;
    private volatile boolean connected;
    /** SystemClock.uptimeMillis() of the last line received from the bridge, 0 = never. */
    private volatile long lastRxMs;

    public boolean isConnected() { return connected; }
    public long lastRxMs() { return lastRxMs; }

    public Bridge(Listener listener) {
        this.listener = listener;
    }

    public void setVoiceListener(VoiceListener l) { voiceListener = l; }

    public void start() {
        running = true;
        Thread t = new Thread(new Runnable() {
            public void run() { runServer(); }
        });
        t.setDaemon(true);
        t.start();
    }

    public void stop() {
        running = false;
    }

    private void runServer() {
        while (running) {
            try {
                ServerSocket server = new ServerSocket(PORT, 1, InetAddress.getByName("127.0.0.1"));
                try {
                    while (running) {
                        Socket socket = server.accept();
                        handleClient(socket);
                    }
                } finally {
                    server.close();
                }
            } catch (IOException e) {
                Log.w("NavDeck", "bridge server error, retrying: " + e);
                try { Thread.sleep(2000); } catch (InterruptedException ignored) { }
            }
        }
    }

    private void handleClient(Socket socket) {
        try {
            socket.setSoTimeout(LINK_TIMEOUT_MS);
            BufferedReader in = new BufferedReader(
                new InputStreamReader(socket.getInputStream(), "UTF-8"));
            out = new PrintWriter(new OutputStreamWriter(socket.getOutputStream(), "UTF-8"), true);
            lastRxMs = SystemClock.uptimeMillis();
            connected = true;
            if (listener != null) {
                String hello = listener.helloLine();
                if (hello != null) { out.print(hello + "\n"); out.flush(); }
                listener.onLinkChanged(true);
            }
            String line;
            while ((line = in.readLine()) != null) {
                lastRxMs = SystemClock.uptimeMillis();
                handleLine(line);
            }
        } catch (SocketTimeoutException e) {
            Log.w("NavDeck", "bridge link silent for " + LINK_TIMEOUT_MS / 1000 + " s, dropping it");
        } catch (IOException e) {
            Log.i("NavDeck", "bridge client disconnected: " + e);
        } finally {
            out = null;
            try { socket.close(); } catch (IOException ignored) { }
            if (connected) {
                connected = false;
                if (listener != null) listener.onLinkChanged(false);
            }
        }
    }

    private void handleLine(String line) {
        Matcher tm = TYPE_P.matcher(line);
        if (!tm.find()) return;
        String type = tm.group(1);
        if (type.startsWith("voice_") || "play_audio".equals(type)) {
            handleVoiceLine(type, line);
            return;
        }
        if (listener == null) return;
        if ("layout".equals(type)) {
            /* A whole layout, parsed properly (DeckLayout/Json) rather than by these regexes. */
            sendLine(listener.onLayout(line));
            return;
        }
        if ("backlight".equals(type) || "backlight_set".equals(type)) {
            listener.onBacklight(type, line);
            return;
        }
        if ("camera_overlay".equals(type) || "camera_close".equals(type)) {
            listener.onCamera(type, line);
            return;
        }
        if ("climate".equals(type)) {
            /* nested lists (modes, presets): parsed properly by the listener (Json) */
            listener.onClimate(line);
            return;
        }
        if ("notify".equals(type)) {
            /* one-shot push, no "id" field -- unlike tile/state */
            Matcher txtm = TEXT_P.matcher(line);
            if (txtm.find()) listener.onNotify(unescape(txtm.group(1)));
            return;
        }
        if ("settings".equals(type)) {
            Matcher nm = NOTIFY_SOUND_P.matcher(line);
            Matcher cm = CLICK_SOUND_P.matcher(line);
            Matcher lm = LANGUAGE_P.matcher(line);
            listener.onSettings(nm.find() ? unescape(nm.group(1)) : null,
                                cm.find() ? unescape(cm.group(1)) : null,
                                lm.find() ? unescape(lm.group(1)) : null);
            Matcher vm = VOLUME_P.matcher(line);
            if (vm.find()) listener.onVolume(Volume.clamp(Integer.parseInt(vm.group(1))));
            Matcher hm = HAPTICS_P.matcher(line);
            if (hm.find()) listener.onHaptics(Boolean.parseBoolean(hm.group(1)));
            return;
        }
        if ("play_sound".equals(type)) {
            Matcher sm = SOUND_P.matcher(line);
            if (sm.find()) listener.onPlaySound(unescape(sm.group(1)));
            return;
        }
        Matcher idm = ID_P.matcher(line);
        if (!idm.find()) return;
        String id = idm.group(1);
        if ("tile".equals(type)) {
            Matcher txtm = TEXT_P.matcher(line);
            if (txtm.find()) listener.onTileText(id, unescape(txtm.group(1)));
        } else if ("state".equals(type)) {
            Matcher am = ACTIVE_P.matcher(line);
            if (am.find()) listener.onButtonState(id, Boolean.parseBoolean(am.group(1)));
        } else if ("weather".equals(type)) {
            Matcher im = ICON_P.matcher(line);
            Matcher sm = SUB_P.matcher(line);
            listener.onWeather(id, im.find() ? unescape(im.group(1)) : "",
                               sm.find() ? unescape(sm.group(1)) : "");
        } else if ("status".equals(type)) {
            Matcher sm = STATE_P.matcher(line);
            if (sm.find()) listener.onStatus(id, sm.group(1));
        } else if ("level".equals(type)) {
            Matcher vm = VALUE_P.matcher(line);
            if (!vm.find()) return;
            Matcher om = ON_P.matcher(line);
            Matcher dm = DIMMABLE_P.matcher(line);
            Matcher am = AVAILABLE_P.matcher(line);
            int v;
            try { v = Integer.parseInt(vm.group(1)); } catch (NumberFormatException e) { return; }
            listener.onLevel(id, v, om.find() && Boolean.parseBoolean(om.group(1)),
                             !dm.find() || Boolean.parseBoolean(dm.group(1)),
                             !am.find() || Boolean.parseBoolean(am.group(1)),
                             Dimmer.Look.parse(line));
        }
    }

    private void handleVoiceLine(String type, String line) {
        VoiceListener v = voiceListener;
        if (v == null) return;
        if ("voice_listen".equals(type)) {
            v.onVoiceListen();
        } else if ("voice_stop".equals(type)) {
            v.onVoiceStop();
        } else if ("voice_state".equals(type)) {
            Matcher sm = STATE_P.matcher(line);
            Matcher txtm = TEXT_ESC_P.matcher(line);
            v.onVoiceState(sm.find() ? sm.group(1) : "idle",
                txtm.find() ? unescapeJson(txtm.group(1)) : "");
        } else if ("play_audio".equals(type)) {
            Matcher dm = DATA_P.matcher(line);
            Matcher fm = FORMAT_P.matcher(line);
            if (!dm.find()) return;
            try {
                byte[] data = Base64.decode(dm.group(1), Base64.DEFAULT);
                v.onPlayAudio(fm.find() ? fm.group(1) : "mp3", data);
            } catch (IllegalArgumentException e) {
                Log.w("NavDeck", "play_audio: bad base64");
            }
        }
    }

    private static String unescape(String s) {
        return s.replace("\\\"", "\"").replace("\\\\", "\\");
    }

    /** JSON string unescape incl. \\uXXXX (the bridge sends ensure_ascii JSON). */
    static String unescapeJson(String s) {
        StringBuilder sb = new StringBuilder(s.length());
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c != '\\' || i + 1 >= s.length()) { sb.append(c); continue; }
            char e = s.charAt(++i);
            switch (e) {
                case 'n': sb.append('\n'); break;
                case 't': sb.append('\t'); break;
                case 'r': sb.append('\r'); break;
                case 'b': sb.append('\b'); break;
                case 'f': sb.append('\f'); break;
                case 'u':
                    if (i + 4 < s.length()) {
                        try {
                            sb.append((char) Integer.parseInt(s.substring(i + 1, i + 5), 16));
                            i += 4;
                            break;
                        } catch (NumberFormatException ignored) { }
                    }
                    sb.append(e);
                    break;
                default: sb.append(e);
            }
        }
        return sb.toString();
    }

    public void sendEvent(String buttonId, String event) {
        sendEvent(buttonId, event, false);
    }

    /** "press" / "release" / "hold"; confirmed = the confirm overlay's ✓ (Gesture.java). */
    public void sendEvent(String buttonId, String event, boolean confirmed) {
        sendLine(Gesture.eventJson(buttonId, event, confirmed, System.currentTimeMillis()));
    }

    /** Send one NDJSON line (without the newline). Thread-safe and never blocking: the line is
     *  handed to one sender thread, so lines from the UI and the voice recorder keep their order
     *  and never interleave. Android 3.0+ kills an app that writes to a socket on its main
     *  thread (NetworkOnMainThreadException, seen on Android 7), so no caller writes itself. */
    public void sendLine(final String json) {
        final PrintWriter w = out;
        if (w == null || json == null) return; /* no bridge connected -- drop silently, per protocol.md */
        SENDER.execute(new Runnable() {
            public void run() {
                synchronized (w) {
                    w.print(json + "\n");
                    w.flush();
                }
            }
        });
    }

    private static final ExecutorService SENDER = Executors.newSingleThreadExecutor(
        new ThreadFactory() {
            public Thread newThread(Runnable r) {
                Thread t = new Thread(r, "navdeck-send");
                t.setDaemon(true);
                return t;
            }
        });

    private static String escape(String s) {
        return s.replace("\\", "\\\\").replace("\"", "\\\"");
    }
}
