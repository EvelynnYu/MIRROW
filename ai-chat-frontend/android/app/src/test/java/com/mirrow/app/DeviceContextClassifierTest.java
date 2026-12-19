package com.mirrow.app;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotEquals;
import static org.junit.Assert.assertTrue;

public class DeviceContextClassifierTest {
    @Test
    public void faceDownRequiresStableGravityBeforeCommit() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateGravity(0f, 0f, -9.8f, 0L);
        assertNotEquals("face_down", classifier.getPosture());
        classifier.updateGravity(0f, 0f, -9.8f, 2_100L);
        assertEquals("face_down", classifier.getPosture());
    }

    @Test
    public void repeatedPostureKeepsSinceTimestamp() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateGravity(0f, 0f, 9.8f, 0L);
        classifier.updateGravity(0f, 0f, 9.8f, 2_100L);
        long since = classifier.getPostureSinceMs();
        classifier.updateGravity(0f, 0f, 9.8f, 4_200L);
        assertEquals(since, classifier.getPostureSinceMs());
    }

    @Test
    public void lightBucketsCoverSixIndoorAndOutdoorLevels() {
        float[] luxValues = {1.0f, 5.0f, 20.0f, 68.0f, 240.0f, 800.0f};
        String[] expected = {"pitch_dark", "dark", "dim", "indoor_soft", "indoor_bright", "outdoor"};
        for (int i = 0; i < luxValues.length; i++) {
            DeviceContextClassifier classifier = new DeviceContextClassifier();
            classifier.updateLight(luxValues[i], 100L);
            assertEquals(expected[i], classifier.getLightLevel());
            assertEquals(luxValues[i], classifier.getLightLux(), 0.01f);
            assertEquals("front", classifier.getLightSource());
        }
    }

    @Test
    public void briefLightDipDoesNotFlipAndSustainedChangeFlushes() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateLight(68f, 1_000L);
        assertEquals("indoor_soft", classifier.getLightLevel());

        // 短暂阴影遮挡 (< 3s) 后恢复，不切换档位
        classifier.updateLight(5f, 2_000L);
        assertEquals("indoor_soft", classifier.getLightLevel());
        assertEquals(2_000L, classifier.pendingLightRemainingMs(3_000L));
        classifier.updateLight(72f, 3_500L);
        assertEquals("indoor_soft", classifier.getLightLevel());
        assertEquals(-1L, classifier.pendingLightRemainingMs(3_500L));

        // 持续 >= 3s 时无需第二次传感器事件，flushPendingLight 即可结算
        classifier.updateLight(5f, 4_000L);
        assertFalse(classifier.flushPendingLight(6_999L));
        assertEquals("indoor_soft", classifier.getLightLevel());
        assertTrue(classifier.flushPendingLight(7_000L));
        assertEquals("dark", classifier.getLightLevel());
        assertEquals(5f, classifier.getLightLux(), 0.01f);
    }

    @Test
    public void lightHysteresisPreventsOscillationNearThreshold() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateLight(30f, 1_000L);
        assertEquals("dim", classifier.getLightLevel());

        // 略高于 raw 边界 35 lux，仍在 dim 滞后带 (< 42) 内
        classifier.updateLight(37f, 1_500L);
        assertEquals(-1L, classifier.pendingLightRemainingMs(1_500L));
        assertEquals("dim", classifier.getLightLevel());

        // 明确跃迁至 indoor_soft (>= 42) 才开启 3s 计时
        classifier.updateLight(50f, 2_000L);
        assertTrue(classifier.flushPendingLight(5_100L));
        assertEquals("indoor_soft", classifier.getLightLevel());

        // 略低于 raw 边界 35 lux，仍在 indoor_soft 滞后带 (>= 28) 内
        classifier.updateLight(32f, 6_000L);
        assertEquals(-1L, classifier.pendingLightRemainingMs(6_000L));
        assertEquals("indoor_soft", classifier.getLightLevel());
    }

    @Test
    public void dualSensorFusionUsesBrighterRearLight() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateLight(6f, 1_000L);
        assertEquals("dark", classifier.getLightLevel());
        assertEquals("front", classifier.getLightSource());

        classifier.updateRearLight(150f, 2_000L);
        assertTrue(classifier.flushPendingLight(5_000L));
        assertEquals("indoor_bright", classifier.getLightLevel());
        assertEquals(150f, classifier.getLightLux(), 0.01f);
        assertEquals(6f, classifier.getFrontLightLux(), 0.01f);
        assertEquals(150f, classifier.getRearLightLux(), 0.01f);
        assertEquals("rear", classifier.getLightSource());
    }

    @Test
    public void occludedFrontSensorPreservesLightLevelAndRecoversWhenUncovered() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateLight(80f, 1_000L);
        assertEquals("indoor_soft", classifier.getLightLevel());

        classifier.updateProximity(0f, 5f, 1_500L);
        classifier.updateLight(1f, 2_000L);
        assertTrue(classifier.isLightOccluded());
        assertEquals("indoor_soft", classifier.getLightLevel());
        assertEquals(-1L, classifier.pendingLightRemainingMs(6_000L));

        // 解除靠近遮挡且照度恢复时自动解除 occluded
        classifier.updateLight(90f, 3_000L);
        classifier.updateProximity(5f, 5f, 3_500L);
        assertFalse(classifier.isLightOccluded());
        assertEquals("indoor_soft", classifier.getLightLevel());
        assertEquals(90f, classifier.getLightLux(), 0.01f);
    }

    @Test
    public void faceDownOccludesSingleFrontSensorButAllowsRearLightFallback() {
        DeviceContextClassifier singleSensor = new DeviceContextClassifier();
        singleSensor.updateLight(150f, 1_000L);
        singleSensor.updateGravity(0f, 0f, -9.8f, 1_100L);
        singleSensor.updateGravity(0f, 0f, -9.8f, 3_200L);
        assertEquals("face_down", singleSensor.getPosture());

        singleSensor.updateLight(3f, 3_500L);
        assertTrue(singleSensor.isLightOccluded());
        assertEquals("indoor_bright", singleSensor.getLightLevel());

        // 翻回正面后解除遮挡并在 3s 后结算新照度
        singleSensor.updateLight(140f, 4_000L);
        singleSensor.updateGravity(0f, 0f, 9.8f, 4_100L);
        singleSensor.updateGravity(0f, 0f, 9.8f, 6_200L);
        assertFalse(singleSensor.isLightOccluded());

        // 双光感扣放时后置光感有效（非近距极暗）不会被判为遮挡
        DeviceContextClassifier dualSensor = new DeviceContextClassifier();
        dualSensor.updateLight(150f, 1_000L);
        dualSensor.updateGravity(0f, 0f, -9.8f, 1_100L);
        dualSensor.updateGravity(0f, 0f, -9.8f, 3_200L);
        dualSensor.updateLight(3f, 3_300L);
        dualSensor.updateRearLight(160f, 3_400L);
        assertFalse(dualSensor.isLightOccluded());
        assertEquals("rear", dualSensor.getLightSource());
        assertEquals(160f, dualSensor.getLightLux(), 0.01f);
    }

    @Test
    public void invalidLightReadingsAndScreenOffStateAreHandledSafely() {
        DeviceContextClassifier classifier = new DeviceContextClassifier();
        classifier.updateLight(Float.NaN, 100L);
        classifier.updateLight(Float.POSITIVE_INFINITY, 200L);
        classifier.updateLight(-5f, 300L);
        assertEquals("unknown", classifier.getLightLevel());
        assertEquals(-1f, classifier.getLightLux(), 0.01f);

        classifier.updateLight(50f, 400L);
        classifier.updateProximity(0f, 5f, 500L);
        classifier.updateLight(1f, 600L);
        assertTrue(classifier.isLightOccluded());

        classifier.updateScreen(false, 700L);
        assertFalse(classifier.isLightOccluded());
        assertEquals(-1L, classifier.pendingLightRemainingMs(700L));
    }
}
