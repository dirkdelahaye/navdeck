package com.navdeck;

import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.os.SystemClock;
import android.util.Log;

import java.io.BufferedInputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;

/**
 * The deck's camera port (127.0.0.1:7071, reached by the bridge with its own adb forward):
 * one stream at a time, "TDCAM1 {json}\n" then 4-byte length + JPEG frames, 0 = end
 * (docs/protocol.md "Camera overlay"). Frames are decoded here, off the UI thread, with
 * BitmapFactory into RGB_565 bitmaps; two are kept (the one on screen, the one being decoded)
 * and, from API 11, reused (inBitmap, Compat) so a 10 fps clip allocates nothing per frame.
 * On API 10 each frame is a new bitmap and the previous back one is recycled at once, which
 * keeps native memory at two frames (800x480x2 = 750 KB each on the Desire Z).
 *
 * The bridge connects right after sending camera_overlay on the main link; the two sockets
 * race, so a stream waits up to CameraOverlay.ATTACH_WAIT_MS for its overlay to open.
 */
final class CameraStream {
    interface Host {
        /** The id of the overlay that is open (or about to open), or null. Any thread. */
        String openId();
        /** A decoded frame is now on screen (feed.front). Stream thread. */
        void onFrame(Feed feed);
        /** The stream for {@code id} ended (bridge's end marker, EOF or error). */
        void onStreamEnd(String id, String why);
    }

    /** One stream's bitmaps. Read {@link #front} only while holding {@link #lock}. */
    static final class Feed {
        final String id;
        final int w, h;
        final Object lock = new Object();
        Bitmap front, back;
        Feed(String id, int w, int h) { this.id = id; this.w = w; this.h = h; }
    }

    private final Host host;
    private volatile boolean running;
    private volatile Socket current;
    private volatile Feed feed;

    CameraStream(Host host) { this.host = host; }

    /** The feed on screen now (null: none). Draw its front while holding feed.lock. */
    Feed feed() { return feed; }

    void start() {
        running = true;
        Thread t = new Thread(new Runnable() {
            public void run() { serve(); }
        }, "camera-stream");
        t.setDaemon(true);
        t.start();
    }

    void stop() {
        running = false;
        closeCurrent();
    }

    /** End the current stream (the overlay closed): unblocks its read. Any thread. */
    void closeCurrent() {
        Socket s = current;
        if (s != null) {
            try { s.close(); } catch (IOException ignored) { }
        }
    }

    private void serve() {
        while (running) {
            ServerSocket server = null;
            try {
                server = new ServerSocket(CameraOverlay.PORT, 1, InetAddress.getByName("127.0.0.1"));
                while (running) {
                    Socket s = server.accept();
                    handle(s);
                }
            } catch (IOException e) {
                Log.w("NavDeck", "camera port error, retrying: " + e);
                try { Thread.sleep(2000); } catch (InterruptedException ignored) { }
            } finally {
                if (server != null) try { server.close(); } catch (IOException ignored) { }
            }
        }
    }

    private void handle(Socket s) {
        current = s;
        Feed f = null;
        String why = "eof";
        try {
            s.setSoTimeout((int) CameraOverlay.STALL_MS + 2000);
            InputStream in = new BufferedInputStream(s.getInputStream(), 32 * 1024);
            Object[] hdr = CameraOverlay.parseHeader(readLine(in));
            if (hdr == null) {
                Log.w("NavDeck", "camera stream: bad header, dropped");
                return;
            }
            String id = (String) hdr[0];
            long until = SystemClock.uptimeMillis() + CameraOverlay.ATTACH_WAIT_MS;
            while (!id.equals(host.openId())) {
                if (SystemClock.uptimeMillis() > until) {
                    Log.w("NavDeck", "camera stream " + id + ": no overlay open, dropped");
                    return;
                }
                Thread.sleep(50);
            }
            f = new Feed(id, (Integer) hdr[1], (Integer) hdr[2]);
            feed = f;
            Log.i("NavDeck", "camera stream " + id + " " + f.w + "x" + f.h);
            why = frames(in, f);
        } catch (EOFException e) {
            why = "eof";
        } catch (IOException e) {
            why = "closed";
        } catch (InterruptedException e) {
            why = "interrupted";
        } finally {
            current = null;
            try { s.close(); } catch (IOException ignored) { }
            if (f != null) {
                synchronized (f.lock) {
                    if (feed == f) feed = null;
                    if (f.front != null) f.front.recycle();
                    if (f.back != null) f.back.recycle();
                    f.front = null;
                    f.back = null;
                }
                host.onStreamEnd(f.id, why);
            }
        }
    }

    /** Read and show frames until the end marker. Returns why it stopped. */
    private String frames(InputStream in, Feed f) throws IOException {
        byte[] buf = new byte[64 * 1024];
        BitmapFactory.Options o = new BitmapFactory.Options();
        o.inPreferredConfig = Bitmap.Config.RGB_565;
        o.inTempStorage = new byte[16 * 1024];
        while (true) {
            int n = CameraOverlay.frameLength(read(in), read(in), read(in), read(in));
            if (n == 0) return "end";
            if (n < 0) return "bad_frame";
            if (n > buf.length) buf = new byte[n + 16 * 1024];
            readFully(in, buf, n);
            if (!f.id.equals(host.openId())) return "overlay_closed";
            Bitmap reuse = f.back;
            Bitmap b = Compat.decodeFrame(buf, n, o, reuse != null && !reuse.isRecycled()
                && reuse.getWidth() == f.w && reuse.getHeight() == f.h ? reuse : null);
            if (b == null) {
                Log.w("NavDeck", "camera: frame didn't decode (" + n + " bytes), skipped");
                continue;
            }
            synchronized (f.lock) {
                Bitmap old = f.front;
                f.front = b;
                if (b == reuse) {
                    f.back = old;           /* swap: decode into the old front next time */
                } else {
                    if (reuse != null && reuse != old) reuse.recycle();
                    f.back = Compat.canReuseBitmaps() ? old : null;
                    if (!Compat.canReuseBitmaps() && old != null) old.recycle();
                }
            }
            host.onFrame(f);
        }
    }

    private static int read(InputStream in) throws IOException {
        int b = in.read();
        if (b < 0) throw new EOFException();
        return b;
    }

    private static void readFully(InputStream in, byte[] buf, int n) throws IOException {
        int off = 0;
        while (off < n) {
            int r = in.read(buf, off, n - off);
            if (r < 0) throw new EOFException();
            off += r;
        }
    }

    private static String readLine(InputStream in) throws IOException {
        StringBuilder sb = new StringBuilder();
        while (sb.length() < CameraOverlay.MAX_HEADER) {
            int b = read(in);
            if (b == '\n') return sb.toString();
            sb.append((char) b);
        }
        return null;
    }
}
