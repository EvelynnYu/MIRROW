# MIRROW 小衣柜 MCP

把自己的衣物、套装和资料图放进本地 SQLite 衣柜，再让接入 MCP 的助手挑单品、看候选拼图、做搭配点评。首次启动是空衣柜。基础整理和两套规则评分可离线使用。

## 下载和安装

使用 Python 3.10 或以上。下载 [小衣柜独立源码 ZIP](https://github.com/EvelynnYu/MIRROW/archive/refs/heads/wardrobe-mcp.zip)，解压并进入含 `pyproject.toml` 的目录。也可用 Git 单独克隆此分支。

```sh
git clone --branch wardrobe-mcp --single-branch https://github.com/EvelynnYu/MIRROW.git wardrobe-mcp
cd wardrobe-mcp
python -m venv .venv
```

若直接下载 ZIP，请在解压目录先运行 `python -m venv .venv`。Windows PowerShell 在这个目录运行以下两行安装并自检。

```powershell
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe examples/check_mcp.py
```

macOS 和 Linux 使用同一份源码。

```sh
.venv/bin/python -m pip install .
.venv/bin/python examples/check_mcp.py
```

自检启动真实 stdio 服务，在两个临时空衣柜之间传递一张合成衣物卡，同时验证重启后仍能读回记录。首次安装需要能够下载 Python 依赖。

## 连接 MCP 客户端

在客户端的 MCP 设置中选择 stdio。把 `command` 换成刚才虚拟环境中 Python 的完整路径。Windows 路径可以用正斜杠，macOS 和 Linux 指向 `.venv/bin/python`。客户端会自行启动服务。

```json
{
  "mcpServers": {
    "wardrobe": {
      "command": "/absolute/path/to/.venv/bin/python",
      "args": ["-m", "lolita_wardrobe.server"]
    }
  }
}
```

也支持本机 HTTP。用同一 Python 执行 `-m lolita_wardrobe.server --http`，客户端连接 `http://127.0.0.1:8010/mcp`。

默认在当前账号的 `~/.lolita-wardrobe/` 创建数据库和 `wardrobe-images/`。可在客户端的服务环境变量中设置 `LOLITA_WARDROBE_DATA_DIR` 以指定自己的数据目录。需要设置城市、端口或独立媒体目录时，复制 `config.example.yaml`，将 `LOLITA_WARDROBE_CONFIG` 指向这份 YAML 的绝对路径。相对数据路径基于 YAML 所在目录，设置数据目录变量时优先基于该目录。

## 能做什么

| 功能 | MCP 工具和用法 |
| --- | --- |
| 整理衣柜 | `wardrobe_add`、`wardrobe_update`、`wardrobe_get`、`wardrobe_item_record`、`wardrobe_list`、`wardrobe_search`、`wardrobe_delete`、`wardrobe_stats`。支持单品分类、配色、柄图、风格和 V2 结构字段。 |
| 照片、套装与系列 | `wardrobe_store_photo` 接收一张选定图片的 base64，返回可填进 `image_path` 的标识。`wardrobe_groups`、`wardrobe_save_group`、`wardrobe_merge_series` 管理套装、系列和成员顺序。 |
| 选搭与本地评分 | `wardrobe_styling_candidates` 可固定 0–8 件有图单品，返回按分类排列的编号拼图和真实衣物 ID。`wardrobe_score` 提供基础评分，`wardrobe_score_v2` 按本次选品、模式与场合评估。 |
| 分享服装卡 | `wardrobe_card_export` 导出选定衣物、对应图片和分组资料。`wardrobe_card_preview` 检查包内条目，`wardrobe_card_import` 只导入勾选的 ID。格式定义见 `schema/wardrobe-card-v1.schema.json`。分享前请自行检查所选图片、备注和描述。 |
| 从图片入柜 | `wardrobe_image_import_preview` 识别本次选择的商品截图或资料图，返回草稿。核对名称、分类和封面后再调用 `wardrobe_image_import_commit`。 |
| 视觉点评 | `wardrobe_visual_review` 读取本次选择的 1–8 件有图衣物，可传入评审者名称、口吻与场合。模型返回视觉依据、点评与可判断的评分维度。 |
| 公开商品资料 | `wardrobe_preview_taobao` 读取用户提供的淘宝或天猫公开分享链接。`wardrobe_weidian_preview` 分页读取公开微店柜，`wardrobe_weidian_import` 导入确认的单品与套装部件。可用字段取决于平台公开页。 |
| 天气 | `weather_get`、`weather_set_city` 通过 wttr.in 查询指定城市并将观测缓存在本机。基础评分可用已缓存天气，V2 审美评分独立于天气。 |

## 可选视觉模型

图片识别和视觉点评使用支持图片输入与 JSON 输出的 Chat Completions 服务。在本地配置 MCP 子进程的三个环境变量。选择这两项工具时，服务会收到本次所选图片和相关说明。调用费用由配置的供应方决定。

| 变量 | 填写内容 |
| --- | --- |
| `LOLITA_WARDROBE_VISION_URL` | 自己选择的服务的完整 Chat Completions 端点 |
| `LOLITA_WARDROBE_VISION_MODEL` | 支持图片与 JSON 响应的模型名 |
| `LOLITA_WARDROBE_VISION_KEY` | 下载者自己的访问凭据，保存在本机客户端配置或环境中 |

## 本版范围与验证

此分支独立发布衣柜 MCP，交互界面由 MCP 客户端提供。MIRROW 手机衣柜界面、聊天投递、购物账号和订单同步、试衣生图属于宿主集成。公开商品查询只读取分享者开放的资料。

开发者可在同一虚拟环境安装 `python -m pip install ".[test]"`，通过 `python -m pytest -q` 运行回归。离线测试使用模拟平台响应和合成图片。第三方页面可访问性和视觉点评效果取决于下载者的网络、模型与实际选品。

衣柜源码按随附的 MIT 许可证发布。服务使用 MCP Python SDK、Pydantic、aiosqlite、SQLite、Pillow、HTTPX、PyYAML 和系统时区数据。各依赖遵循其自身许可证。
