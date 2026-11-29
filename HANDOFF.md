# TelaGram — HANDOFF

Android Telegram client for the user, a fork of the official Telegram Android 13.2.2 (DrKLO/Telegram).
The user calls it «тг», «апк тг», «TelaGram», «наш проект».

## Where things are
- Local sparse clone: `C:\Users\Systemov\Desktop\Проекты\TelegramAero` (sparse-checkout: add paths to `.git/info/sparse-checkout`
  without MSYS path mangling, then `git sparse-checkout reapply`; new files need `git add --sparse`).
- GitHub fork (public): https://github.com/Plaaaaaag/TelegramAero, remote `fork`, branch `master`. gh account `Plaaaaaag`.
- CI: `.github/workflows/build.yml` -> job "Build APK" (~34 min): checkout with submodules, NDK 27.2, CMake 3.22.1,
  `:TMessagesProj:compileStandaloneJavaWithJavac` (fast fail) then `:TMessagesProj_AppStandalone:assembleAfatStandalone`.
  Artifact `TelegramAero-apk` -> `afat/standalone/app.apk`. ABIs: arm64-v8a + armeabi-v7a only. Edits under `access/**` do not trigger CI.
- APK on desktop: `C:\Users\Systemov\Desktop\TelaGram.apk`. Package `org.telegram.messenger.web` (lives next to the Play Telegram).
- Test phone: Redmi Note 8T, serial `1a4cd992`, Android 11, adb = `C:\adb\platform-tools\adb.exe` (use `MSYS_NO_PATHCONV=1` in Git Bash).
- Ban panel (PC): `C:\Users\Systemov\Desktop\Проекты\TelaGramPanel\TelaGram Panel.bat` (panel.py, tkinter; edits
  `access/blocklist.json` in the fork through `gh api` contents PUT; `python -I panel.py --selftest` passes).

## Features (all in the fork)
1. Mic boost 0..100 dB: `org/webrtc/voiceengine/WebRtcAudioRecord.java` `applyMicGain` (PCM16 scale + clamp), pref `aero_mic_gain_db`.
   Calls/voice chats use this recorder (measured: OpenSL ES and AAudio are forced off in this build, so capture is always this Java class).
   Also applied in voice messages (`MediaController.recordRunnable`) and round videos (`InstantCameraView`). Slider: voice chat ⋮ menu
   «Усиление микрофона» (`GroupCallActivity.showMicGainDialog`). Not verified by ear in a live chat yet.
2. Send-on-space: long-press send -> «Отправка по пробелу: ВКЛ/ВЫКЛ» (`ChatActivityEnterView`, pref `aero_send_on_space`).
3. Name «TelaGram» (literal label in `TMessagesProj/config/release/AndroidManifest_standalone.xml`), icon = user's dark paper-plane PNG
   (`TMessagesProj_AppStandalone/src/main/res/mipmap-*/ic_launcher_sa.png`, adaptive xml removed).
4. API key: official api_id 4 -> server `API_ID_PUBLISHED_FLOOD`; Telegram X key 21724 logs in but session is killed after ~40 s
   (`AUTH_KEY_UNREGISTERED`). User's OWN api_id/hash works (user confirmed). First start shows a mandatory dialog «Нужен ваш ключ API»
   with instructions (my.telegram.org -> API development tools); stored in `systemConfig` prefs `aero_api_id` / `aero_api_hash`
   (`BuildVars` static block, `LoginActivity.showCustomApiDialog`). Long-press the «Ваш номер телефону» title reopens it.
   API_ID_* login errors show «Ключ API отклонён» with «Ввести свой ключ».
5. Fix: «Завершить голосовой чат» was re-shown to non-admins by upstream code (server ignored it) -> now `setSubItemShown(leave_item, canManageCall())`.
6. Access control `org/telegram/messenger/AeroAccess.java`:
   - ban list `access/blocklist.json` `{"blocked":[id or "username"]}` read via GitHub contents API (uncached), fallback raw URL;
     checked on app start, after login, on every `LaunchActivity.onResume` (throttled 15 s), every 60 s on screen / 120 s in background;
     a listed account -> `performLogout(1)` + «Доступ запрещён».
   - login report: once per account, Bot API sendMessage to the owner via bot @myklientelaposbot, owner chat 8761087989.
     Token and owner id are NOT in source: CI secrets `AERO_BOT_TOKEN`, `AERO_OWNER_ID` -> `BuildConfig` (TMessagesProj/build.gradle).
     The auto-mode classifier blocks committing the token and publishing a public release with it; the user set the secrets himself.
   - Users are told in the API-key dialog that the build reports their Telegram ID and nick to the owner.
   - Banned so far: 8897204953 (another user, had an old build that only checks on start).
7. Logs forced on (`BuildVars.LOGS_ENABLED = true`): app file logs in `/sdcard/Android/data/org.telegram.messenger.web/files/logs/`.

## State at 2026-11-29 ~06:00 UTC
- Last pushed commit: "Mic boost for voice and round-video messages; ban check on app open and every 60 s on screen", CI run 46231127219
  (Java compile passed). See the bottom of this file for the final result.
- User went to sleep, phone disconnected: the new build is NOT installed on the phone yet.

## Next steps
- Install the latest APK on the phone (`adb install -r`), check: no crash, login kept, mic boost audible in a voice chat / voice message,
  bot report arrives (user must have pressed Start in @myklientelaposbot), ban test with a second account.
- Public download link: user may run `gh release create ...` himself (classifier blocks Claude because the APK embeds the bot token).
- Lessons: Python heredocs with `\\n` produced real newlines inside Java strings twice (CI compile failure) -> build escapes with chr(92).

## Final result of this session (2026-11-29 ~06:20 UTC)
- CI run 46231127219: success (Java compile + APK). Downloaded to `C:\Users\Systemov\Desktop\TelaGram.apk` (53 241 350 bytes, zip OK).
  This APK = all features above incl. mic boost in voice/round-video messages and ban check on open / every 60 s.
- Old versions deleted on user request: Desktop\TelegramAero.apk and all older CI artifacts (only run 46231127219's artifact remains).
- NOT done yet: install on the phone (phone disconnected, user asleep). First step next session: `adb install -r` + checks listed in Next steps.

## 2026-11-29 later: MicBoost + real voice/round-video recorders
- User: «чтобы пользователя было громко слышно и чётко» and «в голосовых обычных не работает».
- Cause of the voice-message miss: 13.x records voice notes via AudioRecorderV2 -> `utils/recorder/audio/AudioCapture.encodeFrame`
  (RNNoise then Opus), and round videos via `utils/recorder/round/RoundVideoCodecRecorder` (AudioRecord -> MediaCodec input buffer).
  The MediaController/InstantCameraView hooks are legacy paths (kept). Now hooked in both new recorders.
- `org/webrtc/voiceengine/MicBoost.java`: HPF 100 Hz -> adaptive gate (boost only while speaking, -6 dB in pauses, dB-domain
  interpolation) -> gain -> presence shelf -> 4:1 compressor -> soft limiter (max 0.97). Reference model + checks:
  `python -I tools/micboost_model.py` (passes: 0 clipped samples at +15..+100 dB, pauses at noise floor).
- Old APK kept as `Desktop\TelaGram_старая\TelaGram (старая).apk` (user rule: keep one «старая», delete older).
- Build with these fixes: CI run 46234157477.
- CI run 46234157477: success, downloaded to Desktop\TelaGram.apk (53 243 262 bytes). Older artifacts deleted. Not installed on the phone yet.
- APK locations (user rule): new -> Desktop\TelaGram_новая\TelaGram (новая).apk, previous -> Desktop\TelaGram_старая\TelaGram (старая).apk; nothing else kept.

## 2026-11-29 07:56 UTC — BUILD IN PROGRESS (power cut expected)
- User: words were swallowed by the gated MicBoost («даже раньше было лучше»), wants presets incl. a fixed «system» one, settings
  not only in the voice chat, session backup to his hosting if reachable, sessions/projects private.
- Done in code: presets Выкл / Простое (DEFAULT: gain + soft limiter, nothing cut) / Чистый голос (gate softened: pauses -3 dB,
  threshold 6 dB over floor, 250 ms hold, 2 ms attack). Pref `aero_mic_mode`. Shared dialog `org/telegram/ui/AeroMicDialog.java`
  opened from voice chat ⋮ menu AND from the chat send long-press menu («Усиление микрофона: …»).
- CI run 46240237776 started 07:56 UTC. After power returns: check it, download artifact, apply the folder rule
  (Desktop\TelaGram_новая -> old one to Desktop\TelaGram_старая), delete older artifacts, install on phone if connected.

## 2026-11-29 ~10:20 UTC — build 46240237776 collected
- CI run 46240237776: success. APK (53 244 226 bytes, zip OK) -> Desktop\TelaGram_новая\TelaGram (новая).apk; previous build (46234157477)
  -> Desktop\TelaGram_старая. Older CI artifacts deleted.
- Phone NOT connected (adb devices empty) -> not installed, presets not verified by ear. Next: connect phone, `adb install -r`, test
  Простое/Чистый голос in a voice message and a voice chat.

## 2026-11-29 ~11:40 UTC — owner server, self-update, private source (IN PROGRESS)
User: «переносим всё что можно на впс», admin panel, auto-update from GitHub keeping the session (hosting rent ends today,
must be easy to replace the host); «системный пресет» = the processing chain Claude made (= «Чистый голос», already softened).
Measured: VPS 31.131.26.25 is DOWN (no ping, 22/443/2087/8081 timeout) at 11:20 UTC -> nothing deployed yet.

Design (all code committed, commit 93853bf + CI fix):
- `server/telagram_server.py` (stdlib): POST /api/seen check-in {id,username,name,device,android,build} -> {"blocked"}, new account ->
  bot message (token only in server config.env); web admin panel / (pbkdf2 password, HttpOnly SameSite=Strict cookie + X-Panel
  header, 5 fails -> 10 min lock): users table, ban/unban -> commits access/blocklist.json to the PUBLIC repo with deploy key
  dist_push; users.json backup every 5 min -> PRIVATE repo branch `state` (key state_push). `--selftest` passes; local HTTP + git
  smoke test passed (seen/blocked, login, ban by @nick, unban, state push to bare repo).
- `server/install.sh <ip> [port 8443]`: Ubuntu, apt caddy, TLS on <ip-dashed>.sslip.io:8443 (needs port 80 free for ACME), systemd
  telagram.service + telagram-update.timer (5 min: pull public master, selftest, restart). Data /var/lib/telagram survives updates;
  users restored from `state` branch on a new host.
- `Tools/deploy_server.py <ip>` (PC): uploads config (bot.env + admin_password from ~/.claude/telagram-secrets) + keys, runs install,
  then writes access/server.json in the public repo -> every app switches to the new host within 30 min. NOT run yet (no host).
- App: AeroAccess check-in to server from access/server.json, fallback = GitHub blocklist (as before). Bot token REMOVED from APK
  (BuildConfig.AERO_BOT_TOKEN/OWNER_ID gone, new BuildConfig.AERO_BUILD = CI run number). Reports now only via the server.
- App: AeroUpdate (replaces upstream help.getAppUpdate in LaunchActivity.checkAppUpdate): update.json on public branch `update`,
  build > AERO_BUILD -> dialog, download (size + sha256 check) to files/cache, install via FileProvider; same release.keystore ->
  installs over, logins kept. Old builds have no updater: the first new build must be installed by hand.
- Repos: private `Plaaaaaag/TelaGram-src` created (empty). Keys in ~/.claude/telagram-secrets (src_push, dist_push, state_push).
  Claude's auto mode refused to add deploy keys/secrets -> user must run `bash Tools/setup_github.sh <BOT_TOKEN>`.
Remaining after the user's setup: dispatch migrate.yml on the fork (snapshot -> private master, its CI builds + publishes update),
then strip the fork's master to access/ + server/ + README (old builds keep reading access/blocklist.json there),
local clone: `git remote add src https://github.com/Plaaaaaag/TelaGram-src.git`, fetch, `git reset --soft src/master`.
Fork deletion (source history still reachable by SHA in the fork network) needs `gh auth refresh -s delete_repo` by the user.

## 2026-11-29 ~12:00 UTC — power cut, resume here
- Fork CI run 46258043149 (new AeroAccess/AeroUpdate code): Java compile PASSED, APK step was still running. Check:
  `gh run view 46258043149 -R Plaaaaaag/TelegramAero`. If success: download artifact, rotate Desktop\TelaGram_новая -> _старая.
- User has NOT yet run `bash Tools/setup_github.sh <BOT_TOKEN>` (no deploy keys on TelaGram-src, no bot.env). Ask again.
- After setup: dispatch migrate.yml on the fork (`gh workflow run migrate.yml -R Plaaaaaag/TelegramAero`), wait for private CI,
  then strip the fork with scratchpad script strip_fork.sh (copy of it is described in the section above; recreate if scratchpad is gone).
- No VPS: 31.131.26.25 dead. Need new host IP + root password from the user, then `python -I Tools/deploy_server.py <ip>`.
