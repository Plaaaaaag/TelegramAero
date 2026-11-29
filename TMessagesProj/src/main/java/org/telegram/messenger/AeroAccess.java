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

// TelaGram access control for the build owner:
//  - every check is a check-in to the owner's server (access/server.json in the public repo says where it is):
//    the server stores who uses the app, reports new accounts to the owner's bot and answers "blocked or not";
//  - if no server is set or it is down, the ban list access/blocklist.json is read straight from GitHub.
// No secrets in the APK: the bot token lives only on the server. Users are told about it in the API-key dialog.
public class AeroAccess {

    public static final String BLOCKLIST_URL = "https://raw.githubusercontent.com/Plaaaaaag/TelegramAero/master/access/blocklist.json";
    // contents API (Accept: raw) is not CDN-cached like raw.githubusercontent (up to 5 min); 60 req/h per IP unauthenticated
    public static final String BLOCKLIST_API_URL = "https://api.github.com/repos/Plaaaaaag/TelegramAero/contents/access/blocklist.json?ref=master";
    public static final String SERVER_CONFIG_URL = "https://raw.githubusercontent.com/Plaaaaaag/TelegramAero/master/access/server.json";
    private static final long SERVER_CONFIG_TTL_MS = 30 * 60_000;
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
            lastCheckAt = System.currentTimeMillis();
            Boolean serverSays = checkIn(user);
            if (serverSays != null) {
                if (serverSays) {
                    logoutBlocked(account, user.id);
                }
                return;
            }
            String body = httpGet(BLOCKLIST_API_URL, "application/vnd.github.raw");
            if (body == null) {
                body = httpGet(BLOCKLIST_URL + "?t=" + System.currentTimeMillis() / 60000, null); // rate-limited or API down
            }
            if (body == null) {
                FileLog.d("AeroAccess: blocklist unavailable");
            } else if (isBlocked(body, user.id, user.username)) {
                logoutBlocked(account, user.id);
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

    private static void logoutBlocked(int account, long userId) {
        FileLog.d("AeroAccess: account " + userId + " is blocked by the owner");
        AndroidUtilities.runOnUIThread(() -> {
            MessagesController.getInstance(account).performLogout(1);
            showBlocked();
        });
    }

    // owner server base URL from access/server.json, cached in prefs; "" = none configured
    private static String serverUrl() {
        SharedPreferences prefs = ApplicationLoader.applicationContext.getSharedPreferences(PREFS, 0);
        long at = prefs.getLong("server_at", 0);
        String url = prefs.getString("server_url", "");
        if (Math.abs(System.currentTimeMillis() - at) > SERVER_CONFIG_TTL_MS) {
            String body = httpGet(SERVER_CONFIG_URL + "?t=" + System.currentTimeMillis() / 600000, null);
            if (body != null) {
                url = parseServerUrl(body);
                prefs.edit().putString("server_url", url).putLong("server_at", System.currentTimeMillis()).apply();
            }
        }
        return url;
    }

    // pure: {"server":"https://host:port"} -> base URL without trailing slash, only https
    static String parseServerUrl(String json) {
        try {
            String s = new JSONObject(json).optString("server", "").trim();
            while (s.endsWith("/")) {
                s = s.substring(0, s.length() - 1);
            }
            return s.startsWith("https://") && s.length() < 200 ? s : "";
        } catch (Exception e) {
            return "";
        }
    }

    // check-in: true/false = server's verdict, null = no server or it did not answer (caller falls back to GitHub)
    private static Boolean checkIn(TLRPC.User user) {
        String base = serverUrl();
        if (base.isEmpty()) {
            return null;
        }
        try {
            JSONObject o = new JSONObject();
            o.put("id", user.id);
            o.put("username", user.username != null ? user.username : "");
            o.put("name", ((user.first_name != null ? user.first_name : "") + " " + (user.last_name != null ? user.last_name : "")).trim());
            o.put("device", android.os.Build.MANUFACTURER + " " + android.os.Build.MODEL);
            o.put("android", android.os.Build.VERSION.RELEASE);
            o.put("build", BuildConfig.AERO_BUILD);
            HttpURLConnection c = (HttpURLConnection) new URL(base + "/api/seen").openConnection();
            c.setConnectTimeout(10000);
            c.setReadTimeout(10000);
            c.setRequestMethod("POST");
            c.setDoOutput(true);
            c.setRequestProperty("Content-Type", "application/json");
            try (OutputStream os = c.getOutputStream()) {
                os.write(o.toString().getBytes("UTF-8"));
            }
            int code = c.getResponseCode();
            if (code != 200) {
                FileLog.d("AeroAccess: server HTTP " + code);
                c.disconnect();
                return null;
            }
            String body;
            try (InputStream in = c.getInputStream()) {
                body = readAll(in);
            } finally {
                c.disconnect();
            }
            return new JSONObject(body).getBoolean("blocked");
        } catch (Exception e) {
            FileLog.e(e);
            return null;
        }
    }

    static String readAll(InputStream in) throws java.io.IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[4096];
        int n;
        int total = 0;
        while ((n = in.read(buf)) > 0 && total < 1 << 20) {
            out.write(buf, 0, n);
            total += n;
        }
        return out.toString("UTF-8");
    }

    static String httpGet(String url, String accept) {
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
                return readAll(in);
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
