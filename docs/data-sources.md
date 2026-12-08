# 官方社媒占位

五款游戏和星布谷地均登记了 B 站社媒来源：原神 UID `401742377`、星穹铁道 UID `1340190821`、绝区零 UID `1636034895`、崩坏3 UID `27534330`、未定事件簿 UID `436175352`、星布谷地 UID `3546622923377024`。B 站投稿接口当前返回 412，因此这些来源目前都只显示为只读占位，不抓取 HTML、不把普通投稿猜成活动。

星布谷地已登记并展示两个官方企业认证账号：

- [小红书 · 星布谷地](https://xhslink.cn/o/30l6ANyp4I5)
- [微博 · 星布谷地](https://weibo.com/u/7905092110)

平台主页不是稳定的 JSON 接口，因此当前只展示来源和主页链接，不把网页内容直接当作活动数据。解析器验证完成前，星布谷地保持空占位；也可以先按本文的 JSON / HTTPS 格式配置真实活动数据。

# 自定义 JSON / HTTPS 数据源

## 启动

```bash
cp config.example.json config.json
python3 app.py --config config.json
```

`config.json`、真实数据和 `cache/` 已加入忽略列表，不要提交含凭据的配置。配置中的本地文件路径相对于配置文件所在目录。

## 最小活动格式

顶层可以是数组，也可以是包含 `events` 数组的对象：

```json
{
  "events": [
    {
      "id": "stable-official-event-id",
      "game": "genshin",
      "title": "真实活动名称",
      "type": "event",
      "scope": "in_game",
      "start": "2026-12-01T10:00:00+08:00",
      "end": "2026-12-10T03:59:00+08:00",
      "description": "官方活动说明",
      "url": "https://example.com/announcement"
    }
  ]
}
```

必填：`id`、`game`、`title`、`start`。建议提供真实的 `end`；结束时间是排他边界。只有日期时按全天处理，全天结束日期可以使用 `endInclusive: true`。

支持的游戏 ID：`genshin`、`hsr`、`zzz`、`hi3`、`tot`。支持的场景：`in_game`、`social`、`web`、`offline`、`unknown`。支持的内置类型：`event`、`banner`、`login`、`challenge`、`livestream`、`giveaway`、`contest`、`version`，也可以使用自定义类型。

无时区时间按源的 `timezone` 解释；URL 只能是 HTTP(S)。不要根据 URL 或发布平台猜测 `scope`。

## HTTPS 接口

把 `file` 换成 HTTPS `url`，不要同时配置两者：

```json
{
  "calendar_name": "我的活动",
  "cache_seconds": 900,
  "sources": [
    {
      "id": "my-events",
      "name": "我的活动 API",
      "url": "https://api.example.com/events",
      "events_path": "data.list",
      "timezone": "Asia/Shanghai",
      "fields": {
        "id": "event_id",
        "game": "game_id",
        "title": "name",
        "start": "time.start",
        "end": "time.end",
        "type": "category",
        "scope": "participation.venue"
      },
      "game_map": {"1": "genshin"},
      "type_map": {"activity": "event"},
      "scope_map": {"inside": "in_game"}
    }
  ]
}
```

通用 JSON 源要求一次响应返回完整数组，单个响应最多 5 MiB / 10000 条活动。`events_path` 支持点路径和数组下标；`fields` 未配置时会尝试常见别名。米游社专用源不接受通用字段映射或场景覆盖。

## 缓存和失败行为

配置修改后重启服务。数据会在缓存到期后的请求中更新。源返回格式错误、重复活动或无效记录时，保留整份上次成功快照，不发布半份数据。首次没有成功快照时，相关 ICS 返回 503。

通用源混合多个游戏时不能安全分片，因此会整体参与就绪检查；米游社固定游戏源可以只选择健康游戏导出。
