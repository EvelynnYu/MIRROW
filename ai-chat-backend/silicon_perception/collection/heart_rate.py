"""心率数据源 — 小米手环 7"""

import logging
from typing import Optional
from datetime import datetime

from .base import DataSource, DataPoint

logger = logging.getLogger(__name__)


class HeartRateSource(DataSource):
    """心率数据源，读取手机端同步的小米手环 7 最新心率记录"""

    name = "heart_rate"

    def __init__(self):
        self._last_success_time: Optional[str] = None
        # 从 health_snapshots 恢复最近一次心率（重启后不用等下一个采集周期）
        try:
            from silicon_perception.recording.health_store import get_store
            conn = get_store()._get_conn()
            row = conn.execute(
                "SELECT heart_rate_measured_at FROM health_snapshots "
                "WHERE heart_rate IS NOT NULL AND heart_rate_measured_at IS NOT NULL "
                "ORDER BY heart_rate_measured_at DESC LIMIT 1"
            ).fetchone()
            if row:
                self._last_success_time = row["heart_rate_measured_at"]
        except Exception:
            pass

    @property
    def connection_state(self) -> str:
        try:
            from miband.store import overview
            band = overview().get("heart_rate")
            if band and not band.get("stale"):
                return "connected"
        except Exception:
            pass
        return "disconnected"

    async def read(self) -> DataPoint:
        from miband.store import overview, TZ
        band = overview().get("heart_rate")
        if band and not band["stale"]:
            measured = datetime.fromtimestamp(band["measured_at"], TZ).replace(tzinfo=None).isoformat()
            self._last_success_time = measured
            return DataPoint(
                source=self.name,
                data={"heart_rate": band["value"], "provider": "mi_band_7"},
                captured_at=measured,
            )
        return DataPoint(source=self.name)
