package com.desktopwidgets.companion;

import android.content.Intent;
import android.os.Bundle;
import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    @Override
    public void onCreate(Bundle savedInstanceState) {
        registerPlugin(Agenda.class);
        registerPlugin(CompanionBridge.class);
        super.onCreate(savedInstanceState);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        if (intent != null) {
            setIntent(intent);
        }
        super.onNewIntent(intent);
        if (intent == null || bridge == null) {
            return;
        }
        String action = intent.getAction();
        if ("agenda".equals(action) || "agenda_add".equals(action)) {
            bridge.triggerWindowJSEvent("openagenda");
        } else if ("navigate".equals(action)) {
            bridge.triggerWindowJSEvent("companionnavigate");
        }
    }
}
