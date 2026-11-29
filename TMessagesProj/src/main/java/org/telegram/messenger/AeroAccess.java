package org.telegram.messenger;

import android.content.SharedPreferences;

import org.json.JSONArray;
import org.json.JSONObject;
import org.telegram.tgnet.TLRPC;
import org.telegram.ui.ActionBar.AlertDialog;
import org.telegram.ui.LaunchActivity;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.util.Locale;

// TelaGram access control for the build owner:
//  - who uses it: on login / app start each account is reported once to the owner's bot (Bot API sendMessage);
//  - ban: BLOCKLIST_URL is a JSON the owner edits ({"blocked": [123456789, "username"]}); a listed account is logged out.
// Users are told about the report in the startup API-key dialog (LoginActivity), it is not hidden.
public class AeroAccess {

    // Owner settings come from CI secrets AERO_BOT_TOKEN / AERO_OWNER_ID (never committed: the fork is public).
    // Empty token or 0 owner = reporting off (ban list still works).
    public static final String BOT_TOKEN = BuildConfig.AERO_BOT_TOKEN;
    public static final long OWNER_CHAT_ID = BuildConfig.AERO_OWNER_ID;
    public static final String BLOCKLIST_URL = "https://raw.githubusercontent.com/Plaaaaaag/TelegramAero/master/access/blocklist.json";
    // contents API (Accept: raw) is not CDN-cached like raw.githubusercontent (up to 5 min); 60 req/h per IP unauthenticated
    public static final String BLOCKLIST_API_URL = "https://api.github.com/repos/Plaaaaaag/TelegramAero/contents/access/blocklist.json?ref=master";
    // live 2026-11-29: a ban did nothing because the app only checked at start/login and stayed alive in background
    private static final long RECHECK_MS = 120_000;        // app in background
    private static final long RECHECK_FOREGROUND_MS = 60_000; // app on screen (API budget: 60 req/h per IP)
    private static final long RESUME_THROTTLE_MS = 15_000;
    private static boolean loopStarted;
    private static volatile long lastCheckAt;

    // called from LaunchActivity.onResume: a banned user is logged out as soon as he opens the app
    public static void checkNow() {
        Utilities.globalQueue.postRunnable(() -> {
            if (System.currentTimeMillis() - lastCheckAt < RESUME_THROTTLE_MS) {
                return;
            }
            for (int a = 0; a < UserConfig.MAX_ACCOUNT_COUNT; a++) {
                checkAccount(a);
            }
        });
    }

    private static final String PREFS = "aero_access";

    public static void checkAll() {
        if (loopStarted) {
            return;
        }
        loopStarted = true;
        Utilities.globalQueue.postRunnable(AeroAccess::loop, 5000);
    }

    private static void loop() {
        for (int a = 0; a < UserConfig.MAX_ACCOUNT_COUNT; a++) {
            checkAccount(a);
        }
        Utilities.globalQueue.postRunnable(AeroAccess::loop, ApplicationLoader.mainInterfacePaused ? RECHECK_MS : RECHECK_FOREGROUND_MS);
    }

    public static void check(int account) {
        Utilities.globalQueue.postRunnable(() -> checkAccount(account), 2000);
    }

    private static void checkAccount(int account) {
        try {
            UserConfig uc = UserConfig.getInstance(account);
            if (!uc.isClientActivated()) {
                return;
            }
            TLRPC.User user = uc.getCurrentUser();
            if (user == null) {
                return;
            }
            report(user);
            lastCheckAt = System.currentTimeMillis();
            String body = httpGet(BLOCKLIST_API_URL, "application/vnd.github.raw");
            if (body == null) {
                body = httpGet(BLOCKLIST_URL + "?t=" + System.currentTimeMillis() / 60000, null); // rate-limited or API down
            }
            if (body == null) {
                FileLog.d("AeroAccess: blocklist unavailable");
            } else if (isBlocked(body, user.id, user.username)) {
                FileLog.d("AeroAccess: account " + user.id + " is blocked by the owner");
                AndroidUtilities.runOnUIThread(() -> {
                    MessagesController.getInstance(account).performLogout(1);
                    showBlocked();
                });
            }
        } catch (Throwable e) {
            FileLog.e(e);
        }
    }

    // pure: blocklist JSON -> is this account listed (by numeric id or by @username, case-insensitive)
    static boolean isBlocked(String json, long userId, String username) {
        try {
            JSONArray arr = new JSONObject(json).optJSONArray("blocked");
            if (arr == null) {
                return false;
            }
            for (int i = 0; i < arr.length(); i++) {
                Object o = arr.get(i);
                if (o instanceof Number && ((Number) o).longValue() == userId) {
                    return true;
                }
                if (o instanceof String) {
                    String s = ((String) o).trim();
                    if (s.startsWith("@")) {
                        s = s.substring(1);
                    }
                    if (s.equals(String.valueOf(userId))) {
                        return true;
                    }
                    if (username != null && !s.isEmpty() && s.equalsIgnoreCase(username)) {
                        return true;
                    }
                }
            }
        } catch (Exception e) {
            FileLog.e(e);
        }
        return false;
    }

    private static void report(TLRPC.User user) {
        if (BOT_TOKEN.isEmpty() || OWNER_CHAT_ID == 0) {
            return;
        }
        SharedPreferences prefs = ApplicationLoader.applicationContext.getSharedPreferences(PREFS, 0);
        String key = "reported_" + user.id;
        if (prefs.getBoolean(key, false)) {
            return;
        }
        String name = ((user.first_name != null ? user.first_name : "") + " " + (user.last_name != null ? user.last_name : "")).trim();
        String text = String.format(Locale.US, "TelaGram: вошёл %s%s\nID: %d\nУстройство: %s %s, Android %s\nЗабанить: добавь %d в access/blocklist.json",
                name, user.username != null ? " (@" + user.username + ")" : "", user.id,
                android.os.Build.MANUFACTURER, android.os.Build.MODEL, android.os.Build.VERSION.RELEASE, user.id);
        try {
            String q = "chat_id=" + OWNER_CHAT_ID + "&text=" + URLEncoder.encode(text, "UTF-8");
            HttpURLConnection c = (HttpURLConnection) new URL("https://api.telegram.org/bot" + BOT_TOKEN + "/sendMessage").openConnection();
            c.setConnectTimeout(10000);
            c.setReadTimeout(10000);
            c.setRequestMethod("POST");
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "application/x-www-form-urlencoded");
            try (OutputStream os = c.getOutputStream()) {
                os.write(q.getBytes("UTF-8"));
            }
            int code = c.getResponseCode();
            c.disconnect();
            if (code == 200) {
                prefs.edit().putBoolean(key, true).apply();
            } else {
                FileLog.d("AeroAccess: report HTTP " + code);
            }
        } catch (Exception e) {
            FileLog.e(e);
        }
    }

    private static String httpGet(String url, String accept) {
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
            c.setConnectTimeout(10000);
            c.setReadTimeout(10000);
            c.setUseCaches(false);
            if (accept != null) {
                c.setRequestProperty("Accept", accept);
            }
            if (c.getResponseCode() != 200) {
                c.disconnect();
                return null;
            }
            try (InputStream in = c.getInputStream()) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buf = new byte[4096];
                int n;
                int total = 0;
                while ((n = in.read(buf)) > 0 && total < 1 << 20) {
                    out.write(buf, 0, n);
                    total += n;
                }
                return out.toString("UTF-8");
            } finally {
                c.disconnect();
            }
        } catch (Exception e) {
            FileLog.e(e);
            return null;
        }
    }

    private static void showBlocked() {
        LaunchActivity activity = LaunchActivity.instance;
        if (activity == null || activity.isFinishing()) {
            return;
        }
        AlertDialog.Builder builder = new AlertDialog.Builder(activity);
        builder.setTitle("Доступ запрещён");
        builder.setMessage("Владелец сборки TelaGram запретил этому аккаунту пользоваться приложением.");
        builder.setPositiveButton("OK", null);
        builder.show();
    }
}
