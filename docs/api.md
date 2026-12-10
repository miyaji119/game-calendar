# 接口速查

服务默认地址：`http://127.0.0.1:8787`。

## 接口

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | `/api/events` | 活动、来源状态和分类元信息 |
| GET | `/calendar.ics` | 动态 iCalendar；支持 ETag / HEAD |
| GET | `/api/shortcuts` | 写入已有日历的 JSON feed |
| GET | `/shortcuts-guide` | 快捷指令手动配置指南 |
| GET / POST | `/api/lifecycle` | 网页登记、心跳和关闭通知 |
| GET | `/healthz` | 服务存活探针，不代表数据源就绪 |

## 筛选参数

`/api/events` 和 `/calendar.ics` 支持：

```text
games=genshin,hsr
types=event,banner
scopes=in_game,social
q=关键词
from=2026-12-01&to=2026-12-31
ids=活动UID,...
status=all|ongoing|upcoming|ended
```

ICS 另支持 `mode=full|start|end`、`reminder=0|15|60|1440`、可选 `calendar_name` 和 `title`。`calendar_name` 是 Calendar 显示名称，最多 120 个字符；不传则使用配置默认名称。`title` 是导入活动标题模板，最多 120 个字符，可用 `{title}`、`{game}`、`{game_name}`；不传则保持默认标题。日期按北京时间取交集，`to` 包含当天；状态由服务器当前时间判断。未传游戏、类型或场景表示全部，传不存在的值匹配零条。

网页生成的持续订阅和快捷指令地址会去掉关键词、日期和状态，避免日历随着某次浏览条件失效。一次性下载保留这些临时筛选。

## 快捷指令 feed

成功响应包含：

```json
{
  "ok": true,
  "schema_version": 1,
  "policy": "upsert_no_delete",
  "events": []
}
```

每项包含 `id`、`game`、`calendar_name`、`scope`、`category`、`title`、`start`、`end`、`all_day`、`marker`、`revision_marker` 和 `notes`。`calendar_name` 查询参数会覆盖每项的 Calendar 名称提示；`title` 查询参数也会作用于快捷指令活动标题。它们不会改变 `id` 或 `marker`，但标题会更新 `revision_marker`。`calendar_name` 只是提示，不能代替快捷指令中的日历对象选择。源未就绪或过期时返回 503；`reminder` 只接受 0。

快捷指令 feed 不会返回结束时间已经过去的活动，因此不会把过期活动新写入已有日历；历史活动仍可在网页查看或通过 ICS 手动导出。活动结束时间按排他 `end` 判断。

## 就绪和安全

- 选中的固定游戏源未成功时，ICS / 快捷指令不会发布空或半份日历；未选游戏的失败不阻塞健康游戏。
- 过期缓存可以只读 ICS，不能用于快捷指令写入。
- 服务只从本地配置读取 JSON URL，浏览器不能临时指定抓取地址。
- 配置、真实数据、缓存和原始正文不会作为静态文件提供。
- 公网部署请使用 HTTPS 反向代理、访问控制和限流；`public_base_url` 只用于生成地址，不会配置 TLS 或 DNS。

`GET /api/lifecycle` 不读取来源；页面心跳只管理默认的“关最后一个网页后退出”，不能作为全局关机接口。需要常驻时启动 `--keep-running`。
