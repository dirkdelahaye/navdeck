package com.navdeck;

import java.util.Map;

/**
 * The camera overlay's state and rules (docs/protocol.md "Camera overlay"), plain Java so the
 * host tests can check them (CameraTest). The picture itself (the stream socket, BitmapFactory,
 * drawing) lives in CameraStream and MainActivity.
 *
 * The bridge sends {"type":"camera_overlay","id","label","duration","sound","port","w","h"},
 * then connects to the deck's camera port and writes "TDCAM1 {json}\n" plus length-prefixed
 * JPEGs. It ends the overlay with "camera_close" after `duration` s of live picture; the deck
 * also closes it by itself when the picture stalls, never starts, or runs far past its time,
 * and on a tap. It reports "shown" (first frame drawn) and "closed" (why) back.
 */
final class CameraOverlay {
    static final int PORT = 7071;               /* the deck's camera port (device side) */
    static final String MAGIC = "TDCAM1 ";
    static final int MAX_HEADER = 512;
    static final int MAX_FRAME = 512 * 1024;    /* the bridge never sends bigger JPEGs */
    static final long STALL_MS = 5000;          /* no new frame this long after the first */
    static final long FIRST_WAIT_MS = 15000;    /* no frame at all this long after opening */
    static final long GRACE_MS = 10000;         /* past duration: the bridge should have closed */
    static final long ATTACH_WAIT_MS = 3000;    /* a stream waits this long for its overlay */
    static final int MIN_SIDE = 16, MAX_SIDE = 4096;
    /* The camera window's chrome, as fractions of the screen height (the same numbers in
       bridge/camera.py, which sizes the video to what's left): a title bar with the badge and
       the X, and a border round the video. */
    static final float TITLE_FRAC = 0.12f, BORDER_FRAC = 0.015f;

    final String id;
    String label;
    String sound;
    long durationMs;
    int w, h;                   /* the video's size in the window (0 = unknown) */
    final long openedAt;
    long firstFrameAt = 0, lastFrameAt = 0;
    long deadline;              /* uptime ms: close by ourselves after this */
    long extendedTo = 0;        /* a retrigger: keep going at least until then (+ grace) */
    int frames = 0;

    CameraOverlay(String id, String label, String sound, long durationMs, long now) {
        this.id = id;
        this.label = label;
        this.sound = sound;
        this.durationMs = durationMs;
        this.openedAt = now;
        this.deadline = now + FIRST_WAIT_MS + durationMs + GRACE_MS;
    }

    /** A camera_overlay line; IllegalArgumentException if it has no usable id. */
    static CameraOverlay parse(String line, long now) {
        Map<String, Object> m = Json.parseObject(line);
        Object id = m.get("id");
        if (!(id instanceof String) || ((String) id).length() == 0) {
            throw new IllegalArgumentException("camera_overlay without id");
        }
        String label = m.get("label") instanceof String ? (String) m.get("label") : (String) id;
        String sound = m.get("sound") instanceof String ? (String) m.get("sound") : "";
        double dur = m.get("duration") instanceof Number
            ? ((Number) m.get("duration")).doubleValue() : 15;
        dur = Math.max(1, Math.min(600, dur));
        CameraOverlay o = new CameraOverlay((String) id, label, sound, (long) (dur * 1000), now);
        o.w = m.get("w") instanceof Number ? ((Number) m.get("w")).intValue() : 0;
        o.h = m.get("h") instanceof Number ? ((Number) m.get("h")).intValue() : 0;
        return o;
    }

    /** The same camera again while it shows (a new trigger): keep going, no new chime. */
    void extend(CameraOverlay again, long now) {
        label = again.label;
        durationMs = again.durationMs;
        long from = firstFrameAt > 0 ? now : now + FIRST_WAIT_MS;
        extendedTo = Math.max(extendedTo, from + durationMs + GRACE_MS);
        deadline = Math.max(deadline, extendedTo);
    }

    /** A frame was drawn. True for the first one (report "shown"). */
    boolean frame(long now) {
        frames++;
        lastFrameAt = now;
        if (firstFrameAt == 0) {
            firstFrameAt = now;
            /* from now on: duration of live picture (+ grace), not the wait for the first */
            deadline = Math.max(now + durationMs + GRACE_MS, extendedTo);
            return true;
        }
        return false;
    }

    boolean live() { return firstFrameAt > 0; }

    /** Why to close now, or null to keep showing. */
    String closeReason(long now) {
        if (firstFrameAt == 0 && now - openedAt > FIRST_WAIT_MS) return "no_picture";
        if (firstFrameAt > 0 && now - lastFrameAt > STALL_MS) return "stalled";
        if (now > deadline) return "timeout";
        return null;
    }

    String shownJson(long now) {
        return "{\"type\":\"camera\",\"id\":" + Json.quote(id) + ",\"state\":\"shown\","
            + "\"first_frame_ms\":" + (firstFrameAt - openedAt) + "}";
    }

    String closedJson(String reason, long now) {
        double secs = firstFrameAt > 0 ? (now - firstFrameAt) / 1000.0 : 0;
        double fps = secs > 0.5 && frames > 1 ? (frames - 1) / secs : 0;
        return "{\"type\":\"camera\",\"id\":" + Json.quote(id) + ",\"state\":\"closed\","
            + "\"reason\":" + Json.quote(reason) + ",\"frames\":" + frames
            + ",\"fps\":" + (Math.round(fps * 10) / 10.0) + "}";
    }

    /** The stream's first line ("TDCAM1 {"id":..,"w":..,"h":..}"): {id, w, h}, or null. */
    static Object[] parseHeader(String line) {
        if (line == null || !line.startsWith(MAGIC)) return null;
        try {
            Map<String, Object> m = Json.parseObject(line.substring(MAGIC.length()));
            Object id = m.get("id");
            Object w = m.get("w"), h = m.get("h");
            if (!(id instanceof String) || !(w instanceof Number) || !(h instanceof Number)) {
                return null;
            }
            int wi = ((Number) w).intValue(), hi = ((Number) h).intValue();
            if (wi < MIN_SIDE || hi < MIN_SIDE || wi > MAX_SIDE || hi > MAX_SIDE) return null;
            return new Object[] { id, wi, hi };
        } catch (RuntimeException e) {
            return null;
        }
    }

    /** {title bar height, border} in px on a screen {@code sh} px high. */
    static int[] chrome(int sh) {
        return new int[] { Math.max(18, Math.round(TITLE_FRAC * sh)),
                           Math.max(2, Math.round(BORDER_FRAC * sh)) };
    }

    /** Where the camera window goes on a {@code sw}x{@code sh} screen for a {@code vw}x{@code vh}
     *  video, centred: {window l,t,r,b, video l,t,r,b, X button l,t,r,b}. A video too big for
     *  the screen (an older bridge sends the whole screen) is scaled down to fit, keeping its
     *  shape; an unknown one (0) fills what the window can. */
    static int[] layout(int sw, int sh, int vw, int vh) {
        int[] c = chrome(sh);
        int title = c[0], b = c[1];
        int maxW = sw - 2 * b, maxH = sh - title - b;
        if (vw <= 0 || vh <= 0) { vw = maxW; vh = maxH; }
        if (vw > maxW || vh > maxH) {
            float s = Math.min(maxW / (float) vw, maxH / (float) vh);
            vw = Math.max(1, (int) (vw * s));
            vh = Math.max(1, (int) (vh * s));
        }
        int ww = vw + 2 * b, wh = vh + title + b;
        int l = (sw - ww) / 2, t = (sh - wh) / 2;
        int xs = title - b;                       /* the X: a square filling the bar's height */
        return new int[] { l, t, l + ww, t + wh,
                           l + b, t + title, l + b + vw, t + title + vh,
                           l + ww - b - xs, t + b, l + ww - b, t + b + xs };
    }

    /** A frame's 4-byte big-endian length: 0 = end of stream, -1 = refuse (too big/bad). */
    static int frameLength(int b0, int b1, int b2, int b3) {
        long n = ((long) (b0 & 0xff) << 24) | ((b1 & 0xff) << 16) | ((b2 & 0xff) << 8)
            | (b3 & 0xff);
        if (n > MAX_FRAME) return -1;
        return (int) n;
    }
}
