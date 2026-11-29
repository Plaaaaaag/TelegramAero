package org.telegram.messenger;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import org.json.JSONObject;
import org.telegram.ui.ActionBar.AlertDialog;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;
import java.util.Locale;

// TelaGram self-update from GitHub, replaces upstream's help.getAppUpdate (that one would offer the official Telegram APK).
// CI publishes update.json + TelaGram.apk to the public repo branch "update". Every build is signed with the same
// TMessagesProj/config/release.keystore, so Android installs it over the old one and keeps all data: logins, chats, settings.
public class AeroUpdate {

    public static final String UPDATE_URL = "https://raw.githubusercontent.com/Plaaaaaag/TelegramAero/update/update.json";
    private static final long CHECK_EVERY_MS = 3 * 3600_000L;
    private static final long MAX_APK = 200L << 20;
    private static long lastCheckAt;
    private static volatile boolean busy;
    private static volatile boolean cancelled;

    public static class Info {
        public int build;
        public String url;
        public String sha256;
        public long size;
        public String notes;
    }

    // pure: update.json -> Info, or null when the file is malformed or points somewhere other than GitHub
    static Info parse(String json) {
        try {
            JSONObject o = new JSONObject(json);
            Info i = new Info();
            i.build = o.getInt("build");
            i.url = o.getString("url");
            i.sha256 = o.getString("sha256").toLowerCase(Locale.US);
            i.size = o.getLong("size");
            i.notes = o.optString("notes", "");
            if (i.notes.length() > 500) {
                i.notes = i.notes.substring(0, 500);
            }
            String host = Uri.parse(i.url).getHost();
            boolean github = "github.com".equals(host) || "raw.githubusercontent.com".equals(host) || "objects.githubusercontent.com".equals(host);
            if (i.build <= 0 || !i.url.startsWith("https://") || !github || !i.sha256.matches("[0-9a-f]{64}") || i.size <= 0 || i.size > MAX_APK) {
                return null;
            }
            return i;
        } catch (Exception e) {
            return null;
        }
    }

    // force = "check for updates" pressed by the user; done runs on the UI thread when nothing is shown
    public static void check(Activity activity, boolean force, Runnable done) {
        if (busy || (!force && Math.abs(System.currentTimeMillis() - lastCheckAt) < CHECK_EVERY_MS)) {
            if (done != null) {
                done.run();
            }
            return;
        }
        lastCheckAt = System.currentTimeMillis();
        Utilities.globalQueue.postRunnable(() -> {
            String body = AeroAccess.httpGet(UPDATE_URL + "?t=" + System.currentTimeMillis() / 60000, null);
            Info info = body != null ? parse(body) : null;
            AndroidUtilities.runOnUIThread(() -> {
                if (done != null) {
                    done.run();
                }
                if (activity.isFinishing()) {
                    return;
                }
                if (info != null && info.build > BuildConfig.AERO_BUILD) {
                    offer(activity, info);
                } else if (force) {
                    Toast.makeText(activity, info == null ? "Не удалось проверить обновления" : "У вас последняя версия TelaGram (сборка " + BuildConfig.AERO_BUILD + ")", Toast.LENGTH_SHORT).show();
                }
            });
        });
    }

    private static void offer(Activity activity, Info info) {
        AlertDialog.Builder b = new AlertDialog.Builder(activity);
        b.setTitle("Обновление TelaGram");
        b.setMessage(String.format(Locale.US, "Доступна сборка %d (у вас %d), %.1f МБ.%s\n\nУстановится поверх, вход и чаты сохранятся.",
                info.build, BuildConfig.AERO_BUILD, info.size / 1048576.0, info.notes.isEmpty() ? "" : "\n\n" + info.notes));
        b.setPositiveButton("Обновить", (d, w) -> download(activity, info));
        b.setNegativeButton("Позже", null);
        b.show();
    }

    private static File apkFile() {
        File dir = new File(ApplicationLoader.applicationContext.getFilesDir(), "cache"); // provider_paths: files-path "cache"
        dir.mkdirs();
        return new File(dir, "telagram_update.apk");
    }

    private static void download(Activity activity, Info info) {
        File f = apkFile();
        if (f.length() == info.size && info.sha256.equals(sha256(f))) {
            install(activity, f); // already downloaded, e.g. user came back from the "unknown apps" setting
            return;
        }
        busy = true;
        cancelled = false;
        AlertDialog progress = new AlertDialog.Builder(activity)
                .setTitle("Загрузка обновления")
                .setMessage("0%")
                .setNegativeButton("Отмена", (d, w) -> cancelled = true)
                .create();
        progress.setCanCancel(false);
        progress.show();
        Utilities.globalQueue.postRunnable(() -> {
            String error = null;
            try {
                HttpURLConnection c = (HttpURLConnection) new URL(info.url).openConnection();
                c.setConnectTimeout(15000);
                c.setReadTimeout(30000);
                if (c.getResponseCode() != 200) {
                    throw new java.io.IOException("HTTP " + c.getResponseCode());
                }
                MessageDigest md = MessageDigest.getInstance("SHA-256");
                long got = 0;
                int lastPct = -1;
                try (InputStream in = c.getInputStream(); FileOutputStream out = new FileOutputStream(f)) {
                    byte[] buf = new byte[64 * 1024];
                    int n;
                    while ((n = in.read(buf)) > 0) {
                        if (cancelled) {
                            throw new java.io.IOException("cancelled");
                        }
                        got += n;
                        if (got > info.size) {
                            throw new java.io.IOException("file is bigger than update.json says");
                        }
                        out.write(buf, 0, n);
                        md.update(buf, 0, n);
                        int pct = (int) (got * 100 / info.size);
                        if (pct != lastPct) {
                            lastPct = pct;
                            AndroidUtilities.runOnUIThread(() -> progress.setMessage(pct + "%"));
                        }
                    }
                } finally {
                    c.disconnect();
                }
                if (got != info.size || !info.sha256.equals(hex(md.digest()))) {
                    throw new java.io.IOException("checksum mismatch");
                }
            } catch (Exception e) {
                FileLog.e(e);
                f.delete();
                error = cancelled ? null : e.getMessage();
            }
            final String err = error;
            AndroidUtilities.runOnUIThread(() -> {
                busy = false;
                progress.dismiss();
                if (cancelled || activity.isFinishing()) {
                    return;
                }
                if (err != null) {
                    Toast.makeText(activity, "Ошибка загрузки: " + err, Toast.LENGTH_LONG).show();
                } else {
                    install(activity, f);
                }
            });
        });
    }

    private static void install(Activity activity, File f) {
        try {
            if (Build.VERSION.SDK_INT >= 26 && !activity.getPackageManager().canRequestPackageInstalls()) {
                Toast.makeText(activity, "Разреши TelaGram устанавливать приложения и нажми «Обновить» ещё раз", Toast.LENGTH_LONG).show();
                activity.startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + activity.getPackageName())));
                lastCheckAt = 0; // offer again on the next resume
                return;
            }
            Intent i = new Intent(Intent.ACTION_VIEW);
            i.setDataAndType(FileProvider.getUriForFile(activity, ApplicationLoader.getApplicationId() + ".provider", f), "application/vnd.android.package-archive");
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION | Intent.FLAG_ACTIVITY_NEW_TASK);
            activity.startActivity(i);
        } catch (Exception e) {
            FileLog.e(e);
            Toast.makeText(activity, "Не удалось открыть установщик: " + e.getMessage(), Toast.LENGTH_LONG).show();
        }
    }

    private static String sha256(File f) {
        try (InputStream in = new FileInputStream(f)) {
            MessageDigest md = MessageDigest.getInstance("SHA-256");
            byte[] buf = new byte[64 * 1024];
            int n;
            while ((n = in.read(buf)) > 0) {
                md.update(buf, 0, n);
            }
            return hex(md.digest());
        } catch (Exception e) {
            return "";
        }
    }

    private static String hex(byte[] d) {
        StringBuilder sb = new StringBuilder();
        for (byte x : d) {
            sb.append(String.format(Locale.US, "%02x", x));
        }
        return sb.toString();
    }
}
