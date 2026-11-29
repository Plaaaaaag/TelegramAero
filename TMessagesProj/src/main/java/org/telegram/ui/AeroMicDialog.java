package org.telegram.ui;

import android.content.Context;
import android.graphics.drawable.GradientDrawable;
import android.util.TypedValue;
import android.view.Gravity;
import android.widget.LinearLayout;
import android.widget.SeekBar;
import android.widget.TextView;

import org.telegram.messenger.AndroidUtilities;
import org.telegram.ui.ActionBar.AlertDialog;
import org.telegram.ui.ActionBar.Theme;
import org.telegram.ui.Components.LayoutHelper;
import org.webrtc.voiceengine.WebRtcAudioRecord;

import java.util.Locale;

// Aero: one mic-boost settings dialog for the voice chat menu and the chat send menu.
// Presets: Выкл / Простое (gain + soft limiter, never cuts words) / Чистый голос (filters + gentle expander + compressor).
public class AeroMicDialog {

    private static final String[] MODE_NAMES = {"Выкл", "Простое", "Чистый голос"};
    private static final String[] MODE_HINTS = {
            "Микрофон без обработки.",
            "Просто громче. Пики сглаживаются без хрипа, слова не обрезаются. Рекомендуется +10…+25 дБ.",
            "Срез гула, подъём разборчивости, выравнивание громкости. Рекомендуется +10…+20 дБ."
    };

    public static String summary() {
        int mode = WebRtcAudioRecord.getMicMode();
        float db = WebRtcAudioRecord.getMicGainDb();
        if (mode == WebRtcAudioRecord.MIC_MODE_OFF || db <= 0) {
            return "Выкл";
        }
        return String.format(Locale.US, "%s, +%d дБ", MODE_NAMES[mode], Math.round(db));
    }

    public static void show(Context context, Theme.ResourcesProvider rp, boolean voip, Runnable onChange) {
        final int textColor = voip ? Theme.getColor(Theme.key_voipgroup_nameText) : Theme.getColor(Theme.key_dialogTextBlack, rp);
        final int hintColor = voip ? Theme.getColor(Theme.key_voipgroup_lastSeenText) : Theme.getColor(Theme.key_windowBackgroundWhiteGrayText, rp);
        final int accent = voip ? Theme.getColor(Theme.key_voipgroup_listeningText) : Theme.getColor(Theme.key_featuredStickers_addButton, rp);

        LinearLayout layout = new LinearLayout(context);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setPadding(AndroidUtilities.dp(24), AndroidUtilities.dp(8), AndroidUtilities.dp(24), 0);

        LinearLayout chips = new LinearLayout(context);
        chips.setOrientation(LinearLayout.HORIZONTAL);
        TextView[] chipViews = new TextView[MODE_NAMES.length];

        TextView valueView = new TextView(context);
        valueView.setTextColor(textColor);
        valueView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 18);
        valueView.setGravity(Gravity.CENTER);

        SeekBar seekBar = new SeekBar(context);
        seekBar.setMax((int) WebRtcAudioRecord.MIC_GAIN_MAX_DB);
        seekBar.setProgress(Math.round(WebRtcAudioRecord.getMicGainDb()));

        TextView hintView = new TextView(context);
        hintView.setTextColor(hintColor);
        hintView.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 13);

        Runnable refresh = () -> {
            int mode = WebRtcAudioRecord.getMicMode();
            for (int i = 0; i < chipViews.length; i++) {
                boolean sel = i == mode;
                GradientDrawable bg = new GradientDrawable();
                bg.setCornerRadius(AndroidUtilities.dp(16));
                if (sel) {
                    bg.setColor(accent);
                } else {
                    bg.setColor(0);
                    bg.setStroke(AndroidUtilities.dp(1), accent);
                }
                chipViews[i].setBackground(bg);
                chipViews[i].setTextColor(sel ? 0xffffffff : accent);
            }
            boolean on = mode != WebRtcAudioRecord.MIC_MODE_OFF;
            seekBar.setEnabled(on);
            seekBar.setAlpha(on ? 1f : 0.4f);
            valueView.setText(on ? String.format(Locale.US, "+%d дБ", seekBar.getProgress()) : "Без усиления");
            hintView.setText(MODE_HINTS[mode] + "\nДействует в звонках, голосовых чатах, голосовых сообщениях и кружочках.");
            if (onChange != null) {
                onChange.run();
            }
        };

        for (int i = 0; i < MODE_NAMES.length; i++) {
            final int mode = i;
            TextView chip = new TextView(context);
            chip.setText(MODE_NAMES[i]);
            chip.setTextSize(TypedValue.COMPLEX_UNIT_DIP, 14);
            chip.setGravity(Gravity.CENTER);
            chip.setPadding(AndroidUtilities.dp(8), AndroidUtilities.dp(7), AndroidUtilities.dp(8), AndroidUtilities.dp(7));
            chip.setOnClickListener(v -> {
                WebRtcAudioRecord.setMicMode(mode);
                refresh.run();
            });
            chipViews[i] = chip;
            chips.addView(chip, LayoutHelper.createLinear(0, LayoutHelper.WRAP_CONTENT, 1f, i == 0 ? 0 : 6, 0, 0, 0));
        }

        seekBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar bar, int progress, boolean fromUser) {
                WebRtcAudioRecord.setMicGainDb(progress);
                refresh.run();
            }

            @Override
            public void onStartTrackingTouch(SeekBar bar) {
            }

            @Override
            public void onStopTrackingTouch(SeekBar bar) {
            }
        });

        layout.addView(chips, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, 0, 4, 0, 12));
        layout.addView(valueView, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT));
        layout.addView(seekBar, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, 0, 8, 0, 8));
        layout.addView(hintView, LayoutHelper.createLinear(LayoutHelper.MATCH_PARENT, LayoutHelper.WRAP_CONTENT, 0, 0, 0, 8));
        refresh.run();

        AlertDialog.Builder builder = new AlertDialog.Builder(context, voip ? null : rp);
        builder.setTitle("Усиление микрофона");
        builder.setView(layout);
        if (voip) {
            builder.setDialogButtonColorKey(Theme.key_voipgroup_listeningText);
        }
        builder.setPositiveButton("Готово", null);
        AlertDialog dialog = builder.create();
        if (voip) {
            dialog.setBackgroundColor(Theme.getColor(Theme.key_voipgroup_dialogBackground));
        }
        dialog.show();
        if (voip) {
            dialog.setTextColor(Theme.getColor(Theme.key_voipgroup_actionBarItems));
        }
    }
}
