package com.navdeck;

/**
 * The deck's power state from Android's sticky ACTION_BATTERY_CHANGED broadcast (plain Java,
 * no Android imports, so the host tests can check it). Sent to the bridge as the "power"
 * message (docs/protocol.md).
 *
 * "On battery" = nothing plugged in, or plugged in but the battery is discharging (a USB port
 * that carries data but not enough power). The GO 5000 normally reports USB + full/charging.
 */
public final class Power {
    /* android.os.BatteryManager.BATTERY_PLUGGED_* */
    public static final int PLUGGED_NONE = 0, PLUGGED_AC = 1, PLUGGED_USB = 2;
    /* android.os.BatteryManager.BATTERY_STATUS_* */
    public static final int STATUS_UNKNOWN = 1, STATUS_CHARGING = 2, STATUS_DISCHARGING = 3,
        STATUS_NOT_CHARGING = 4, STATUS_FULL = 5;
    /** At or below this level on battery the deck calls it low (warning, optional dimming). */
    public static final int LOW_LEVEL = 20;

    public final int plugged;
    public final int status;
    public final int level;      /* percent 0..100, -1 = unknown */
    public final int voltageMv;  /* -1 = unknown */

    public Power(int plugged, int status, int level, int voltageMv) {
        this.plugged = plugged;
        this.status = status;
        this.level = level;
        this.voltageMv = voltageMv;
    }

    /** From the broadcast's extras: plugged, status, level, scale, voltage (mV). */
    public static Power of(int plugged, int status, int level, int scale, int voltage) {
        int pct = -1;
        if (level >= 0 && scale > 0) pct = (int) Math.max(0, Math.min(100, Math.round(level * 100.0 / scale)));
        return new Power(plugged, status, pct, voltage > 0 ? voltage : -1);
    }

    public boolean onBattery() {
        return plugged == PLUGGED_NONE || status == STATUS_DISCHARGING;
    }

    public boolean low() {
        return onBattery() && level >= 0 && level <= LOW_LEVEL;
    }

    public String pluggedName() {
        switch (plugged) {
            case PLUGGED_NONE: return "none";
            case PLUGGED_AC: return "ac";
            case PLUGGED_USB: return "usb";
            default: return "other";
        }
    }

    public String statusName() {
        switch (status) {
            case STATUS_CHARGING: return "charging";
            case STATUS_DISCHARGING: return "discharging";
            case STATUS_NOT_CHARGING: return "not_charging";
            case STATUS_FULL: return "full";
            default: return "unknown";
        }
    }

    /** Worth telling the bridge now (else it waits for the periodic report): plugged/status
     *  changed, or the level moved. Voltage alone wobbles all the time and doesn't count. */
    public boolean differs(Power o) {
        return o == null || plugged != o.plugged || status != o.status || level != o.level;
    }

    /** The "power" message (docs/protocol.md), one NDJSON object without the newline. */
    public String json(long tsMs) {
        return "{\"type\":\"power\",\"on_battery\":" + onBattery() + ",\"low\":" + low()
            + ",\"plugged\":\"" + pluggedName() + "\",\"status\":\"" + statusName()
            + "\",\"level\":" + level + ",\"voltage_mv\":" + voltageMv + ",\"ts\":" + tsMs + "}";
    }

    @Override
    public String toString() {
        return pluggedName() + "/" + statusName() + " " + level + "% " + voltageMv + "mV";
    }
}
