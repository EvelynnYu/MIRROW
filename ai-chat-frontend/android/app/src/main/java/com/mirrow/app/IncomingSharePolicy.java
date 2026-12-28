package com.mirrow.app;

import android.content.ClipData;
import android.content.ContentResolver;
import android.content.Context;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.util.Base64;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;

/** 接收来自其他 Android 应用「分享到 MIRROW」的内容并暂存为一次性草稿。 */
public final class IncomingSharePolicy {
    private static final String TAG = "MIRROW_Share";
    public static final int MAX_TEXT_CHARS = 20000;
    public static final int MAX_IMAGES = 6;
    public static final int MAX_IMAGE_BYTES = 15 * 1024 * 1024;

    private static final Object LOCK = new Object();
    private static JSONObject pendingShare = null;
    private static int lastIntentHash = 0;

    private IncomingSharePolicy() {}

    public static String combineSharedText(String subject, String text) {
        String cleanSubject = subject == null ? "" : subject.trim();
        String cleanText = text == null ? "" : text.trim();
        String combined;
        if (cleanSubject.isEmpty()) {
            combined = cleanText;
        } else if (cleanText.isEmpty() || cleanText.startsWith(cleanSubject)) {
            combined = cleanText.isEmpty() ? cleanSubject : cleanText;
        } else {
            combined = cleanSubject + "\n" + cleanText;
        }
        if (combined.length() > MAX_TEXT_CHARS) {
            return combined.substring(0, MAX_TEXT_CHARS);
        }
        return combined;
    }

    public static boolean isSupportedImageMime(String mime) {
        if (mime == null) return false;
        String lower = mime.trim().toLowerCase(Locale.ROOT);
        return lower.startsWith("image/");
    }

    public static boolean isShareIntent(Intent intent) {
        if (intent == null) return false;
        String action = intent.getAction();
        return Intent.ACTION_SEND.equals(action) || Intent.ACTION_SEND_MULTIPLE.equals(action);
    }

    @SuppressWarnings("deprecation")
    public static List<Uri> extractImageUris(Intent intent) {
        List<Uri> uris = new ArrayList<>();
        if (intent == null) return uris;
        String action = intent.getAction();
        if (Intent.ACTION_SEND.equals(action)) {
            Uri uri = intent.getParcelableExtra(Intent.EXTRA_STREAM);
            if (uri != null) uris.add(uri);
        } else if (Intent.ACTION_SEND_MULTIPLE.equals(action)) {
            ArrayList<Uri> list = intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM);
            if (list != null) {
                for (Uri uri : list) {
                    if (uri != null) {
                        uris.add(uri);
                        if (uris.size() >= MAX_IMAGES) break;
                    }
                }
            }
        }
        if (uris.isEmpty() && intent.getClipData() != null) {
            ClipData clip = intent.getClipData();
            for (int i = 0; i < clip.getItemCount() && uris.size() < MAX_IMAGES; i++) {
                Uri u = clip.getItemAt(i).getUri();
                if (u != null) uris.add(u);
            }
        }
        return uris;
    }

    public static boolean capture(Context context, Intent intent) {
        if (context == null || !isShareIntent(intent)) return false;
        int identity = System.identityHashCode(intent);
        synchronized (LOCK) {
            if (identity == lastIntentHash && pendingShare != null) {
                return false;
            }
        }

        String text = combineSharedText(
            intent.getStringExtra(Intent.EXTRA_SUBJECT),
            intent.getStringExtra(Intent.EXTRA_TEXT)
        );
        JSONArray images = new JSONArray();
        ContentResolver resolver = context.getContentResolver();
        List<Uri> uris = extractImageUris(intent);
        for (int i = 0; i < uris.size(); i++) {
            Uri uri = uris.get(i);
            try {
                String mime = resolver.getType(uri);
                if (mime == null || mime.isEmpty()) mime = "image/jpeg";
                if (!isSupportedImageMime(mime)) continue;
                byte[] bytes = readBounded(resolver, uri, MAX_IMAGE_BYTES);
                if (bytes == null || bytes.length == 0) continue;
                String b64 = Base64.encodeToString(bytes, Base64.NO_WRAP);
                JSONObject img = new JSONObject();
                img.put("name", queryDisplayName(resolver, uri, i));
                img.put("mimeType", mime);
                img.put("dataUrl", "data:" + mime + ";base64," + b64);
                images.put(img);
            } catch (Exception e) {
                Log.w(TAG, "读取分享图片失败: " + e.getClass().getSimpleName());
            }
        }

        if (text.isEmpty() && images.length() == 0) {
            return false;
        }
        try {
            JSONObject payload = new JSONObject();
            payload.put("shareId", "share_" + System.currentTimeMillis());
            payload.put("text", text);
            payload.put("images", images);
            synchronized (LOCK) {
                pendingShare = payload;
                lastIntentHash = identity;
            }
            // 清除 Intent action 避免 Activity 重建时重复吞入同一条分享
            intent.setAction(Intent.ACTION_MAIN);
            return true;
        } catch (Exception e) {
            Log.w(TAG, "封装分享内容失败: " + e.getClass().getSimpleName());
            return false;
        }
    }

    public static JSONObject consumePending() {
        synchronized (LOCK) {
            JSONObject result = pendingShare;
            pendingShare = null;
            return result;
        }
    }

    private static byte[] readBounded(ContentResolver resolver, Uri uri, int maxBytes) throws Exception {
        try (InputStream in = resolver.openInputStream(uri)) {
            if (in == null) return null;
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            int total = 0;
            int read;
            while ((read = in.read(buf)) != -1) {
                total += read;
                if (total > maxBytes) {
                    return null;
                }
                out.write(buf, 0, read);
            }
            return out.toByteArray();
        }
    }

    private static String queryDisplayName(ContentResolver resolver, Uri uri, int index) {
        try (Cursor cursor = resolver.query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) {
                int col = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                if (col >= 0) {
                    String name = cursor.getString(col);
                    if (name != null && !name.trim().isEmpty()) {
                        return name.trim();
                    }
                }
            }
        } catch (Exception ignored) {}
        return "shared_image_" + (index + 1) + ".jpg";
    }
}
