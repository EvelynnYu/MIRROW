import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

test('messageSourceLabel formats official Vertex/AI Studio/DeepSeek stations and Gemini Helium', async () => {
  const server = await createServer({
    cacheDir: 'node_modules/.vite-source-label-tests',
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false },
    appType: 'custom',
  });
  try {
    const { messageSourceLabel } = await server.ssrLoadModule('/src/lib/messageSourceLabel.ts');
    assert.equal(
      messageSourceLabel({
        station_id: 'google_vertex_official',
        station_name: 'Google Vertex AI',
        model: 'google/gemini-helium',
        model_label: 'Gemini 4 Helium',
      }),
      'Google Vertex 赠金 · Gemini Helium',
    );
    assert.equal(
      messageSourceLabel({
        station_id: 'google_aistudio_official',
        station_name: 'Google AI Studio',
        model: 'gemini-4-helium',
        model_label: 'Gemini 4 Helium',
      }),
      'Google AI Studio 赠金 · Gemini Helium',
    );
    assert.equal(
      messageSourceLabel({
        station_id: 'deepseek_direct',
        station_name: 'DeepSeek 官方',
        model: 'deepseek-v4-flash-vision-exp',
        model_label: 'DeepSeek V4 Flash',
      }),
      'DeepSeek 官方 · deepseek-v4-flash-vision-exp',
    );
  } finally {
    await server.close();
  }
});

test('PrivacyTrustedSettings renders master toggle, default chains, and muted state; stationForSave keeps trusted and strips default_trusted', async () => {
  const server = await createServer({
    cacheDir: 'node_modules/.vite-source-label-tests',
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false },
    appType: 'custom',
  });
  try {
    const { default: Panel } = await server.ssrLoadModule('/src/components/api-sources/PrivacyTrustedSettings.tsx');
    const { stationForSave } = await server.ssrLoadModule('/src/components/api-sources/sourceCredentials.ts');

    const config = {
      revision: 'rev-1',
      stations: [
        { id: 'custom_relay', name: '示例站点', base_url: 'https://relay.example.invalid/v1', protocol: 'openai-chat', key_env: 'RELAY_API_KEY', enabled: true, trusted: false, default_trusted: false, models: [] },
        { id: 'deepseek_direct', name: 'DeepSeek 官方', base_url: 'https://api.deepseek.invalid/v1', protocol: 'openai-chat', key_env: 'DS_KEY', enabled: true, trusted: true, default_trusted: true, models: [] },
      ],
      chains: {},
      overrides: {},
      timeout_seconds: 90,
      groups: [],
      profiles: {},
      privacy_protection: {
        enabled: true,
        mask_gps_address: true,
        mask_pc_window_title: true,
        mask_phone_notifications: true,
        mask_delivery_branch: true,
        outbound_pii_redact: true,
        strip_image_exif: true,
      },
      trusted_media: {
        trust_google_official: true,
        visual_enabled: true,
        protect_camera: true,
        protect_screenshots: false,
        visual_sources: [
          'profile:google-vertex-gemini-4-helium',
          'profile:google-aistudio-gemini-4-helium',
          'profile:deepseek-flash',
        ],
        visual_fallback: 'block',
        audio_enabled: true,
        audio_sources: [
          'profile:google-vertex-gemini-4-helium',
          'profile:google-aistudio-gemini-4-helium',
        ],
        audio_fallback: 'transcript',
      },
      trusted_media_catalog: {
        active_main_profile: {
          id: 'custom-gemini-carbon',
          label: '示例站点 · Gemini Carbon',
          station_id: 'custom_relay',
          station_name: '示例站点',
          trusted: false,
        },
        trusted_station_count: 3,
        choices: [
          { id: 'profile:google-vertex-gemini-4-helium', kind: 'profile', label: 'Gemini 4 Helium', group_id: 'g1', group_label: 'Gemini Helium', source_label: 'Google Vertex 赠金', billing_label: '官方赠金', station_id: 'google_vertex_official', station_name: 'Google Vertex AI', model: 'google/gemini-helium', family: 'Gemini', available: true, trusted: true, supports_vision: true, supports_audio: true },
          { id: 'profile:google-aistudio-gemini-4-helium', kind: 'profile', label: 'Gemini 4 Helium', group_id: 'g1', group_label: 'Gemini Helium', source_label: 'Google AI Studio 赠金', billing_label: '官方赠金', station_id: 'google_aistudio_official', station_name: 'Google AI Studio', model: 'gemini-helium', family: 'Gemini', available: true, trusted: true, supports_vision: true, supports_audio: true },
          { id: 'profile:deepseek-flash', kind: 'profile', label: 'DeepSeek V4 Flash', group_id: 'g2', group_label: 'DS Flash', source_label: 'DeepSeek 官方', billing_label: '官方余额', station_id: 'deepseek_direct', station_name: 'DeepSeek 官方', model: 'deepseek-v4-flash-vision-exp', family: 'DeepSeek', available: true, trusted: true, supports_vision: true, supports_audio: false },
        ],
      },
    };

    const onChange = () => {};
    const markupOn = renderToStaticMarkup(React.createElement(Panel, { config, disabled: false, onChange }));
    assert.ok(markupOn.includes('启用中转站隐私脱敏总开关'));
    assert.ok(markupOn.includes('主渠道未标记信任'));
    assert.ok(markupOn.includes('Google Vertex 赠金 · Gemini 4 Helium'));
    assert.ok(markupOn.includes('Google AI Studio 赠金 · Gemini 4 Helium'));
    assert.ok(markupOn.includes('DeepSeek 官方 · DeepSeek V4 Flash'));
    assert.ok(!markupOn.includes('api-privacy-muted'));

    const offConfig = { ...config, privacy_protection: { ...config.privacy_protection, enabled: false } };
    const markupOff = renderToStaticMarkup(React.createElement(Panel, { config: offConfig, disabled: false, onChange }));
    assert.ok(markupOff.includes('api-privacy-muted'));

    const savedTrusted = stationForSave(config.stations[1]);
    assert.equal('default_trusted' in savedTrusted, false);
    assert.equal(savedTrusted.trusted, true);

    const savedUntrusted = stationForSave(config.stations[0]);
    assert.equal('default_trusted' in savedUntrusted, false);
    assert.equal(savedUntrusted.trusted, false);
  } finally {
    await server.close();
  }
});
