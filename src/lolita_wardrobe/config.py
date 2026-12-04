"""Configuration for a local, single-user wardrobe."""
import os
from pathlib import Path

import yaml


def load_config(config_path: str = "") -> dict:
    config = {
        "server": {"host": "127.0.0.1", "port": 8010, "transport": "stdio"},
        "database": {"path": ""},
        "media": {"directory": ""},
        "weather": {"cache_ttl_hours": 3, "default_city": ""},
    }
    location = config_path or os.environ.get("LOLITA_WARDROBE_CONFIG")
    base = Path.home() / ".lolita-wardrobe"
    if location:
        source = Path(location).expanduser().resolve()
        with source.open(encoding="utf-8") as stream:
            settings = yaml.safe_load(stream) or {}
        if not isinstance(settings, dict):
            raise ValueError("Configuration must contain a YAML mapping")
        for section, values in settings.items():
            if section not in config or not isinstance(values, dict) or values.keys() - config[section].keys():
                raise ValueError(f"Unknown or invalid wardrobe settings section: {section}")
            config[section].update(values)
        base = source.parent
    data_root = os.environ.get("LOLITA_WARDROBE_DATA_DIR")
    if data_root:
        base = Path(data_root).expanduser().resolve()
    database = Path(config["database"]["path"] or "wardrobe.db").expanduser()
    database = (base / database).resolve()
    media = config["media"]["directory"]
    config["media"]["directory"] = str((base / Path(media).expanduser()).resolve() if media else database.parent / "wardrobe-images")
    config["database"]["path"] = str(database)
    server = config["server"]
    server["port"] = int(os.environ.get("LOLITA_WARDROBE_PORT", server["port"]))
    server["transport"] = os.environ.get("LOLITA_WARDROBE_TRANSPORT", server["transport"])
    if server["transport"] not in {"stdio", "streamable-http"} or server["host"] not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Choose stdio or streamable-http on a loopback address")
    return config
