package com.navdeck;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/**
 * Launches MainActivity after boot, alongside the stock UI (navapp/systemui are never touched --
 * see ../README.md's "do not pm disable/force-stop navapp/systemui" warning). Just an extra
 * activity launch on top of whatever's already running, same as starting it by hand with
 * `am start` -- not a replacement home/launcher.
 *
 * Off by default (AndroidManifest.xml, android:enabled="false"): only a deck in full setup
 * (J31) starts with the device; NavDeck switches this receiver on with
 * `pm enable com.navdeck/.BootReceiver` and off again on "Restore the original setup".
 */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) {
            Intent launch = new Intent(context, MainActivity.class);
            launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            context.startActivity(launch);
        }
    }
}
