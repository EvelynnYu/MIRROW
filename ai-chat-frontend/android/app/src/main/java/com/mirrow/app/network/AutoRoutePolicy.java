package com.mirrow.app.network;

import java.net.URI;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/** 纯路由策略：按当前网络传输类型排序家庭 LAN 与远程 Tailscale 候选端点。 */
public final class AutoRoutePolicy {
    public enum EndpointKind {
        LAN,
        TAILSCALE,
        OTHER,
    }

    private AutoRoutePolicy() {}

    public static EndpointKind classify(String rawUrl) {
        if (rawUrl == null || rawUrl.trim().isEmpty()) {
            return EndpointKind.OTHER;
        }
        try {
            URI uri = URI.create(rawUrl.trim());
            String host = uri.getHost();
            if (host == null || host.isEmpty()) {
                return EndpointKind.OTHER;
            }
            String lower = host.toLowerCase(Locale.ROOT);
            if (lower.endsWith(".ts.net")) {
                return EndpointKind.TAILSCALE;
            }
            int[] octets = parseIpv4(lower);
            if (octets != null) {
                int a = octets[0];
                int b = octets[1];
                if (a == 100 && b >= 64 && b <= 127) {
                    return EndpointKind.TAILSCALE;
                }
                if (a == 10 || (a == 192 && b == 168) || (a == 172 && b >= 16 && b <= 31)) {
                    return EndpointKind.LAN;
                }
            }
        } catch (Exception ignored) {
            return EndpointKind.OTHER;
        }
        return EndpointKind.OTHER;
    }

    public static List<String> orderedCandidates(
        List<String> candidates,
        boolean hasWifi,
        boolean hasCellular,
        boolean hasVpn
    ) {
        List<String> unique = new ArrayList<>();
        Set<String> seen = new LinkedHashSet<>();
        if (candidates != null) {
            for (String item : candidates) {
                if (item == null) continue;
                String trimmed = item.trim();
                if (!trimmed.isEmpty() && seen.add(trimmed)) {
                    unique.add(trimmed);
                }
            }
        }
        if (unique.size() <= 1) {
            return unique;
        }

        List<String> lan = new ArrayList<>();
        List<String> tailscale = new ArrayList<>();
        List<String> other = new ArrayList<>();
        for (String item : unique) {
            switch (classify(item)) {
                case LAN:
                    lan.add(item);
                    break;
                case TAILSCALE:
                    tailscale.add(item);
                    break;
                default:
                    other.add(item);
                    break;
            }
        }

        List<String> ordered = new ArrayList<>(unique.size());
        if (hasWifi) {
            ordered.addAll(lan);
            ordered.addAll(tailscale);
            ordered.addAll(other);
        } else if (hasCellular || hasVpn) {
            ordered.addAll(tailscale);
            ordered.addAll(other);
            ordered.addAll(lan);
        } else {
            ordered.addAll(tailscale);
            ordered.addAll(lan);
            ordered.addAll(other);
        }
        return ordered;
    }

    public static String selectPreferred(
        List<String> candidates,
        boolean hasWifi,
        boolean hasCellular,
        boolean hasVpn
    ) {
        List<String> ordered = orderedCandidates(candidates, hasWifi, hasCellular, hasVpn);
        return ordered.isEmpty() ? "" : ordered.get(0);
    }

    public static String routeReason(
        boolean hasWifi,
        boolean hasCellular,
        boolean hasVpn,
        String selectedUrl
    ) {
        if (hasWifi && classify(selectedUrl) == EndpointKind.LAN) {
            return "wifi_lan";
        }
        if (!hasWifi && (hasCellular || hasVpn)) {
            return hasVpn ? "outdoor_vpn" : "outdoor_cellular";
        }
        if (hasVpn) {
            return "vpn_active";
        }
        return hasWifi ? "wifi_fallback" : "fallback";
    }

    private static int[] parseIpv4(String host) {
        String[] parts = host.split("\\.");
        if (parts.length != 4) return null;
        int[] nums = new int[4];
        for (int i = 0; i < 4; i++) {
            try {
                int v = Integer.parseInt(parts[i]);
                if (v < 0 || v > 255) return null;
                nums[i] = v;
            } catch (NumberFormatException e) {
                return null;
            }
        }
        return nums;
    }
}
